"""
Namma Space: finds the small things in a room and works on them until they look right.

Walls and floors are easy; what makes a room look real is small: rails and cables, posters and labels, bottles and books on a
shelf. After a first round over the whole room (pipeline/live/polish.py) every photo is compared with the model. Places that
differ, or that carry fine structure, are collected in 3D, joined into groups and sorted by what they are:

    print   flat with fine contrast: posters, papers, labels, patterns
    bar     long and thin: rails, legs, cables, frames
    thing   small and solid: bottles, books, shoes, a fan
    edge    where larger surfaces meet or end

Each group then gets its own steps, on cut-outs of the photos that show it best, at full size, in proportion to how wrong it
still looks. Groups get finer splats, and new ones where the photos show something that the model lacks.
"""

from __future__ import annotations

import time
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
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


def best_photos(g: Group, photos: Photos, use: Sequence[int], count: int = 10) -> List[Tuple[int, Tuple[int, int, int, int]]]:
    """Photos that show a group large and sharp, each with the cut-out around it."""
    corner = np.array([[g.low[0] if a else g.high[0], g.low[1] if b else g.high[1], g.low[2] if c else g.high[2]]
                       for a in (0, 1) for b in (0, 1) for c in (0, 1)])
    out = []
    for i in use:
        q = np.c_[corner, np.ones(8)] @ photos.w2c[i].T
        if q[:, 2].min() < 0.25:
            continue
        k = photos.k[i]
        u, v = q[:, 0] / q[:, 2] * k[0] + k[2], q[:, 1] / q[:, 2] * k[1] + k[3]
        full = max(1.0, (u.max() - u.min()) * (v.max() - v.min()))
        x0, x1, y0, y1 = max(0, u.min() - 24), min(k[4], u.max() + 24), max(0, v.min() - 24), min(k[5], v.max() + 24)
        if x1 - x0 < 32 or y1 - y0 < 32:
            continue
        inside = max(0.0, min(k[4], u.max()) - max(0, u.min())) * max(0.0, min(k[5], v.max()) - max(0, v.min())) / full
        if inside < 0.35:
            continue
        out.append((inside * min(1.0, full / 30000) ** 0.5 * photos.sharp[i], i, (int(x0), int(y0), int(np.ceil(x1)), int(np.ceil(y1)))))
    out.sort(key=lambda t: -t[0])
    return [(i, box) for _, i, box in out[:count]]


def finer(p: Painter, photos: Photos, groups: Sequence[Group], views: Sequence[Sequence[Tuple[int, Tuple[int, int, int, int]]]],
          budget: int) -> int:
    """Cuts splats of a group that are larger than two pixels in the photo that shows it best."""
    limit = np.zeros(len(groups) + 1)
    for j, (g, v) in enumerate(zip(groups, views)):
        if v:
            i = v[0][0]
            d = float(photos.w2c[i][2] @ [*(g.low + g.high) / 2, 1])
            limit[j + 1] = 1.6 * d / photos.k[i, 0]
    big = np.sort(p.logs, axis=1)[:, 1]                                # middle axis: size along the surface
    rows = np.nonzero((p.tag > 0) & (np.exp(big) > np.maximum(limit[p.tag], 0.0015)) & (limit[p.tag] > 0) & (p.op > 0.3))[0]
    if len(rows) * 3 > budget:
        rows = rows[np.argsort(-big[rows])[:budget // 3]]
    p.cut(rows)
    return len(rows)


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


def work_on(p: Painter, photos: Photos, views: Sequence[Tuple[int, Tuple[int, int, int, int]]], rng: np.random.Generator,
            rate: float, rounds: int = 3) -> int:
    """Some steps on one group: only the splats that show in its cut-outs are loaded, so a step takes a few milliseconds."""
    cut = [(i, *photos.cutout(i, *box)) for i, box in views]
    rows = np.unique(np.concatenate([p.showing(photos.w2c[i], k) for i, _, k in cut]))
    q = p.part(rows)
    for r in range(rounds):
        for c in rng.permutation(len(cut)):
            i, im, k = cut[c]
            q.step(im, photos.w2c[i], k, rates(rate, rate), sharpness=1.0, name=int(c))
    p.put(rows, q)
    return rounds * len(cut)


def improve(p: Painter, photos: Photos, depth: Callable[[int], Optional[np.ndarray]] = lambda i: None, seconds: float = 120,
            most: int = 1_600_000, hold: Sequence[int] = (), log: Log = lambda text: None, seed: int = 0) -> List[Group]:
    """The whole way: the room first, then its details. Stops when the time is used up."""
    rng = np.random.default_rng(seed)
    sharp = photos.sharp
    good = np.setdiff1d(np.nonzero(sharp >= np.percentile(sharp, 12))[0], np.asarray(hold, int))
    t0, order = time.time(), []
    part = lambda: (time.time() - t0) / seconds

    def room(until: float, a: float, b: float) -> int:
        """Steps on whole photos at half size; the step size falls from a to b."""
        nonlocal order
        start, count = part(), 0
        while part() < until:
            if not order:
                order = list(rng.permutation(good))
            i = order.pop()
            q = min(1.0, (part() - start) / max(1e-6, until - start))
            r = a * (b / a) ** q
            p.step(photos.small(i), photos.w2c[i], photos.half_k[i], rates(r, r), name=i)
            count += 1
        return count

    n = room(0.12, 1.6, 1.4)
    new = missing(p, photos, depth, good[::max(1, len(good) // 40)])
    n += room(0.50, 1.4, 0.7)
    p.drop((p.op < 0.05) & (p.free >= 0))
    log(f"whole room: {n} steps, {new:,} splats added in holes")

    look = good[::max(1, len(good) // 45)]
    groups = find(p, photos, look)
    if groups:
        views = [best_photos(g, photos, good) for g in groups]
        cut = finer(p, photos, groups, views, max(0, most - len(p.xyz)))
        weight = np.array([g.share * bool(v) for g, v in zip(groups, views)])
        if weight.sum() > 0:
            weight = np.sqrt(weight / weight.sum())
            weight /= weight.sum()
            start, m = part(), 0
            while part() < 0.93:
                j = int(rng.choice(len(groups), p=weight))
                m += work_on(p, photos, views[j], rng, 1.2 * 0.25 ** min(1.0, (part() - start) / (0.93 - start)))
            count = {k: sum(g.kind == k for g in groups) for k in KINDS}
            log(f"details: {len(groups)} groups (" + ", ".join(f"{v} {k}s" for k, v in count.items() if v)
                + f"), {cut:,} splats made finer, {m} steps on cut-outs")
    room(1.0, 0.35, 0.2)                                               # settle everything together
    p.drop((p.op < 0.05) & (p.free >= 0))
    return groups
