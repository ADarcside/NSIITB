"""
Namma Space: read any 3D scan of a room, stand it upright, scale it and publish it as a scene the viewer can open.

Reads Gaussian splats (.spz version 2 or 3, .ply) and plain point clouds (.ply). No COLMAP, no training.
Used by pipeline/tools/import_scan.py (scan files), and pipeline/live (phone, drone, old video, quick fixes).

World frame of a scene: metres, +Y up, floor at y=0, room centre at x=z=0, long side along x.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import itertools
import json
import os
import secrets
import shutil
import struct
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from pipeline import grid as gr

C0 = 0.28209479            # first spherical harmonic, turns a splat colour into RGB
DENSITY = 12000            # splats per square metre of wall, floor and ceiling that the floor map expects

Splats = Dict[str, np.ndarray]


def plain_output() -> None:
    """Windows consoles cannot show every letter: show a question mark then, and go on."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")


class ScanError(Exception):
    """The file cannot be used; the message says what to do instead."""


class Fit(NamedTuple):
    """How a scan sits in the room."""
    matrix: np.ndarray            # 4x4, scan to room
    scale: float
    found: np.ndarray             # length, width, height in the scan (m)
    floor_rms: float              # how rough the floor is (m)
    wrong: Optional[int]          # side whose given size does not fit (0 length, 1 width, 2 height)
    note: str
    seen: Tuple[bool, bool, bool] = (True, True, True)                 # sides that were measured from wall to wall


# ---------- reading and writing scans ----------

class Packed(NamedTuple):
    """The bytes of an .spz file, one row per splat. Rows can be dropped, copied or added without touching the others."""
    frac: int                     # positions are stored in steps of 1 / 2^frac
    degree: int                   # of the view-dependent colour, 0 to 3
    pos: np.ndarray               # (n, 9)
    alpha: np.ndarray             # (n, 1)
    colour: np.ndarray            # (n, 3)
    size: np.ndarray              # (n, 3)
    rot: np.ndarray               # (n, 4) largest part left out, 10 bits for the others
    sh: np.ndarray                # (n, 3 * coefficients)

    def rows(self, keep: np.ndarray) -> "Packed":
        return Packed(self.frac, self.degree, *(v[keep] for v in self[2:]))


def load_packed(path: Union[str, Path]) -> Packed:
    raw = Path(path).read_bytes()
    if raw[:2] != b"\x1f\x8b":
        raise ScanError("This .spz is a newer version than the viewer reads. Export the scan as .ply and run again.")
    b = gzip.decompress(raw)
    magic, ver, n, degree, frac = struct.unpack("<IIIBB", b[:14])
    if magic != 0x5053474E or ver not in (2, 3) or degree > 3:
        raise ScanError("This .spz is a version that is not read here. Export the scan as .ply and run again.")
    o, out = 16, []
    for width in (9, 1, 3, 3, 4 if ver == 3 else 3, 3 * (0, 3, 8, 15)[degree]):
        out.append(np.frombuffer(b, np.uint8, n * width, o).reshape(n, width))
        o += n * width
    if ver == 2:
        q = np.zeros((n, 4))
        q[:, :3] = out[4] / 127.5 - 1
        q[:, 3] = np.sqrt(np.maximum(0, 1 - (q ** 2).sum(1)))
        out[4] = _pack_rot(q)
    return Packed(frac, degree, *out)


def save_packed(path: Union[str, Path], p: Packed) -> None:
    """SPZ version 3, the one the viewer reads."""
    head = struct.pack("<IIIBBBB", 0x5053474E, 3, len(p.pos), p.degree, p.frac, 0, 0)
    Path(path).write_bytes(gzip.compress(b"".join([head, *(v.tobytes() for v in p[2:])]), 6, mtime=0))


def unpack(p: Packed, sh: bool = False) -> Splats:
    """xyz, alpha, rgb, f0, size (three half axes), quat (x, y, z, w) and, if asked, sh (n, 3, coefficients)."""
    n = len(p.pos)
    v = p.pos.reshape(n, 3, 3).astype(np.int32)
    v = v[..., 0] | (v[..., 1] << 8) | (v[..., 2] << 16)
    f0 = (p.colour / 255.0 - 0.5) / 0.15
    quat = np.zeros((n, 4))
    c = p.rot.astype(np.uint32)
    c = c[:, 0] | (c[:, 1] << 8) | (c[:, 2] << 16) | (c[:, 3] << 24)
    big = (c >> 30).astype(int)
    for i in (3, 2, 1, 0):
        use = big != i
        part = (c & 511) / 511.0 * np.sqrt(0.5) * np.where((c >> 9) & 1, -1, 1)
        quat[use, i] = part[use]
        c = np.where(use, c >> 10, c)
    quat[np.arange(n), big] = np.sqrt(np.maximum(0, 1 - (quat ** 2).sum(1)))
    s = dict(xyz=np.where(v >= 1 << 23, v - (1 << 24), v) / (1 << p.frac), alpha=p.alpha[:, 0] / 255.0, f0=f0,
             rgb=np.clip(f0 * C0 + 0.5, 0, 1), size=np.exp(p.size / 16.0 - 10), quat=quat)
    if sh and p.degree:
        s["sh"] = ((p.sh.reshape(n, -1, 3).astype(np.float32) - 128) / 128).transpose(0, 2, 1)
    return s


def pack(s: Splats, frac: Optional[int] = None) -> Packed:
    """Needs xyz, alpha, f0, size, quat; sh (n, 3, coefficients) if there."""
    n = len(s["xyz"])
    byte = lambda a: np.clip(np.round(a), 0, 255).astype(np.uint8)
    if frac is None:
        most = max(1e-6, np.abs(s["xyz"]).max()) if n else 1.0
        frac = max(0, min(12, int(np.floor(np.log2((2 ** 23 - 1) / most)))))
    p = np.round(s["xyz"] * (1 << frac)).astype(np.int64) & 0xFFFFFF
    pos = np.stack([p & 255, (p >> 8) & 255, p >> 16], 2).astype(np.uint8).reshape(n, 9)
    degree, sh = 0, np.zeros((n, 0), np.uint8)
    if "sh" in s:
        degree = {3: 1, 8: 2, 15: 3}.get(s["sh"].shape[2], 0)
        if degree:
            step = np.where(np.arange(s["sh"].shape[2]) < 3, 8, 16)[None, :, None]     # 5 bits, then 4 bits
            v = np.round(s["sh"].transpose(0, 2, 1) * 128) + 128
            sh = np.clip(np.floor((v + step / 2) / step) * step, 0, 255).astype(np.uint8).reshape(n, -1)
    return Packed(frac, degree, pos, byte(s["alpha"] * 255).reshape(n, 1), byte((s["f0"] * 0.15 + 0.5) * 255),
                  byte((np.log(np.maximum(s["size"], 1e-9)) + 10) * 16), _pack_rot(s["quat"]), sh)


def _pack_rot(q: np.ndarray) -> np.ndarray:
    n = len(q)
    big = np.abs(q).argmax(1)
    flip = q[np.arange(n), big] < 0
    c = big.astype(np.uint32)
    for i in range(4):
        use = big != i
        part = (((q[:, i] < 0) ^ flip).astype(np.uint32) << 9) | np.minimum(
            511, np.floor(511 * np.abs(q[:, i]) / np.sqrt(0.5) + 0.5)).astype(np.uint32)
        c = np.where(use, (c << 10) | part, c)
    return np.stack([(c >> k) & 255 for k in (0, 8, 16, 24)], 1).astype(np.uint8)


def read_spz(path: Union[str, Path]) -> Splats:
    """An .spz file as arrays. View-dependent colour is left out."""
    return unpack(load_packed(path))


def write_spz(path: Union[str, Path], s: Splats) -> None:
    save_packed(path, pack(s))


def read_ply(path: Union[str, Path]) -> Splats:
    """Gaussian splat or point cloud. Points become small round splats that reach their neighbours."""
    types = {"char": "i1", "uchar": "u1", "short": "i2", "ushort": "u2", "int": "i4", "uint": "u4", "float": "f4",
             "double": "f8", "int8": "i1", "uint8": "u1", "int16": "i2", "uint16": "u2", "int32": "i4",
             "uint32": "u4", "float32": "f4", "float64": "f8"}
    with open(path, "rb") as f:
        fmt, n, props, inside, first = "", 0, [], False, True
        while True:
            line = f.readline().decode("ascii", "replace").split()
            if not line:
                raise ScanError("This .ply has no proper header.")
            if line[0] == "format":
                fmt = line[1]
            elif line[0] == "element":
                inside = line[1] == "vertex"
                if inside and not first:
                    raise ScanError("The points must come first in the .ply. Export it again from another app.")
                n, first = (int(line[2]) if inside else n), False
            elif line[0] == "property" and inside:
                props.append((line[-1], types.get(line[1], "f4")))
            elif line[0] == "end_header":
                break
        if fmt == "ascii":
            table = np.loadtxt(f, max_rows=n, ndmin=2)
            v = {name: table[:, i] for i, (name, _) in enumerate(props)}
        else:
            order = ">" if "big" in fmt else "<"
            v = np.fromfile(f, np.dtype([(name, order + t) for name, t in props]), n)
    names = [name for name, _ in props]
    if "x" not in names:
        raise ScanError("This .ply is packed in a way this script does not read. Export a normal .ply or .spz.")
    col = lambda keys: np.stack([np.asarray(v[k], float) for k in keys], 1)
    xyz = col("xyz")
    good = np.isfinite(xyz).all(1)
    if "scale_0" in names:                                             # Gaussian splat
        rest = sorted((k for k in names if k.startswith("f_rest_")), key=lambda k: int(k[7:]))
        quat = col(["rot_1", "rot_2", "rot_3", "rot_0"])
        quat /= np.maximum(np.linalg.norm(quat, axis=1, keepdims=True), 1e-9)
        f0 = col(["f_dc_0", "f_dc_1", "f_dc_2"])
        s = dict(xyz=xyz, alpha=1 / (1 + np.exp(-np.clip(np.asarray(v["opacity"], float), -30, 30))), f0=f0,
                 size=np.exp(col(["scale_0", "scale_1", "scale_2"])), quat=quat)
        if rest:
            s["sh"] = col(rest).reshape(n, 3, -1)                      # colour, coefficient
    else:                                                              # point cloud: small round splats
        from scipy.spatial import cKDTree
        if good.sum() > 1500000:                                       # more would be slow in a browser
            good[np.random.default_rng(0).choice(np.nonzero(good)[0], good.sum() - 1500000, False)] = False
        gap = np.zeros(n)
        gap[good] = cKDTree(xyz[good]).query(xyz[good], k=5)[0][:, 4]
        usual = np.median(gap[good])
        gap = np.clip(gap, 1e-6, 4 * usual)[:, None]                   # each splat reaches its neighbours
        shade = col(["red", "green", "blue"]) if "red" in names else np.full((n, 3), 160.0)
        shade = shade / (255.0 if shade.max() > 1 else 1.0)
        s = dict(xyz=xyz, alpha=np.full(n, 0.95), f0=(shade - 0.5) / C0, size=np.repeat(0.6 * gap, 3, 1),
                 quat=np.tile([0.0, 0, 0, 1], (n, 1)), map_size=np.full((n, 3), 0.6 * usual))
    s = {k: a[good] for k, a in s.items()}
    s["rgb"] = np.clip(s["f0"] * C0 + 0.5, 0, 1)
    return s


def read_scan(path: Union[str, Path]) -> Splats:
    kind = Path(path).suffix.lower()
    if kind == ".ply":
        return read_ply(path)
    if kind == ".spz":
        return read_spz(path)
    raise ScanError(f"{kind or 'This'} files are not read here. Export the scan as .ply or .spz.")



# ---------- finding the room ----------

def planes(pts, rng, tol, count=10, tries=1500):
    """Largest flat surfaces: list of (unit normal, offset, points on it)."""
    left, out = pts, []
    for _ in range(count):
        if len(left) < 500:
            break
        t = left[rng.integers(0, len(left), (tries, 3))]
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        size = np.linalg.norm(n, axis=1)
        ok = size > 1e-9
        n = n[ok] / size[ok, None]
        d = (n * t[ok, 0]).sum(1)
        some = left[rng.integers(0, len(left), min(4000, len(left)))]
        i = np.argmax((np.abs(some @ n.T - d) < tol).sum(0))
        on = np.abs(left @ n[i] - d[i]) < tol
        c = left[on].mean(0)
        u = np.linalg.svd(left[on] - c, full_matrices=False)[2][2]     # fit again on all its points
        on = np.abs((left - c) @ u) < tol
        out.append((u, float(c @ u), int(on.sum())))
        left = left[~on]
    return out


def room_frames(flat):
    """Candidate square frames built from pairs of flat surfaces, best supported first."""
    out = []
    for (a, _, _), (b, _, _) in itertools.permutations(flat, 2):
        if abs(a @ b) > 0.2:
            continue
        b = b - (a @ b) * a
        b /= np.linalg.norm(b)
        frame = np.stack([a, b, np.cross(a, b)])
        out.append((sum(c for n, _, c in flat if np.abs(frame @ n).max() > 0.985), frame))
    return [f for _, f in sorted(out, key=lambda t: -t[0])[:12:2]]


def turn(axis, deg):
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    r = np.eye(3)
    i, j = [(1, 2), (2, 0), (0, 1)][axis]
    r[i, i] = r[j, j] = c
    r[i, j], r[j, i] = -s, s
    return r


def align(pts, frames, extent, up=None):
    """Turn the frame until floor, walls and furniture line up best (sharpest histograms on all three sides)."""
    centred, lim = pts - np.median(pts, axis=0), 0.75 * extent

    def sharp(frame):
        total = 0.0
        for k in range(3):
            h = np.histogram(centred @ frame[k], bins=300, range=(-lim, lim))[0] / len(centred)
            total += (h * h).sum()
        return total

    if up is not None:                                                 # only turn about the known up direction
        t = np.eye(3)[int(np.argmin(np.abs(up)))]
        x = np.cross(up, t)
        x /= np.linalg.norm(x)
        base = np.stack([x, up, np.cross(x, up)])
        return max((turn(1, d) @ base for d in np.arange(0, 90, 0.25)), key=sharp)
    best = (0, None)
    for frame in frames:
        v = sharp(frame)
        for step in (8, 4, 2, 1, 0.5, 0.25, 0.12):
            going = True
            while going:
                going = False
                for k in range(3):
                    for d in (step, -step):
                        other = turn(k, d) @ frame
                        u = sharp(other)
                        if u > v * 1.0005:
                            frame, v, going = other, u, True
        if v > best[0]:
            best = (v, frame)
    return best[1]


def peaks(v, extent):
    """Flat surfaces along one direction: (position, strength), strongest first."""
    lo, hi = np.percentile(v, [0.05, 99.95])
    w = 0.0012 * extent
    h, e = np.histogram(v, bins=max(60, int((hi - lo) / w)), range=(lo, hi))
    h = np.convolve(h, [0.5, 1, 1, 1, 0.5], "same")
    c = (e[1:] + e[:-1]) / 2
    left, reach, out = h.astype(float).copy(), max(2, int(0.012 * extent / w)), []
    for _ in range(20):
        i = int(np.argmax(left))
        if left[i] < 0.025 * h.max():
            break
        out.append((c[i], h[i] / h.max()))
        left[max(0, i - reach):i + reach + 1] = 0
    return out


class End(NamedTuple):
    """The outermost surface at one end of a side."""
    at: float
    cover: float                  # how much of that end it covers, 0 to 1
    square: float                 # how much of what is there faces into the room, 0 to 1

    @property
    def seen(self) -> bool:
        """Was a wall filmed there, or do the pictures just end?"""
        return self.cover >= 0.17 and self.square >= 0.3


def outer_wall(along, facing, axis, way, slack=0.03, most=0.12) -> End:
    """What looks like a wall at one end of a side (way -1 or 1): it faces into the room, covers part of the end, and not much lies
    behind it. Through a window or an open door a little always does. slack: share of points behind it that halves its chance, about;
    most: more than this rules it out. In metres."""
    v = way * along[:, axis]
    order, n = np.sort(v), len(v)
    where, cells = np.zeros(n, int), 1
    for k in {0, 1, 2} - {axis}:
        a, b = np.percentile(along[:, k], [1, 99])
        count = max(1, int((b - a) / 0.25))
        where = where * count + ((along[:, k] - a) / max(b - a, 1e-9) * count).astype(int).clip(0, count - 1)
        cells *= count
    cells = min(cells, 1.15 * len(np.unique(where)))                   # a corridor with a bend does not fill its box
    inward = np.ones(n, bool) if facing is None else -way * facing[:, axis] > 0.7
    best, found, place = 0.0, 0.0, float(order[int(0.99 * (n - 1))])
    for at in np.arange(order[int(0.998 * (n - 1))], order[0], -0.025):
        behind = (n - np.searchsorted(order, at + 0.12)) / n
        if behind > most:
            break
        on = inward & (np.abs(v - at) < 0.08)
        cover = len(np.unique(where[on])) / cells
        if cover * np.exp(-behind / slack) > 1.02 * best:
            best, found, place = cover * np.exp(-behind / slack), cover, float(np.median(v[on]))
    near = np.abs(v - place) < 0.08
    place = float(np.median(v[near & inward])) if (near & inward).any() else place
    return End(way * place, found, float((near & inward).sum() / max(near.sum(), 1)))


def walls_in_metres(along, facing, size, pair):
    """Floor, ceiling and walls of a scan that is already in metres and stands upright. Every side is measured by itself; the size
    from the tape only decides where nobody filmed the end. pair(k): the two strongest surfaces along direction k.
    Returns which direction is length, width and height, both ends of each, which sides were seen from wall to wall, a remark."""
    ends = [[outer_wall(along, facing, k, way, *((1.0, 0.04) if k == 1 and way > 0 else ())) for way in (-1, 1)] for k in range(3)]
    seen = [a.seen and b.seen for a, b in ends]
    limits = [np.percentile(along[:, k], [1, 99]) for k in range(3)]
    if size is None:
        chosen = [(e[0].at, e[1].at) if seen[k] else tuple(pair(k)) for k, e in enumerate(ends)]
        chosen[1] = chosen[1][0], max(chosen[1][1], ends[1][1].at)     # a shelf is not the ceiling
        spans = [b - a for a, b in chosen]
        perm = (0, 2, 1) if spans[0] >= spans[2] else (2, 0, 1)
        return perm, [chosen[k] for k in perm], tuple(bool(seen[k]) for k in perm), ""
    span = [b.at - a.at for a, b in ends]
    perm = min(((0, 2, 1), (2, 0, 1)), key=lambda q: sum(abs(np.log(size[j] / span[q[j]])) * (1 if seen[q[j]] else 0.3) for j in (0, 1)))
    chosen, notes = [], []
    for j, k in enumerate(perm):
        (low, high), name, want = ends[k], ("length", "width", "height")[j], size[j]
        a, b = low.at, high.at
        far = max(b, limits[k][1]) - min(a, limits[k][0])              # as far as anything was seen
        if abs(np.log(want / (b - a))) > 0.06:
            hidden = seen[k] and 0.2 < want - (b - a) < 0.75 and (
                min(low.cover, high.cover) < 0.5 if j < 2 else high.cover < 0.5 and (along[:, k] > b + 0.12).mean() > 0.005)
            why = "something may hide the wall." if j < 2 else "the walls go on above that."
            if hidden or (not seen[k] and want > min(far - 0.15, 0.97 * far)):
                notes.append(f"Measured {name} {b - a:.2f} m, given {want:.2f} m. The given one is used: {why}" if hidden else
                             f"The {name} is from the sizes you gave: " + ("the ceiling was hardly filmed." if j == 2 else "one end was not filmed."))
                a, b = (a, a + want) if k == 1 or high.cover < low.cover else (b - want, b)
        chosen.append((a, b))
    return perm, chosen, tuple(bool(seen[k]) for k in perm), " ".join(notes)


def stretch(pair, ends, margin):
    """Move a wall out to where the points end, if the pair is clearly too short."""
    (a, b), (p, q) = pair, ends
    if q - p > 1.07 * (b - a):
        a, b = (a if a - p < 0.05 * (q - p) else p + margin), (b if q - b < 0.05 * (q - p) else q - margin)
    return a, b


def wall_pairs(v, extent):
    """Possible pairs of walls along one direction: (one, other, how good)."""
    order, found = np.sort(v), []
    for (p, u), (q, w) in itertools.combinations(peaks(v, extent), 2):
        p, q = min(p, q), max(p, q)
        inside = (np.searchsorted(order, q + 0.01 * extent) - np.searchsorted(order, p - 0.01 * extent)) / len(v)
        if inside > 0.6:
            found.append((p, q, np.sqrt(min(u, w)) * inside ** 8))      # strong, and nearly everything between
    return found or [(*np.percentile(v, [1, 99]), 0.1)]


def solve(scan: Splats, size: Optional[Sequence[float]] = None, flip: bool = False,
          up: Optional[np.ndarray] = None, seed: int = 0, metres: bool = False) -> Fit:
    """Find floor, walls and ceiling, and from them level, heading and scale.

    size    length, width, height in metres from a tape or plan; None if the scan is already in metres
    up      the scan's up direction, if known; flip turns the result upside down
    metres  the scan is in metres (up has to be given): the scale stays, and walls that were not filmed go where the tape says
    """
    rng = np.random.default_rng(seed)
    ok = scan["alpha"] > 0.5
    pts = scan["xyz"][ok]
    lo, hi = np.percentile(pts, [2, 98], axis=0)
    extent = float(np.linalg.norm(hi - lo))
    near = np.all((pts > lo - 0.15 * (hi - lo)) & (pts < hi + 0.15 * (hi - lo)), axis=1)
    pts = pts[near]
    pick = rng.choice(len(pts), min(80000, len(pts)), False)
    pts = pts[pick]
    frames = [] if up is not None else room_frames(planes(pts, rng, 0.004 * extent)) + [np.eye(3)]
    axes = align(pts[:40000], frames, extent, up)
    along = pts @ axes.T
    if metres:
        facing = None if scan.get("normal") is None else scan["normal"][ok][near][pick] @ axes.T
        def strongest(k: int) -> Tuple[float, float]:
            pair = max(wall_pairs(along[:, k], extent), key=lambda t: t[2])[:2]
            return pair if k == 1 else stretch(pair, np.percentile(along[:, k], [1, 99]), 0.1)      # furniture may hide a wall
        (il, iw, ih), chosen, seen, note = walls_in_metres(along, facing, size, strongest)
        chosen = {k: v for k, v in zip((il, iw, ih), chosen)}
        return placed(pts, axes, (il, iw, ih), chosen, axes[ih], 1.0, None, note, seen)
    order = [np.sort(along[:, k]) for k in range(3)]
    ends = [np.percentile(along[:, k], [1, 99]) for k in range(3)]     # where the points themselves end
    spread = np.array([b - a for a, b in ends])
    pairs = [wall_pairs(along[:, k], extent) for k in range(3)]

    wrong, note = None, ""                                            # side whose tape reading does not fit
    if size is None:                                                   # the scan is already in metres
        chosen = [max(found, key=lambda t: t[2])[:2] for found in pairs]
        ih = 1 if up is not None else int(np.argmin([b - a for a, b in chosen]))
        for k in {0, 1, 2} - {ih}:                                     # furniture hid a wall: go by the points
            chosen[k] = stretch(chosen[k], ends[k], 0.1)
        il, iw = sorted({0, 1, 2} - {ih}, key=lambda k: chosen[k][0] - chosen[k][1])
        s = 1.0
    else:
        size = np.array(size, float)
        bell = lambda v, soft: np.exp(-(np.log(v) / soft) ** 2 / 2)
        fits = lambda i, s, want: max(pairs[i], key=lambda t: t[2] * bell(s * (t[1] - t[0]) / want, 0.05) + 0.02 * t[2])
        perms = [p for p in itertools.permutations(range(3)) if up is None or p[2] == 1]
        sides, rough = [0, 1, 2], None
        middle = np.array([np.subtract(*np.percentile(along[:, k], [95, 5])) for k in range(3)])
        if (spread / middle).max() < 1.3:                            # clean scan: the points end at the walls
            if up is None and size[2] < 0.88 * min(size[:2]):
                perms = [p for p in perms if p[2] == np.argmin(spread)]
            best = (9e9,)
            for perm in perms:                                         # do two sides agree and one not?
                ratio = np.log(size / spread[list(perm)])
                for k in range(3):
                    i, j = {0, 1, 2} - {k}
                    gap, rest = abs(ratio[i] - ratio[j]), abs(ratio[k] - (ratio[i] + ratio[j]) / 2)
                    if gap + 0.3 * rest < best[0]:
                        best = (gap + 0.3 * rest, perm, (ratio[i] + ratio[j]) / 2, k if rest > 0.14 else None)
            _, perm, rough, wrong = best
            perms, rough, sides = [perm], 1.02 * np.exp(rough), [k for k in sides if k != wrong]
        best = (-1,)
        for perm in perms:                                             # walls that fit all the sizes we trust
            for k0 in sides:
                for a, b, _ in pairs[perm[k0]]:
                    s = size[k0] / (b - a)
                    if rough and abs(np.log(s / rough)) > 0.07:
                        continue
                    score = sum(max(t[2] * bell(s * (t[1] - t[0]) / size[k], 0.05) for t in pairs[perm[k]])
                                for k in sides)
                    if score > best[0]:
                        best = (score, perm, s)
        perm, s = best[1:] if len(best) > 1 else (perms[0], rough)
        agree = {k: size[k] / (t[1] - t[0]) for k in sides for t in [fits(perm[k], s, size[k])]
                 if abs(np.log(s * (t[1] - t[0]) / size[k])) < 0.08}
        walls = [agree[k] for k in (0, 1) if k in agree]               # surer than the ceiling
        s = float(np.median(list(agree.values())) if len(agree) == 3 else np.mean(walls or [agree.get(2, s)]))
        if wrong is not None:
            name, reach = ("length", "width", "height")[wrong], s * spread[perm[wrong]]
            if reach < size[wrong] < 1.3 * reach:                      # one end may only be badly filmed: keep the size
                note = (f"The scan ends about {size[wrong] - reach:.1f} m before the {name} you gave. "
                        "Was that end filmed?")
                wrong = None
            else:
                note = f"Check the {name}. It does not fit the other two sizes, so the scan was used for it."
        chosen = [None] * 3
        for k, i in enumerate(perm):
            want = size[k] if k != wrong else 0.98 * s * spread[i]     # do not use a wrong tape reading
            a, b = max(pairs[i], key=lambda t: t[2] ** 0.5 * bell(s * (t[1] - t[0]) / want, 0.12))[:2]
            gap = want / s - (b - a)
            if k < 2 and gap > 0.07 * want / s:                        # furniture hid a wall: use the size
                under = np.searchsorted(order[i], a) - np.searchsorted(order[i], a - gap)
                over = np.searchsorted(order[i], b + gap) - np.searchsorted(order[i], b)
                a, b = (a - gap, b) if under > over else (a, b + gap)
            chosen[i] = (a, b)
        il, iw, ih = perm

    a, b = chosen[ih][:2]
    h = (along[:, ih] - a) / (b - a)
    low, high = ((h > 0.08) & (h < 0.4)).mean(), ((h > 0.6) & (h < 0.92)).mean()                # furniture is low
    light = scan["rgb"][ok][near][pick].mean(1)                                                # ceilings are bright
    top, bottom = light[(h > 0.97) & (h < 1.03)], light[np.abs(h) < 0.03]
    k = int(np.argmax(np.abs(axes[ih])))                               # most files have +y or +z pointing up
    vote = 1.25 * np.sign(axes[ih][k]) + 0.75 * np.sign(low - high)
    if len(top) and len(bottom):
        vote += np.clip(np.median(top) - np.median(bottom), -0.25, 0.25)
    if up is not None:
        vote = 1.0
    up = axes[ih].copy()
    if (vote < 0) != flip:
        up, chosen[ih] = -up, (-b, -a)
    return placed(pts, axes, (il, iw, ih), chosen, up, s, wrong, note)


def placed(pts, axes, order, chosen, up, s, wrong, note, seen=(True, True, True)) -> Fit:
    """The fit for walls that are known: chosen has both ends of every direction, order says which is length, width and height."""
    il, iw, ih = order
    a, b = chosen[ih][:2]
    x = axes[il]
    z = np.cross(x, up)
    side = np.sign(z @ axes[iw])
    za, zb = sorted((side * chosen[iw][0], side * chosen[iw][1]))
    xa, xb = chosen[il][:2]
    m = np.eye(4)
    m[:3, :3] = s * np.stack([x, up, z])
    m[:3, 3] = [-s * (xa + xb) / 2, -s * a, -s * (za + zb) / 2]
    floor = s * (pts @ up - a)
    floor = floor[np.abs(floor) < 0.05]
    rough = float(np.sqrt(np.mean(floor ** 2))) if len(floor) else 0.0
    return Fit(m, s, s * np.array([xb - xa, zb - za, b - a]), rough, wrong, note, seen)


# ---------- floor map ----------

def fill_in(scan: Splats, m: np.ndarray, s: float, room: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
    """Points for the floor map. Phone scans have few, large splats, so spread extra points over each of them."""
    world = scan["xyz"] @ m[:3, :3].T + m[:3, 3]
    area = 2 * (room[0] * room[1] + room[0] * room[2] + room[1] * room[2])
    inside = (np.abs(world[:, 0]) < room[0] / 2 + 0.2) & (np.abs(world[:, 2]) < room[1] / 2 + 0.2)
    solid = np.nonzero(inside & (scan["alpha"] > 0.2))[0]
    want = int(DENSITY * area)
    if len(solid) >= want:
        return world, scan["alpha"]
    rng = np.random.default_rng(0)
    size = np.minimum(scan.get("map_size", scan["size"])[solid] * s, 0.25)
    big = np.sort(size, axis=1)
    weight = scan["alpha"][solid] * np.maximum(big[:, 2] * big[:, 1], 1e-8)
    pick = rng.choice(len(solid), want, p=weight / weight.sum())
    d = np.clip(rng.normal(size=(want, 3)), -1.5, 1.5) * size[pick]
    q = scan["quat"][solid][pick]
    v, w = q[:, :3], q[:, 3:]
    d = d + 2 * np.cross(v, np.cross(v, d) + w * d)                    # turn by the splat's own rotation
    return world[solid][pick] + d @ (m[:3, :3] / s).T, scan["alpha"][solid][pick]


def largest_open_area(world: np.ndarray, alpha: np.ndarray, bounds: Dict[str, float],
                      cfg: Dict[str, Any]) -> Tuple[float, float]:
    """A spot inside the largest piece of open floor (same rules as pipeline/grid.py)."""
    cell, radius, band = cfg["cell_m"], cfg["agent_radius_m"], cfg["height_band_m"]
    ox, oz = bounds["minX"] - radius, bounds["minZ"] - radius
    w = int(np.ceil((bounds["maxX"] - bounds["minX"] + 2 * radius) / cell))
    h = int(np.ceil((bounds["maxZ"] - bounds["minZ"] + 2 * radius) / cell))
    counts = gr.occupancy_counts(world, alpha, (ox, oz), w, h, cell, band, cfg["min_opacity"])
    tall = gr.tall_cells(world, alpha, (ox, oz), w, h, cell, cfg["layers"], band)
    solid = (counts >= cfg["occupied_opacity_sum"]) | tall
    solid = gr.drop_small_blobs(solid, round(cfg["min_obstacle_m2"] / cell ** 2), tall)
    edge = max(1, round(radius / cell))
    solid[:edge + 1], solid[-edge - 1:], solid[:, :edge + 1], solid[:, -edge - 1:] = 1, 1, 1, 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * edge + 1, 2 * edge + 1))
    clear = (cv2.dilate(solid, disc) == 0).astype(np.uint8)
    n, part, stats, _ = cv2.connectedComponentsWithStats(clear, connectivity=4)
    if n < 2:
        return 0.0, 0.0
    r, c = np.nonzero(part == 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    k = len(r) // 2
    return ox + (c[k] + 0.5) * cell, oz + (r[k] + 0.5) * cell


class FloorMap(NamedTuple):
    bounds: Dict[str, float]
    free: np.ndarray              # walkable cells (row = z, column = x)
    meta: Dict[str, Any]
    solid: np.ndarray             # height layers (layer, row, column)
    layers: Dict[str, Any]


def floor_map(world: np.ndarray, alpha: np.ndarray, room: Sequence[float], closed: Optional[np.ndarray] = None) -> FloorMap:
    """Walkable floor and height layers with the project's own rules (pipeline/grid.py).

    closed  points (x, z) of floor that nobody may walk on, because nothing is known about it
    """
    hx, hz = room[0] / 2 - 0.15, room[1] / 2 - 0.15
    bounds = dict(minX=round(-hx, 3), maxX=round(hx, 3), minZ=round(-hz, 3), maxZ=round(hz, 3))
    cfg = dict(cell_m=0.05, height_band_m=[0.2, 1.7], agent_radius_m=0.25, occupied_opacity_sum=6.0, min_opacity=0.2,
               min_obstacle_m2=0.05,
               layers=dict(y0_m=0.1, dy_m=0.1, top_m=max(2.9, room[2]) if room[2] > 3.2 else 2.9,
                           occupied_opacity_sum=1.5, min_opacity=0.2, min_obstacle_m2=0.02, tall_min_layers=4))
    low = (world[:, 1] > 0.05) & (world[:, 1] < 1.8)                   # only what is at body height, to save time
    body, dense = world[low], alpha[low]
    if closed is not None and len(closed):
        y = np.arange(0.25, 1.7, 0.1)
        body = np.concatenate([body, np.stack([np.repeat(closed[:, 0], len(y)), np.tile(y, len(closed)),
                                               np.repeat(closed[:, 1], len(y))], 1)])
        dense = np.concatenate([dense, np.ones(len(closed) * len(y))])
    free, meta = gr.build_free_mask(body, dense, bounds, largest_open_area(body, dense, bounds, cfg), cfg)
    slim = dict(cfg, agent_radius_m=0.2)                               # a narrow aisle may need a slimmer person
    other = gr.build_free_mask(body, dense, bounds, largest_open_area(body, dense, bounds, slim), slim)
    if other[0].sum() > 1.35 * free.sum():
        free, meta = other
    solid, layers = gr.build_layers(world, alpha, meta, bounds, cfg["layers"])
    return FloorMap(bounds, free, meta, solid, layers)


def start_view(free: np.ndarray, meta: Dict[str, Any]) -> Dict[str, float]:
    """Stand where there is most space and look along the longest open line."""
    space = cv2.distanceTransform(np.pad(free, 1).astype(np.uint8), cv2.DIST_L2, 5)[1:-1, 1:-1]
    r, c = np.unravel_index(np.argmax(space), space.shape)
    far = (0, 0.0)
    for yaw in range(0, 360, 15):
        dx, dz = -np.sin(np.radians(yaw)), -np.cos(np.radians(yaw))
        k = 0
        while (0 <= int(r + dz * k) < free.shape[0] and 0 <= int(c + dx * k) < free.shape[1]
               and free[int(r + dz * k), int(c + dx * k)]):
            k += 1
        if k > far[0]:
            far = (k, float(yaw))
    return dict(x=float(round(meta["origin"][0] + (c + 0.5) * 0.05, 3)),
                z=float(round(meta["origin"][1] + (r + 0.5) * 0.05, 3)), yaw_deg=far[1])


# ---------- writing the scene ----------

def make_id(*parts: str) -> str:
    """12 letters that stay the same for the same name and file."""
    return base64.b32encode(hashlib.sha1("".join(parts).encode()).digest()).decode().lower()[:12]


def write_scene(site: Union[str, Path], key: str, name: str, kind: str, full: Union[Splats, Path], fit: Fit, fmap: FloorMap,
                lite: Optional[Splats] = None, pois: Optional[List[Dict[str, Any]]] = None,
                size_error_pct: float = 0.0, start: Optional[Dict[str, float]] = None) -> Path:
    """Writes <site>/round2/scn_<key>/ and puts the room into the viewer's menu. Returns the scene folder.

    full  splats in scan coordinates, or an .spz file to copy as it is
    pois  places as dicts with name, category, position, yaw_deg, optional aliases and approach
    """
    scene = "scn_" + key
    root = Path(site) / "round2"
    final = root / scene
    for old in root.glob("scn_*.part"):                                # left behind by a program that was killed
        try:
            if time.time() - old.stat().st_mtime > 3600:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:                                                # another program has just finished it
            pass
    out = root / f"{scene}.{secrets.token_hex(3)}.part"                # the finished folder appears in one go
    out.mkdir(parents=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def put(name_: str, splats: Union[Splats, Path]) -> None:
        if isinstance(splats, Path):
            shutil.copyfile(splats, out / name_)
        else:
            write_spz(out / name_, splats)

    put("full.spz", full)
    if lite is not None:
        put("lite.spz", lite)
    (out / "grid.json").write_text(json.dumps(dict(
        schema_version=1, nav_id="nav_" + key, transform_scene=scene, cell_m=fmap.meta["cell_m"], origin=fmap.meta["origin"],
        width=fmap.meta["width"], height=fmap.meta["height"], agent_radius_m=fmap.meta["agent_radius_m"],
        free_bits_b64=gr.encode_free_bits(fmap.free),
        layers=dict(y0_m=fmap.layers["y0_m"], dy_m=fmap.layers["dy_m"], count=fmap.layers["count"],
                    occupied_bits_b64=gr.encode_free_bits(fmap.solid)))), encoding="utf-8")
    if pois is not None:
        (out / "pois.json").write_text(json.dumps(dict(
            schema_version=1, scene_id=scene, updated_at=now,
            pois=[dict(schema_version=1, poi_id="poi_" + make_id(key, str(i), p["name"]), scene_id=scene, **p)
                  for i, p in enumerate(pois)]), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    table, assets = {}, {}

    def asset(role: str, tag: str, kind_: str, fmt: str, file: str, **more: Any) -> None:
        raw = (out / file).read_bytes()
        assets[role] = f"ast_{key[:10]}{tag}"
        table[assets[role]] = dict(schema_version=1, asset_id=assets[role], kind=kind_, format=fmt, uri=file,
                                   sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), **more)

    asset("full", "fl", "splat_full", "spz", "full.spz", gaussians=count_splats(out / "full.spz"))
    if lite is not None:
        asset("lite", "lt", "splat_lite", "spz", "lite.spz", gaussians=count_splats(out / "lite.spz"))
    asset("grid", "gd", "grid", "json", "grid.json")
    if pois is not None:
        asset("pois", "ps", "pois", "json", "pois.json")
    (out / "manifest.json").write_text(json.dumps(dict(
        schema_version=1, scene_id=scene, space_id="spc_" + key, version=1, created_at=now, job_id="job_" + key,
        assets=assets, asset_table=table,
        transform=dict(world_from_splat=[float(v) for v in fit.matrix.T.ravel()], scale=float(fit.scale),
                       method="floor_ransac+tape_pair",
                       residuals=dict(floor_rms_m=round(float(fit.floor_rms), 4), scale_check_error_pct=round(size_error_pct, 1))),
        start_pose=start or start_view(fmap.free, fmap.meta), eye_height_m=1.5, bounds=fmap.bounds), indent=2) + "\n",
        encoding="utf-8")

    menu = root / "rooms.json"
    with only_one(root):
        if final.exists():
            old = out.with_suffix(".old")
            move_over(final, old)
            out.rename(final)
            shutil.rmtree(old, ignore_errors=True)
        else:
            out.rename(final)
        rooms = json.loads(menu.read_text(encoding="utf-8")) if menu.exists() else dict(schema_version=1, rooms=[])
        entry = dict(scene_id=scene, name=name, kind=kind)
        places = [i for i, r in enumerate(rooms["rooms"]) if r["scene_id"] == scene]
        if places:
            rooms["rooms"][places[0]] = entry
        else:
            rooms["rooms"].append(entry)
        tmp = menu.with_name("rooms.json.part")
        tmp.write_text(json.dumps(rooms, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        move_over(tmp, menu)
    return final


@contextmanager
def only_one(root: Path, patience: float = 60.0) -> Iterator[None]:
    """One program at a time changes the list of rooms; several rooms may be built at once."""
    lock, end = root / ".lock", time.time() + patience
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):                     # the second one on Windows, while it is being deleted
            if time.time() > end:
                raise ScanError(f"Another program is still writing to {root}") from None
            try:
                if time.time() - lock.stat().st_mtime > 40:            # left behind by a program that was killed
                    lock.unlink()
            except OSError:
                pass
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def replace_splats(scene: Path, full: Splats, lite: Optional[Splats] = None) -> None:
    """A better picture for a scene that may be open in a browser. The files keep their names."""
    manifest = json.loads((scene / "manifest.json").read_text(encoding="utf-8"))
    new = []
    for role, splats in (("full", full), ("lite", lite)):
        if splats is None:
            continue
        entry = manifest["asset_table"][manifest["assets"][role]]
        tmp = scene / (entry["uri"] + ".part")
        write_spz(tmp, splats)
        raw = tmp.read_bytes()
        entry.update(sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), gaussians=len(splats["xyz"]))
        new.append((tmp, scene / entry["uri"]))
    manifest["version"] = int(manifest.get("version", 1)) + 1
    tmp = scene / "manifest.json.part"
    tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for a, b in [*new, (tmp, scene / "manifest.json")]:
        move_over(a, b)


def move_over(new: Path, old: Path, patience: float = 15.0) -> None:
    """Puts a finished file in the place of another, or renames a folder. On Windows this has to wait while somebody still reads
    the old one."""
    end = time.time() + patience
    while True:
        try:
            new.replace(old)
            return
        except PermissionError:
            if time.time() > end:
                raise
            time.sleep(0.2)


def count_splats(path: Union[str, Path]) -> int:
    with gzip.open(path, "rb") as f:
        return struct.unpack("<IIIBB", f.read(14))[2]
