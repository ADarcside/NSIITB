"""
Namma Space: finds the small things in a room and works on them until they look right.

Walls and floors are easy; what makes a room look real is small: rails and cables, posters and labels, bottles and books on a
shelf. After a first round over the whole room (pipeline/live/polish.py) every photo is compared with the model. Places that
differ, or that carry fine structure, are collected in 3D, joined into groups and sorted by what they are:

    print   flat with fine contrast: posters, papers, labels, patterns
    bar     long and thin: rails, legs, cables, frames
    thing   small and solid: bottles, books, shoes, a fan
    edge    where larger surfaces meet or end

The second round works only on the parts of the photos that show such a group, at full size instead of half, and there on the two
thirds that still look worst. New splats are added where the photos show something that the model lacks.
"""

from __future__ import annotations

import time
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np

from pipeline.live.polish import Painter, rates

CELL = 0.08
KINDS = ("print", "bar", "thing", "edge")
Log = Callable[[str], None]


class Group(NamedTuple):
    kind: str
    low: np.ndarray                       # box (m)
    high: np.ndarray
    cells: int
    wrong: float                          # mean difference to the photos, 0 to 1
    share: float                          # how much of all difference sits here


class Photos:
    """Photos with evened-out brightness, full size and half size, 0 to 1."""

    def __init__(self, images: Sequence[np.ndarray], gain: np.ndarray, w2c: np.ndarray, k: np.ndarray, sharp: np.ndarray) -> None:
        self.w2c, self.k, self.sharp = w2c, k, sharp
        self.half_k = k * 0.5
        self.full = [np.asarray(i) for i in images]                    # bytes, to save memory
        self.gain = gain.astype(np.float32) / 255
        self.half = [cv2.resize(i, (int(q[4]), int(q[5])), interpolation=cv2.INTER_AREA) for i, q in zip(self.full, self.half_k)]

    def __len__(self) -> int:
        return len(self.full)

    def small(self, i: int) -> np.ndarray:
        return self.half[i].astype(np.float32) * self.gain[i]

    def cutout(self, i: int, x0: int, y0: int, x1: int, y1: int) -> Tuple[np.ndarray, np.ndarray]:
        k = self.k[i].copy()
        k[2:] = k[2] - x0, k[3] - y0, x1 - x0, y1 - y0
        return self.full[i][y0:y1, x0:x1].astype(np.float32) * self.gain[i], k


def contrast(photo: np.ndarray) -> np.ndarray:
    """How much happens around a pixel: 0 on a plain wall, near 1 on print."""
    g = cv2.cvtColor(photo, cv2.COLOR_RGB2GRAY)
    e = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    return np.minimum(1, cv2.GaussianBlur(e, (0, 0), 2.0) * 1.5)


def find(p: Painter, photos: Photos, use: Sequence[int], most: int = 60) -> List[Group]:
    """Compares the model with the photos, marks the splats of every group (p.tag, from 1) and returns the groups."""
    n = len(p.xyz)
    total = np.zeros((n, 3))
    for i in use:
        im = photos.small(i)
        order, s = p.measure(np.dstack([im, contrast(im)]), photos.w2c[i], photos.half_k[i])
        total[order] += s
    show = total[:, 2] > 0.5
    p.busy[:] = np.where(show, total[:, 1] / np.maximum(total[:, 2], 1e-9), 1)
    # collect in cubes of 8 cm
    low = p.xyz[show].min(0)
    c = np.floor((p.xyz - low) / CELL).astype(np.int64)
    dims = c[show].max(0) + 1
    ok = show & (c >= 0).all(1) & (c < dims).all(1)
    flat = np.where(ok, (c[:, 0] * dims[1] + c[:, 1]) * dims[2] + c[:, 2], 0)
    size = int(np.prod(dims))
    add = lambda v: np.bincount(flat[ok], v[ok], size)
    area = np.maximum(add(total[:, 2]), 1e-9)
    wrong, busy = add(total[:, 0]) / area, add(total[:, 1]) / area
    seen = add(np.ones(n)) >= 4

    # shape of the surface in and around each cube
    w = total[:, 2] * p.op
    mass = add(w)
    from scipy.ndimage import uniform_filter
    around = lambda v: uniform_filter(v.reshape(dims), 3, mode="constant").ravel()
    m0 = np.maximum(around(mass), 1e-9)
    x = p.xyz - low
    mean = np.stack([around(add(w * x[:, a])) / m0 for a in range(3)], 1)
    cov = np.zeros((size, 3, 3))
    for a in range(3):
        for b in range(a, 3):
            cov[:, a, b] = cov[:, b, a] = around(add(w * x[:, a] * x[:, b])) / m0 - mean[:, a] * mean[:, b]
    at = np.nonzero(seen)[0]
    ev = np.sqrt(np.maximum(np.linalg.eigvalsh(cov[at]), 0))           # small, middle, long half axis
    full = around(seen.astype(float))[at] * 27                         # cubes filled around: a bar has few
    kind = np.full(size, -1)
    is_flat = (ev[:, 0] < 0.014) & (ev[:, 1] > 0.035)
    is_bar = (ev[:, 1] < 0.55 * ev[:, 2]) & (full <= 11)
    base = np.median(wrong[at])
    fine, bad = busy[at] > 0.22, wrong[at] > max(1.35 * base, 0.035)
    kind[at] = np.where(is_bar & (fine | bad), 1, np.where(is_flat & fine, 0, np.where(is_flat & bad, 3, np.where(fine | bad, 2, -1))))

    from scipy.ndimage import label
    tag, groups = np.zeros(size, np.int64), []
    for q in range(4):
        part, count = label((kind == q).reshape(dims), np.ones((3, 3, 3)))
        part = part.ravel()
        cells = np.bincount(part, minlength=count + 1)
        score = np.bincount(part, wrong * area, count + 1)
        spread = np.bincount(part, area, count + 1)
        for g in np.nonzero(cells >= (3 if q else 2))[0]:
            if g:
                groups.append((float(score[g]), q, part == g, int(cells[g]), float(score[g] / max(spread[g], 1e-9))))
    groups.sort(key=lambda t: -t[0])
    whole, out = float((wrong * area).sum()), []
    p.tag[:] = 0
    for score, q, where, cells, mean_wrong in groups[:most]:
        i = np.stack(np.unravel_index(np.nonzero(where)[0], dims), 1)
        # a long chain of cubes is cut into pieces of at most 1.2 m, so that a cut-out of a photo stays small
        for piece in pieces(i, int(1.2 / CELL)):
            f = (piece[:, 0] * dims[1] + piece[:, 1]) * dims[2] + piece[:, 2]
            tag[f] = len(out) + 1
            out.append(Group(KINDS[q], low + piece.min(0) * CELL, low + (piece.max(0) + 1) * CELL, len(piece),
                             float((wrong[f] * area[f]).sum() / area[f].sum()), float((wrong[f] * area[f]).sum() / whole)))
    p.tag[ok] = tag[flat[ok]]
    return out


def pieces(cells: np.ndarray, longest: int) -> List[np.ndarray]:
    span = cells.max(0) - cells.min(0) + 1
    a = int(np.argmax(span))
    if span[a] <= longest:
        return [cells]
    cut = cells[:, a] < cells[:, a].min() + span[a] / 2
    return pieces(cells[cut], longest) + pieces(cells[~cut], longest)


def missing(p: Painter, photos: Photos, depth: Callable[[int], Optional[np.ndarray]], use: Sequence[int], step: int = 3) -> int:
    """New splats where the model leaves a hole or is clearly wrong in front, placed at the measured depth."""
    xyz, rgb, size = [], [], []
    for i in use:
        z = depth(i)
        if z is None:
            continue
        im, k = photos.small(i), photos.half_k[i]
        out = p.draw(photos.w2c[i], k)
        h, w = im.shape[:2]
        z = cv2.resize(z, (w, h), interpolation=cv2.INTER_NEAREST)
        hole = (out[..., 3] < 0.6) & (z > 0.2)
        r, c = np.nonzero(hole[::step, ::step])
        r, c = r * step, c * step
        if not len(r):
            continue
        d = z[r, c]
        q = np.stack([(c + 0.5 - k[2]) / k[0] * d, (r + 0.5 - k[3]) / k[1] * d, d], 1)
        m = photos.w2c[i]
        xyz.append((q - m[:, 3]) @ m[:, :3])
        rgb.append(im[r, c])
        size.append(0.6 * step * d / k[0])
    if not xyz:
        return 0
    xyz, rgb, size = np.concatenate(xyz), np.concatenate(rgb), np.concatenate(size)
    p.add(xyz, rgb.clip(0, 1), size, np.zeros(len(xyz), np.int32))
    return len(xyz)


def calm(p: Painter, reach: float = 0.06, near: float = 0.07, plain: float = 0.4, rounds: int = 3) -> int:
    """Where the photos show nothing but paint or cloth, only their noise can be learnt, and it shows as strokes. There every splat
    takes the mean colour of its neighbours that have about the same colour (within near, 0 to 1). Edges and shadows stay."""
    from scipy.spatial import cKDTree
    rows = np.nonzero((p.busy < plain) & (p.free >= 0))[0]
    if len(rows) < 100:
        return 0
    d, j = cKDTree(p.xyz[rows]).query(p.xyz[rows], 32, distance_upper_bound=3 * reach, workers=-1)
    w = (np.exp(-d ** 2 / (2 * reach ** 2))).astype(np.float32)        # 0 where there are fewer neighbours
    j = np.minimum(j, len(rows) - 1).astype(np.int32)
    w *= p.op[rows][j]
    colour = p.rgb[rows]
    for _ in range(rounds):
        colour = _share(colour, j, w, near)
    p.rgb[rows] = colour
    return len(rows)


@nb.njit(parallel=True, cache=True, fastmath=True)
def _share(colour, j, w, near):
    out = np.empty_like(colour)
    for i in nb.prange(len(colour)):
        a = b = c = s = np.float32(0)
        for q in range(j.shape[1]):
            r, g, h = colour[j[i, q], 0], colour[j[i, q], 1], colour[j[i, q], 2]
            e = (r - colour[i, 0]) ** 2 + (g - colour[i, 1]) ** 2 + (h - colour[i, 2]) ** 2
            f = w[i, q] * np.exp(-e / (2 * near * near))
            a, b, c, s = a + f * r, b + f * g, c + f * h, s + f
        if s > 1e-6:
            out[i, 0], out[i, 1], out[i, 2] = a / s, b / s, c / s
        else:
            out[i] = colour[i]
    return out


def improve(p: Painter, photos: Photos, depth: Callable[[int], Optional[np.ndarray]] = lambda i: None, rounds: float = 6,
            seconds: float = 600, hold: Sequence[int] = (), log: Log = lambda text: None, seed: int = 0) -> List[Group]:
    """The whole way: the room first, on photos of half size; then only the screen tiles that show details, at full size.
    rounds: how often the first part goes through all photos. seconds: stop in time, whatever is reached."""
    rng, t0 = np.random.default_rng(seed), time.time()
    good = np.setdiff1d(np.nonzero(photos.sharp >= np.percentile(photos.sharp, 12))[0], np.asarray(hold, int))
    bag: List[int] = []

    def pick() -> int:
        if not bag:
            bag.extend(int(i) for i in rng.permutation(good))
        return bag.pop()

    def room(steps: int, r: Tuple[float, float], move: Tuple[float, float], until: float) -> int:
        """Whole photos; step sizes fall from the first to the second value."""
        for n in range(steps):
            q = max(n / steps, (time.time() - t0) / (until * seconds))
            if q >= 1:
                return n
            i = pick()
            p.step(photos.small(i), photos.w2c[i], photos.half_k[i], rates(move[0] * (move[1] / move[0]) ** q, r[0] * (r[1] / r[0]) ** q), name=i)
        return steps

    steps = int(np.clip(rounds * len(good), 300, 2200))
    n = room(steps // 8, (1.6, 1.5), (1.0, 0.8), 0.1)
    new = missing(p, photos, depth, good[::max(1, len(good) // 40)])
    n += room(steps - steps // 8, (1.5, 0.5), (0.8, 0.1), 0.65)
    p.drop((p.op < 0.05) & (p.free >= 0))
    log(f"whole room: {n} steps, {new:,} splats added in holes")

    groups = find(p, photos, good[::max(1, len(good) // 45)])
    if groups:
        last: Dict[int, np.ndarray] = {}
        m, want = 0, steps // 3
        for m in range(want):
            q = max(m / want, ((time.time() - t0) / seconds - 0.65) / 0.27)
            if q >= 1:
                break
            i = pick()
            k = photos.k[i]
            w, h = int(k[4]), int(k[5])
            if i not in last:
                last[i] = p.where(p.tag > 0, photos.w2c[i], k)
            shows = last[i] > 0
            if not shows.any():
                continue
            active = shows & (last[i] >= np.quantile(last[i][shows], 0.35))                    # the two thirds that look worst
            loss = p.step(photos.cutout(i, 0, 0, w, h)[0], photos.w2c[i], k, rates(0.3 * 0.3 ** q, 0.8 * 0.4 ** q), sharpness=1.0,
                          name=-1 - i, active=active)
            last[i] = np.where(active, np.maximum(loss, 1e-6), last[i])
        kinds = {k: sum(g.kind == k for g in groups) for k in KINDS}
        log(f"details: {len(groups)} groups (" + ", ".join(f"{v} {k}s" for k, v in kinds.items() if v)
            + f"), {m + 1} steps on them")
    room(steps // 15, (0.25, 0.2), (0.05, 0.05), 1.0)                    # settle everything together
    p.drop((p.op < 0.05) & (p.free >= 0))
    calm(p)
    return groups
