"""
Namma Space: quick fixes by hand, with the mouse (Fix page) or in Python.

    from pipeline.live.fixes import Room
    r = Room("../namma-space/round2/scn_...")
    r.move("Bed 1", dx=0.2, turn=5)              # metres along the room, degrees
    r.copy("Table 2", x=1.0, z=-0.5)
    r.remove("Table 4")
    r.replace("Cupboard 1", "cupboard")          # a clean simple model instead: bed, table, chair, cupboard, shelf, box
    r.box(x=0, z=1, length=1.2, width=0.6, height=0.75, name="New table")
    r.true_length((-3.1, 0), (3.1, 0), 6.21)      # one measured length sets the scale of the whole room
    print(r.save())                               # what could not be done, if anything

Every step is kept in fixes.json next to the scene and played again on the untouched build (folder original/), so steps can be
taken back, and a room that is built again keeps its fixes. Things are found by their place, not by numbers in the file.
Whatever was changed gets a blue outline and the words BY HAND. Where something was taken away, the floor and wall behind it
were never filmed: they say NOT SEEN.
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from pipeline import grid as gr
from pipeline import scan as sc

KEPT = ("full.spz", "lite.spz", "grid.json", "pois.json", "manifest.json", "build.json")
BLUE = (80, 160, 255)
MODELS = ("box", "bed", "table", "chair", "cupboard", "shelf")
Thing = Dict[str, Any]


class FixError(Exception):
    """The message says what to do."""


# ---------- the steps on splats ----------

class Cloud:
    """The splats of one file with their places in the room."""

    def __init__(self, path: Path, m: np.ndarray, margin: float) -> None:
        self.p, self.m, self.margin = sc.load_packed(path), m, margin
        self.scale = float(np.cbrt(np.linalg.det(m[:3, :3])))
        self.turn = m[:3, :3] / self.scale
        s = sc.unpack(self.p)
        self.world, self.alpha = s["xyz"] @ m[:3, :3].T + m[:3, 3], s["alpha"]

    def inside(self, t: Thing, walls: Sequence[Tuple[int, float]]) -> np.ndarray:
        """Splats of a thing: in its box, but not the floor it stands on nor the wall behind it."""
        a = math.radians(t.get("turn", 0))
        d = self.world - [t["x"], 0, t["z"]]
        u, v = d[:, 0] * math.cos(a) + d[:, 2] * math.sin(a), -d[:, 0] * math.sin(a) + d[:, 2] * math.cos(a)
        ok = (np.abs(u) < t["length"] / 2) & (np.abs(v) < t["width"] / 2) & (d[:, 1] > max(self.margin, t.get("y0", 0))) & (d[:, 1] < t.get("y1", 2.2))
        for axis, at in walls:
            ok &= np.abs(self.world[:, axis] - at) > self.margin
        return ok

    def keep(self, rows: np.ndarray) -> None:
        self.p, self.world, self.alpha = self.p.rows(rows), self.world[rows], self.alpha[rows]

    def add(self, more: sc.Packed, world: np.ndarray, alpha: np.ndarray) -> None:
        self.p = sc.Packed(self.p.frac, self.p.degree, *(np.concatenate([a, b]) for a, b in zip(self.p[2:], more[2:])))
        self.world, self.alpha = np.concatenate([self.world, world]), np.concatenate([self.alpha, alpha])

    def carried(self, rows: np.ndarray, t: Thing, to: Thing) -> Tuple[sc.Packed, np.ndarray, np.ndarray]:
        """Copies of splats, moved and turned about the vertical with the thing they belong to."""
        a = math.radians(to.get("turn", 0) - t.get("turn", 0))
        r = np.array([[math.cos(a), 0, -math.sin(a)], [0, 1, 0], [math.sin(a), 0, math.cos(a)]])
        lift = to.get("lift", 0.0)
        world = (self.world[rows] - [t["x"], 0, t["z"]]) @ r.T + [to["x"], lift, to["z"]]
        s = sc.unpack(self.p.rows(rows), sh=True)
        inner = self.turn.T @ r @ self.turn                            # the same turn, seen from inside the file
        s["xyz"] = (world - self.m[:3, 3]) @ np.linalg.inv(self.m[:3, :3]).T
        s["quat"] = turned(inner, s["quat"])
        if "sh" in s:
            s["sh"] = turn_shine(inner, s["sh"])
        return self.like(s), world, self.alpha[rows]

    def new(self, s: sc.Splats) -> None:
        """Splats given in the room."""
        inv = np.linalg.inv(self.m[:3, :3])
        q = dict(s, xyz=(s["xyz"] - self.m[:3, 3]) @ inv.T, size=s["size"] / self.scale, quat=turned(self.turn.T, s["quat"]))
        self.add(self.like(q), s["xyz"], s["alpha"])

    def like(self, s: sc.Splats) -> sc.Packed:
        more = sc.pack(s, self.p.frac)
        if more.sh.shape[1] != self.p.sh.shape[1]:
            more = more._replace(sh=np.full((len(more.pos), self.p.sh.shape[1]), 128, np.uint8))
        return more


def turned(r: np.ndarray, q: np.ndarray) -> np.ndarray:
    from scipy.spatial.transform import Rotation
    return (Rotation.from_matrix(r) * Rotation.from_quat(q)).as_quat() if len(q) else q


def turn_shine(r: np.ndarray, sh: np.ndarray) -> np.ndarray:
    """View-dependent colour (spherical harmonics, degree 1 to 3) of a turned thing."""
    d = np.random.default_rng(0).normal(size=(200, 3))
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    n = sh.shape[2]

    def basis(v: np.ndarray) -> np.ndarray:
        x, y, z = v.T
        out = [-0.4886025 * y, 0.4886025 * z, -0.4886025 * x]
        if n > 3:
            out += [1.0925484 * x * y, -1.0925484 * y * z, 0.3153915 * (3 * z * z - 1), -1.0925484 * x * z, 0.5462742 * (x * x - y * y)]
        if n > 8:
            out += [-0.5900436 * y * (3 * x * x - y * y), 2.8906114 * x * y * z, -0.4570458 * y * (5 * z * z - 1), 0.3731763 * z * (5 * z * z - 3),
                    -0.4570458 * x * (5 * z * z - 1), 1.4453057 * z * (x * x - y * y), -0.5900436 * x * (x * x - 3 * y * y)]
        return np.stack(out, 1)
    m = np.linalg.lstsq(basis(d), basis(d @ r), rcond=None)[0]          # basis(turned back) = basis @ m
    return np.einsum("ncj,kj->nck", sh, m)


# ---------- simple shapes ----------

def boxes(parts: Sequence[Tuple[float, float, float, float, float, float, Sequence[int]]], step: float = 0.05) -> sc.Splats:
    """Plain boxes: centre x, y, z, half sizes a, b, c (along x, y, z) and colour. Lighter on top, darker at the edges."""
    from pipeline.live.scene import Shape, to_splats
    from pipeline.live.paint import SUB
    out: List[Tuple[np.ndarray, ...]] = []
    for x, y, z, a, b, c, rgb in parts:
        half, centre = np.array([a, b, c]), np.array([x, y, z])
        for axis in range(3):
            for side in (-1, 1):
                p, q = [k for k in range(3) if k != axis]
                n, m = max(1, int(np.ceil(2 * half[p] / step))), max(1, int(np.ceil(2 * half[q] / step)))
                u, v = np.meshgrid((np.arange(n) + 0.5) / n * 2 - 1, (np.arange(m) + 0.5) / m * 2 - 1, indexing="ij")
                k = n * m
                xyz, normal, ua, va = (np.zeros((k, 3)) for _ in range(4))
                xyz[:, axis], xyz[:, p], xyz[:, q] = side * half[axis], u.ravel() * half[p], v.ravel() * half[q]
                normal[:, axis], ua[:, p], va[:, q] = side, 2 * half[p] / n, 2 * half[q] / m
                f = (np.arange(SUB) + 0.5) / SUB * 2 - 1
                uu, vv = u.ravel()[:, None] + f / n, v.ravel()[:, None] + f / m
                rim = np.maximum((np.abs(uu)[:, :, None] > 1 - 0.012 / half[p]), (np.abs(vv)[:, None, :] > 1 - 0.012 / half[q]))
                light = (1.08 if axis == 1 and side > 0 else 0.92 if axis == 0 else 0.84) * np.where(rim, 0.7, 1.0)
                out.append((xyz + centre, normal, ua, va, np.clip(light[..., None] * np.array(rgb, float), 0, 255)))
    xyz, normal, ua, va, colour = (np.concatenate(v) for v in zip(*out))
    return to_splats(Shape(xyz, normal, ua, va), colour.astype(np.float32), 7.0)


def model(kind: str, length: float, width: float, height: float, colour: Sequence[int]) -> sc.Splats:
    """A clean simple piece of furniture around the origin, long side along x."""
    l, w, h, c = length / 2, width / 2, height, list(colour)
    dark = [int(0.6 * v) for v in c]
    if kind == "table":
        leg = [(sx * (l - 0.03), (h - 0.04) / 2, sz * (w - 0.03), 0.02, (h - 0.04) / 2, 0.02, dark) for sx in (-1, 1) for sz in (-1, 1)]
        return boxes([(0, h - 0.02, 0, l, 0.02, w, c), *leg])
    if kind == "bed":
        return boxes([(0, h * 0.35, 0, l, h * 0.12, w, dark), (0, h * 0.74, 0, l - 0.02, h * 0.26, w - 0.02, c),
                      (-l + 0.22, h + 0.05, 0, 0.18, 0.05, w * 0.7, [235, 235, 230]),
                      *[(sx * (l - 0.04), h * 0.12, sz * (w - 0.04), 0.03, h * 0.12, 0.03, dark) for sx in (-1, 1) for sz in (-1, 1)]])
    if kind == "chair":
        seat = min(0.46, 0.55 * h)
        return boxes([(0, seat, 0, l, 0.02, w, c), (0, (h + seat) / 2, -w + 0.02, l, (h - seat) / 2, 0.02, c),
                      *[(sx * (l - 0.03), seat / 2, sz * (w - 0.03), 0.02, seat / 2, 0.02, dark) for sx in (-1, 1) for sz in (-1, 1)]])
    if kind == "cupboard":
        return boxes([(0, h / 2, 0, l, h / 2, w, c), (0, h / 2, w + 0.004, 0.006, h / 2 - 0.03, 0.004, dark),
                      *[(sx * 0.06, h * 0.52, w + 0.012, 0.008, 0.07, 0.01, [200, 200, 205]) for sx in (-1, 1)]])
    if kind == "shelf":
        n = max(2, int(round(h / 0.38)))
        return boxes([(sx * (l - 0.012), h / 2, 0, 0.012, h / 2, w, c) for sx in (-1, 1)]
                     + [(0, 0.012 + (h - 0.024) * i / n, 0, l - 0.024, 0.012, w, c) for i in range(n + 1)] + [(0, h / 2, -w + 0.006, l, h / 2, 0.006, dark)])
    return boxes([(0, h / 2, 0, l, h / 2, w, c)])


def placed(s: sc.Splats, x: float, z: float, turn: float, y: float = 0.0) -> sc.Splats:
    a = math.radians(turn)
    r = np.array([[math.cos(a), 0, -math.sin(a)], [0, 1, 0], [math.sin(a), 0, math.cos(a)]])
    return dict(s, xyz=s["xyz"] @ r.T + [x, y, z], quat=turned(r, s["quat"]))


def by_hand(t: Thing) -> sc.Splats:
    """Blue outline on the floor around a thing, and the words BY HAND in front of it."""
    l, w = t["length"] / 2 + 0.04, t["width"] / 2 + 0.04
    parts = [(0, 0.008, sz * w, l, 0.003, 0.012, BLUE) for sz in (-1, 1)] + [(sx * l, 0.008, 0, 0.012, 0.003, w, BLUE) for sx in (-1, 1)]
    print_ = np.zeros((14, 76), np.uint8)
    cv2.putText(print_, "BY HAND", (1, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.5, 255, 1)
    r, c = np.nonzero(print_ > 90)
    n, px = len(r), 0.0085
    rgb = np.tile(np.array(BLUE) / 255.0, (n, 1))
    text = dict(xyz=np.stack([(c - 38) * px, np.full(n, 0.01), w + 0.05 + r * px], 1), alpha=np.full(n, 0.97), rgb=rgb, f0=(rgb - 0.5) / sc.C0,
                size=np.tile([0.62 * px, 0.002, 0.62 * px], (n, 1)), quat=np.tile([0.0, 0, 0, 1], (n, 1)))
    line = boxes(parts, 0.1)
    s = {k: np.concatenate([line[k], text[k]]) for k in ("xyz", "alpha", "rgb", "f0", "size", "quat")}
    return placed(s, t["x"], t["z"], t.get("turn", 0))


def bare(cloud: Cloud, t: Thing, walls: Sequence[Tuple[int, float]], size: Sequence[float]) -> Optional[sc.Splats]:
    """NOT SEEN tiles for the floor and wall that a thing had hidden."""
    from pipeline.live.scene import Shape, mark, to_splats
    step, out = 0.05, []
    a = math.radians(t.get("turn", 0))
    r = 0.5 * math.hypot(t["length"], t["width"]) + step
    solid = cloud.alpha > 0.3

    def add(axis: int, at: float, side: float, b: np.ndarray, c: np.ndarray, ib: int, ic: int, near: np.ndarray) -> None:
        q = cloud.world[near]
        have = np.zeros((len(b), len(c)), np.int32)
        i, j = np.floor((q[:, ib] - b[0]) / step + 0.5).astype(int), np.floor((q[:, ic] - c[0]) / step + 0.5).astype(int)
        ok = (i >= 0) & (j >= 0) & (i < len(b)) & (j < len(c))
        np.add.at(have, (i[ok], j[ok]), 1)
        i, j = np.nonzero(have < 1)
        xyz, n, ua, va = (np.zeros((len(i), 3)) for _ in range(4))
        xyz[:, axis], xyz[:, ib], xyz[:, ic] = at, b[i], c[j]
        n[:, axis], ua[:, ib], va[:, ic] = side, step, step
        out.append((xyz, n, ua, va))
    x, z = np.arange(t["x"] - r, t["x"] + r, step), np.arange(t["z"] - r, t["z"] + r, step)
    x, z = x[np.abs(x) < size[0] / 2], z[np.abs(z) < size[1] / 2]
    if t.get("y0", 0) < 0.3 and len(x) and len(z):
        add(1, 0.0, 1, x, z, 0, 2, solid & (np.abs(cloud.world[:, 1]) < 0.05))
        xyz, n, ua, va = out.pop()
        d = xyz - [t["x"], 0, t["z"]]
        u, v = d[:, 0] * math.cos(a) + d[:, 2] * math.sin(a), -d[:, 0] * math.sin(a) + d[:, 2] * math.cos(a)
        ok = (np.abs(u) < t["length"] / 2 + 0.02) & (np.abs(v) < t["width"] / 2 + 0.02)
        out.append((xyz[ok], n[ok], ua[ok], va[ok]))
    for axis, at in walls:
        gap = abs((t["x"] if axis == 0 else t["z"]) - at) - 0.5 * (t["width"] if (axis == 2) == (abs(math.cos(a)) > 0.7) else t["length"])
        if gap > 0.35:
            continue
        o = 2 - axis
        c = x if o == 0 else z
        wide = 0.5 * (t["length"] if (axis == 2) == (abs(math.cos(a)) > 0.7) else t["width"])
        c = c[np.abs(c - (t["x"] if o == 0 else t["z"])) < wide]
        y = np.arange(max(0.025, t.get("y0", 0)), min(t.get("y1", 2.2), size[2]), step)
        if len(c) and len(y):
            add(axis, at, -np.sign(at), c, y, o, 1, solid & (np.abs(cloud.world[:, axis] - at) < 0.06))
    shape = Shape(*(np.concatenate(v) for v in zip(*out))) if out else None
    return to_splats(shape, mark(shape), 7.0) if shape is not None and len(shape.xyz) else None


# ---------- playing the steps ----------

def check(scene: Path) -> Dict[str, Any]:
    try:
        return json.loads((scene / "fixes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(schema_version=1, scene_id=scene.name, actions=[])


def room_size(scene: Path) -> List[float]:
    try:
        return [float(v) for v in json.loads((scene / "build.json").read_text(encoding="utf-8"))["size_m"]]
    except (OSError, ValueError, KeyError, TypeError):
        b = json.loads((scene / "manifest.json").read_text(encoding="utf-8"))["bounds"]
        return [b["maxX"] - b["minX"] + 0.3, b["maxZ"] - b["minZ"] + 0.3, 2.8]


def find_walls(cloud: Cloud, size: Sequence[float]) -> List[Tuple[int, float]]:
    """Where the four walls really are, near the outline."""
    out = []
    p = cloud.world[(cloud.alpha > 0.5) & (cloud.world[:, 1] > 0.3) & (cloud.world[:, 1] < 2.2)]
    for axis, half in ((0, size[0] / 2), (2, size[1] / 2)):
        for side in (-1, 1):
            v = p[:, axis]
            h, e = np.histogram(v, bins=np.arange(side * half - 0.4, side * half + 0.41, 0.02))
            k = int(np.argmax(h))
            out.append((axis, float((e[k] + e[k + 1]) / 2) if h[k] > 3 * max(1.0, np.median(h)) else side * half))
    return out


def replay(scene: Path, actions: Sequence[Dict[str, Any]]) -> List[str]:
    """Plays all steps on the untouched build and writes the scene. Returns what could not be done."""
    scene, base = Path(scene), Path(scene) / "original"
    if not base.is_dir():
        tmp = scene / "original.part"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        for f in KEPT:
            if (scene / f).is_file():
                shutil.copy2(scene / f, tmp / f)
        tmp.rename(base)
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    m = np.array(manifest["transform"]["world_from_splat"], float).reshape(4, 4).T
    size = room_size(base)
    files = [f for f in ("full.spz", "lite.spz") if (base / f).is_file()]
    # rooms from our own builder have exactly flat walls and floors, trained ones are a little rough
    clouds = {f: Cloud(base / f, m, 0.015 if (base / "build.json").is_file() else 0.035) for f in files}
    walls = find_walls(clouds[files[0]], size)
    places = json.loads((base / "pois.json").read_text(encoding="utf-8")) if (base / "pois.json").is_file() else None
    build = json.loads((base / "build.json").read_text(encoding="utf-8")) if (base / "build.json").is_file() else {}
    known = [dict(t) for t in build.get("things", [])]
    grid = json.loads((base / "grid.json").read_text(encoding="utf-8")) if (base / "grid.json").is_file() else None
    before = clouds[files[0]].world.copy(), clouds[files[0]].alpha.copy()
    failed, factor = [], 1.0

    for number, act in enumerate(actions, 1):
        do = act.get("do")
        try:
            if do == "true_length":
                a, b = np.array(act["a"], float), np.array(act["b"], float)
                far = float(np.linalg.norm(a - b))
                if not 0.3 < far or not 0.5 < act["metres"] / far < 2:
                    raise FixError("the two points and the length do not fit")
                factor *= act["metres"] / far
                continue
            t = dict(act.get("thing") or act.get("to") or {})
            for key in ("x", "z", "length", "width"):
                t[key] = float(t[key])
            to = dict(t, **(act.get("to") or {}))
            numbers = [float(q[key]) for q in (t, to) for key in ("x", "z", "length", "width", "turn", "y0", "y1", "lift") if q.get(key) is not None]
            if not np.isfinite(numbers).all() or min(t["length"], t["width"], float(to["length"]), float(to["width"])) <= 0.01:
                raise FixError("the sizes have to be more than nothing")
            if not -0.5 <= float(to.get("lift") or 0) <= size[2] or float(to.get("y1") or 1) <= float(to.get("y0") or 0):
                raise FixError("that height does not fit into the room")
            if do != "remove" and (abs(to["x"]) > size[0] / 2 + 0.3 or abs(to["z"]) > size[1] / 2 + 0.3):
                raise FixError("that place is outside the room")
            for f, c in clouds.items():
                if do in ("move", "copy", "remove", "replace"):
                    rows = c.inside(t, walls)
                    if f == files[0] and rows.sum() < 40:
                        raise FixError("nothing was found there")
                    if do in ("move", "copy"):
                        more = c.carried(rows, t, to)
                    if do in ("move", "remove", "replace"):
                        c.keep(~rows)
                        hidden = bare(c, t, walls, size)
                        if hidden is not None:
                            c.new(hidden)
                    if do in ("move", "copy"):
                        c.add(*more)
                if do in ("box", "replace"):
                    kind = act.get("model", "box")
                    if kind not in MODELS:
                        raise FixError(f"there is no model called {kind}")
                    c.new(placed(model(kind, to["length"], to["width"], float(to.get("y1", 0.75)) - float(to.get("y0", 0)), act.get("colour") or (150, 110, 70)),
                                 to["x"], to["z"], to.get("turn", 0), float(to.get("y0", 0))))
                if do in ("move", "copy", "box", "replace"):
                    c.new(by_hand(to))
            if do not in ("move", "copy", "remove", "replace", "box"):
                raise FixError(f"unknown step {do}")
            follow(places, known, do, t, to, act.get("name"))
        except (FixError, KeyError, TypeError, ValueError) as e:
            failed.append(f"Step {number} ({do} {(act.get('thing') or act.get('to') or {}).get('name', '')}): {e}")

    main = clouds[files[0]]
    if grid:
        grid = redraw(grid, manifest["bounds"], before, (main.world, main.alpha))
    if factor != 1.0:
        m = np.diag([factor, factor, factor, 1.0]) @ m
        manifest["transform"].update(world_from_splat=[float(v) for v in m.T.ravel()], scale=float(manifest["transform"]["scale"]) * factor)
        manifest["bounds"] = {k: round(v * factor, 3) for k, v in manifest["bounds"].items()}
        for k in ("x", "z"):
            manifest["start_pose"][k] = round(manifest["start_pose"][k] * factor, 3)
        grid = resize(grid, factor) if grid else None
        for p in (places or {}).get("pois", []):
            for part in ("position", "approach"):
                if part in p:
                    p[part] = {k: round(v * factor, 3) for k, v in p[part].items()}
        for t in known:
            t.update({k: t[k] * factor for k in ("x", "z", "length", "width", "y0", "y1") if k in t})
        if build.get("size_m"):
            build["size_m"] = [round(v * factor, 3) for v in build["size_m"]]
    if build:
        build["things"] = known
    write(scene, manifest, clouds, grid, places, build, base if not actions else None)
    return failed


def follow(places: Optional[Dict[str, Any]], known: List[Thing], do: str, t: Thing, to: Thing, name: Optional[str]) -> None:
    """Names go where their things go."""
    a, b = math.radians(t.get("turn", 0)), math.radians(to.get("turn", 0) - t.get("turn", 0))

    def there(x: float, z: float) -> bool:
        dx, dz = x - t["x"], z - t["z"]
        return abs(dx * math.cos(a) + dz * math.sin(a)) < t["length"] / 2 + 0.05 and abs(-dx * math.sin(a) + dz * math.cos(a)) < t["width"] / 2 + 0.05

    def moved(x: float, z: float) -> Tuple[float, float]:
        dx, dz = x - t["x"], z - t["z"]
        return round(to["x"] + dx * math.cos(b) - dz * math.sin(b), 3), round(to["z"] + dx * math.sin(b) + dz * math.cos(b), 3)
    pois = places["pois"] if places else []
    own = [p for p in pois if there(p["position"]["x"], p["position"]["z"])] if do in ("move", "copy", "remove") else []
    if do == "remove":
        for p in own:
            pois.remove(p)
        known[:] = [k for k in known if not there(k["x"], k["z"])]
    elif do == "move":
        for p in own:
            p["position"]["x"], p["position"]["z"] = moved(p["position"]["x"], p["position"]["z"])
            p.pop("approach", None)
        for k in known:
            if there(k["x"], k["z"]):
                k["x"], k["z"] = moved(k["x"], k["z"])
                k["turn"] = (k.get("turn", 0) + math.degrees(b)) % 180
    if do in ("copy", "box", "replace") and places is not None:
        label = str(name or to.get("name") or "Box")
        if do == "copy" and any(p["name"] == label for p in pois):
            label += " (copy)"
        if do != "replace":
            pois.append(dict(schema_version=1, poi_id="poi_" + sc.make_id(label, str(len(pois)), str(to["x"])), scene_id=places["scene_id"], name=label[:60],
                             category="furniture", aliases=[], position=dict(x=round(to["x"], 3), y=round(min(1.9, float(to.get("y1", 1)) + 0.25), 3), z=round(to["z"], 3)), yaw_deg=0))
            known.append(dict(name=label[:60], x=to["x"], z=to["z"], length=to["length"], width=to["width"], turn=to.get("turn", 0), y0=to.get("y0", 0.0),
                              y1=to.get("y1", 1.0), sure=1.0, confirmed=True, aliases=[]))


def redraw(grid: Dict[str, Any], bounds: Dict[str, float], before: Tuple[np.ndarray, np.ndarray], after: Tuple[np.ndarray, np.ndarray]) -> Dict[str, Any]:
    """The floor map changes only where the fixes changed something."""
    cfg = dict(cell_m=grid["cell_m"], height_band_m=[0.2, 1.7], agent_radius_m=grid["agent_radius_m"], occupied_opacity_sum=6.0, min_opacity=0.2, min_obstacle_m2=0.05,
               layers=dict(y0_m=grid["layers"]["y0_m"], dy_m=grid["layers"]["dy_m"], top_m=grid["layers"]["y0_m"] + grid["layers"]["dy_m"] * grid["layers"]["count"],
                           occupied_opacity_sum=1.5, min_opacity=0.2, min_obstacle_m2=0.02, tall_min_layers=4))
    free = gr.decode_free_bits(grid["free_bits_b64"], grid["width"], grid["height"])
    solid = gr.decode_free_bits(grid["layers"]["occupied_bits_b64"], grid["width"], grid["height"] * grid["layers"]["count"]).reshape(-1, grid["height"], grid["width"])
    maps = []
    for world, alpha in (before, after):
        low = (world[:, 1] > 0.05) & (world[:, 1] < 1.8)
        r, c = np.nonzero(free)
        k = len(r) // 2
        start = (grid["origin"][0] + (c[k] + 0.5) * grid["cell_m"], grid["origin"][1] + (r[k] + 0.5) * grid["cell_m"]) if len(r) else (0.0, 0.0)
        f, meta = gr.build_free_mask(world[low], alpha[low], bounds, start, cfg)
        maps.append((f, gr.build_layers(world, alpha, meta, bounds, cfg["layers"])[0]))
    (f0, l0), (f1, l1) = maps
    if f0.shape == free.shape:
        free = np.where(f0 != f1, f1, free)
    if l0.shape == solid.shape:
        solid = np.where(l0 != l1, l1, solid)
    n, part = cv2.connectedComponents(free.astype(np.uint8), connectivity=4)
    if n > 2:                                                          # keep the largest piece of floor
        free = part == 1 + int(np.argmax(np.bincount(part[part > 0].ravel())[1:]))
    out = dict(grid, free_bits_b64=gr.encode_free_bits(free))
    out["layers"] = dict(grid["layers"], occupied_bits_b64=gr.encode_free_bits(solid))
    return out


def resize(grid: Dict[str, Any], factor: float) -> Dict[str, Any]:
    """The floor map of a room that turned out larger or smaller."""
    w, h, n, cell = grid["width"], grid["height"], grid["layers"]["count"], grid["cell_m"]
    free = gr.decode_free_bits(grid["free_bits_b64"], w, h)
    solid = gr.decode_free_bits(grid["layers"]["occupied_bits_b64"], w, h * n).reshape(n, h, w)
    w2, h2 = int(np.ceil(w * factor)), int(np.ceil(h * factor))
    r, c = ((np.arange(h2) + 0.5) / factor).astype(int).clip(0, h - 1), ((np.arange(w2) + 0.5) / factor).astype(int).clip(0, w - 1)
    y = ((np.arange(n) + 0.5) / factor).astype(int).clip(0, n - 1)
    out = dict(grid, width=w2, height=h2, origin=[round(v * factor, 4) for v in grid["origin"]], cell_m=cell, free_bits_b64=gr.encode_free_bits(free[r][:, c]))
    out["layers"] = dict(grid["layers"], occupied_bits_b64=gr.encode_free_bits(solid[y][:, r][:, :, c]))
    return out


def write(scene: Path, manifest: Dict[str, Any], clouds: Dict[str, Cloud], grid: Optional[Dict[str, Any]], places: Optional[Dict[str, Any]], build: Dict[str, Any],
          untouched: Optional[Path] = None) -> None:
    """untouched: nothing was changed, so the splats come from this folder as they are."""
    import hashlib
    new = []

    def put(name: str, data: bytes) -> None:
        tmp = scene / (name + ".part")
        tmp.write_bytes(data)
        new.append((tmp, scene / name))
        for entry in manifest["asset_table"].values():
            if entry["uri"] == name:
                entry.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
                if name in clouds:
                    entry["gaussians"] = len(clouds[name].p.pos)
    text = lambda v, **k: (json.dumps(v, ensure_ascii=False, **k) + "\n").encode("utf-8")
    for name, c in clouds.items():
        if not untouched:
            sc.save_packed(scene / (name + ".part"), c.p)
        put(name, ((untouched / name) if untouched else scene / (name + ".part")).read_bytes())
    if grid:
        put("grid.json", text(grid))
    if places:
        put("pois.json", text(places, indent=2))
    if build:
        put("build.json", text(build, indent=1))
    current = json.loads((scene / "manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = int(current.get("version", 1)) + 1
    put("manifest.json", text(manifest, indent=2))
    for tmp, name in new:
        sc.move_over(tmp, name)


# ---------- for the page and for scripts ----------

def things(scene: Path) -> Dict[str, Any]:
    """What the Fix page shows: things with their outline, other places, size and the steps so far."""
    build = json.loads((scene / "build.json").read_text(encoding="utf-8")) if (scene / "build.json").is_file() else {}
    places = json.loads((scene / "pois.json").read_text(encoding="utf-8"))["pois"] if (scene / "pois.json").is_file() else []
    try:
        listed = json.loads((scene.parent / "rooms.json").read_text(encoding="utf-8"))["rooms"]
        name = next((r["name"] for r in listed if r["scene_id"] == scene.name), scene.name)
    except (OSError, ValueError, KeyError):
        name = scene.name
    known = [dict(t, name=t["name"] + ("" if t.get("confirmed") else "?")) for t in build.get("things", [])]
    return dict(name=name, size=room_size(scene), things=known, note=build.get("note", ""),
                places=[dict(name=p["name"], x=p["position"]["x"], z=p["position"]["z"]) for p in places], actions=check(scene)["actions"])


def save_steps(scene: Path, actions: Sequence[Dict[str, Any]]) -> List[str]:
    actions = [a for a in actions if isinstance(a, dict)][:500]
    with sc.only_one(scene):                                           # two open Fix pages, or a script beside one
        failed = replay(scene, actions)
        tmp = scene / "fixes.json.part"
        tmp.write_text(json.dumps(dict(schema_version=1, scene_id=scene.name, actions=actions), indent=1, ensure_ascii=False), encoding="utf-8")
        sc.move_over(tmp, scene / "fixes.json")
    return failed


def walkable(scene: Path) -> float:
    """Square metres of floor that can be walked on."""
    try:
        g = json.loads((scene / "grid.json").read_text(encoding="utf-8"))
        return float(gr.decode_free_bits(g["free_bits_b64"], g["width"], g["height"]).sum() * g["cell_m"] ** 2)
    except (OSError, ValueError, KeyError):
        return 0.0


def rename(scene: Path, old: str, new: str) -> None:
    """Confirms or corrects a name, in the scene and in the untouched build, so that later steps keep it."""
    new = new.strip()[:60]
    if not new:
        raise FixError("a name is needed")
    if any(t["name"].rstrip("?").lower() == new.rstrip("?").lower() != old.rstrip("?").lower() for t in things(scene)["things"]):
        raise FixError(f"There is already something called {new}")
    for folder in (scene, scene / "original"):
        for file, key in (("pois.json", "pois"), ("build.json", "things")):
            path = folder / file
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data.get(key, []):
                if item["name"].rstrip("?") == old.rstrip("?"):
                    item["name"] = new
                    if key == "things":
                        item["confirmed"] = True
            if key == "pois":
                raw = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
                tmp = path.with_name(path.name + ".part")
                tmp.write_bytes(raw)
                import hashlib
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                for entry in manifest["asset_table"].values():
                    if entry["uri"] == file:
                        entry.update(sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
                sc.move_over(tmp, path)
                tmp = folder / "manifest.json.part"
                tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
                sc.move_over(tmp, folder / "manifest.json")
            else:
                path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def from_page(scene: Path, what: str, body: Dict[str, Any], site: Path) -> Dict[str, Any]:
    try:
        if what == "fixes":
            if not isinstance(body.get("actions"), list):
                raise FixError("no steps were sent")
            before = walkable(scene)
            return dict(failed=save_steps(scene, body["actions"]), floor=[round(before, 1), round(walkable(scene), 1)])
        if what == "name":
            rename(scene, str(body.get("old", "")), str(body.get("new", "")))
            return dict(ok=True)
    except FixError as e:
        return dict(error=str(e))
    return dict(error="unknown")


class Room:
    """Fixes from a Python script. Nothing changes on disk before save()."""

    def __init__(self, scene: Union[str, Path]) -> None:
        self.scene = Path(scene)
        if not (self.scene / "manifest.json").is_file():
            raise FixError(f"{scene} is not a scene folder")
        self.actions = list(check(self.scene)["actions"])

    @property
    def things(self) -> List[Thing]:
        """Things with a known outline, as they are on disk now."""
        return things(self.scene)["things"]

    def thing(self, name: Union[str, Thing]) -> Thing:
        """By name ("Bed 1", with or without the question mark), or an outline of your own:
        dict(x, z, length, width) and, if needed, turn, y0, y1."""
        if isinstance(name, dict):
            return dict(dict(turn=0.0, y0=0.0, y1=2.2, name=name.get("name", "")), **name)
        for t in self.things:
            if t["name"].rstrip("?").lower() == name.rstrip("?").lower():
                more = 0.06                                            # a little room around it, so that nothing stays behind
                return dict(name=t["name"], x=t["x"], z=t["z"], length=t["length"] + more, width=t["width"] + more, turn=t.get("turn", 0), y0=t.get("y0", 0), y1=t["y1"] + 0.45)
        raise FixError(f"There is no thing called {name}. There are: " + ", ".join(t["name"] for t in self.things))

    def move(self, name: Union[str, Thing], dx: float = 0, dz: float = 0, turn: float = 0, lift: float = 0) -> None:
        t = self.thing(name)
        self.actions.append(dict(do="move", thing=t, to=dict(x=t["x"] + dx, z=t["z"] + dz, turn=t["turn"] + turn, lift=lift)))

    def copy(self, name: Union[str, Thing], x: float, z: float, turn: Optional[float] = None) -> None:
        t = self.thing(name)
        self.actions.append(dict(do="copy", thing=t, to=dict(x=x, z=z, turn=t["turn"] if turn is None else turn)))

    def remove(self, name: Union[str, Thing]) -> None:
        self.actions.append(dict(do="remove", thing=self.thing(name)))

    def replace(self, name: Union[str, Thing], model: str, colour: Optional[Sequence[int]] = None, height: Optional[float] = None) -> None:
        t = self.thing(name)
        self.actions.append(dict(do="replace", thing=t, to=dict(y0=0.0, y1=height or max(0.3, t["y1"] - 0.45)), model=model, colour=list(colour) if colour else None))

    def box(self, x: float, z: float, length: float, width: float, height: float, y: float = 0, turn: float = 0, name: str = "Box", model: str = "box",
            colour: Optional[Sequence[int]] = None) -> None:
        self.actions.append(dict(do="box", to=dict(x=x, z=z, length=length, width=width, turn=turn, y0=y, y1=y + height, name=name), name=name, model=model,
                                 colour=list(colour) if colour else None))

    def true_length(self, a: Sequence[float], b: Sequence[float], metres: float) -> None:
        self.actions.append(dict(do="true_length", a=list(a), b=list(b), metres=metres))

    def undo(self) -> None:
        if self.actions:
            self.actions.pop()

    def save(self) -> List[str]:
        return save_steps(self.scene, self.actions)
