"""
Namma Space: finds the small things in a room and works on them until they look right.

Walls and floors are easy; what makes a room look real is small: rails and cables, posters and labels, bottles and books on a
shelf. After a first round over the whole room (pipeline/live/polish.py) every photo is compared with the model. Places that
differ, or that carry fine structure, are collected in 3D, joined into groups and sorted by what they are:

    print   flat with fine contrast: posters, papers, labels, patterns
    bar     long and thin: rails, legs, cables, frames
    thing   small and solid: bottles, books, shoes, a fan
    edge    where larger surfaces meet or end

Then every place learns at full photo size from its best photos: close, head-on, sharp and hardly smeared by the moving hand. How long the photos were exposed, and so how much they are smeared, is found by trying (exposed). Halfway, splats that
are too coarse for what the photos show in their place are cut finer. New splats are added where the model leaves a hole.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np

from pipeline.live import paint
from pipeline.live.polish import T, Painter, rates

CELL = 0.08
KINDS = ("print", "bar", "thing", "edge")
# which photos teach a place: its best so many, its very best, share of a screen tile that must be among them. Every drawing is
# smeared like the photo before the two are compared, so photos from a moving hand help too; only the last touch is for the best few.
MANY, FEW = (40, 12, 0.05), (12, 4, 0.2)
Log = Callable[[str], None]


class Group(NamedTuple):
    kind: str
    low: np.ndarray                       # box (m)
    high: np.ndarray
    cells: int
    wrong: float                          # mean difference to the photos, 0 to 1
    share: float                          # how much of all difference sits here


class Photos:
    """Photos with evened-out brightness, full size and half size, 0 to 1, how the moving hand smeared them, and where each of them
    is worth learning from. part: 1 for full size, 0.5 for half."""

    def __init__(self, images: Sequence[np.ndarray], gain: np.ndarray, views: paint.Views, surface: Optional[Any] = None,
                 front: Optional[np.ndarray] = None, shrink: float = 1.0) -> None:
        """surface: tiles with xyz, normal and ua; front: how far away the surface is, in a copy of every photo that is shrink times
        smaller."""
        self.views, self.w2c, self.k, self.sharp = views, views.w2c.copy(), views.k, views.sharp
        self.half_k = views.k * 0.5
        self.full = [np.asarray(i) for i in images]                    # bytes, to save memory
        self.gain = gain.astype(np.float32) / 255
        self.half = [cv2.resize(i, (int(q[4]), int(q[5])), interpolation=cv2.INTER_AREA) for i, q in zip(self.full, self.half_k)]
        self.surface, self.front, self.shrink = surface, front, shrink
        self.exposure = 0.0                                            # seconds
        self.good: Dict[float, List[np.ndarray]] = {}
        self.best: Dict[float, List[np.ndarray]] = {}

    def __len__(self) -> int:
        return len(self.full)

    def small(self, i: int) -> np.ndarray:
        return self.half[i].astype(np.float32) * self.gain[i]

    def at(self, i: int, part: float) -> Tuple[np.ndarray, np.ndarray]:
        """The photo at this size, and its camera."""
        return (self.small(i), self.half_k[i]) if part < 1 else (self.full[i].astype(np.float32) * self.gain[i], self.k[i])

    def tiles(self, i: int, part: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """For the middle of every screen tile: direction (right and down for every metre ahead), and how far away the surface is."""
        k = self.k[i] * part
        x, y = np.meshgrid((np.arange(0, k[4], T) + T / 2 - k[2]) / k[0], (np.arange(0, k[5], T) + T / 2 - k[3]) / k[1])
        if self.front is None:
            return x, y, np.full(x.shape, 2.0)
        h, w = self.front.shape[1:]
        return x, y, self.front[i][np.clip(((y * k[1] + k[3]) / part / self.shrink).astype(int), 0, h - 1),
                                   np.clip(((x * k[0] + k[2]) / part / self.shrink).astype(int), 0, w - 1)].clip(0.3, 8)

    def pace(self, use: Sequence[int]) -> np.ndarray:
        """How many pixels per second the middle of each photo moved."""
        far = [float(np.median(self.tiles(i, 1.0)[2])) for i in use]
        return np.array([np.hypot(*paint.smear.py_func(self.views.move[i], 0.0, 0.0, d, *self.k[i][:2])) for i, d in zip(use, far)])

    def smear(self, i: int, part: float = 1.0, exposure: Optional[float] = None) -> Optional[np.ndarray]:
        """How far every screen tile moved while the photo was taken: x and y in pixels. None if nobody can see it."""
        time_ = self.exposure if exposure is None else exposure
        if not time_:
            return None
        k = self.k[i] * part
        move = np.stack(paint.smear.py_func(self.views.move[i] * time_, *self.tiles(i, part), k[0], k[1]), -1).reshape(-1, 2)
        return move.astype(np.float32) if np.hypot(*move.T).max() > 0.7 else None

    def choose(self, many: int, few: int = 3, least: float = 0.34) -> None:
        """Which screen tiles of a photo to learn from. good: where it is among the best many photos for at least this share of the
        surface, best: among the best few. A place that only smeared photos show learns from these."""
        if self.surface is None:
            self.good = {q: [np.ones(-int(-k[4] * q // T) * -int(-k[5] * q // T), bool) for k in self.k] for q in (0.5, 1.0)}
            self.best = self.good
            return
        s, v = self.surface, self.views
        pick, _ = paint.choose(s.xyz, s.normal, self.w2c, v.k, v.sharp, v.move * self.exposure, self.front, self.shrink, many)
        half = 0.5 * float(np.median(np.linalg.norm(s.ua, axis=1)))
        for to, number in ((self.good, many), (self.best, few)):
            first = np.ascontiguousarray(pick[:, :number])
            for q in (0.5, 1.0):
                share = paint.where_best(s.xyz, s.normal, half, self.w2c, v.k, self.front, self.shrink, first, q, T)
                to[q] = [m[:-int(-k[4] * q // T) * -int(-k[5] * q // T)] >= least for m, k in zip(share, self.k)]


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
        off = np.abs(p.seen_as(photos.w2c[i], photos.half_k[i], photos.smear(i, 0.5))[..., :3] - im).mean(2)
        order, s = p.measure(np.dstack([off, contrast(im)]), photos.w2c[i], photos.half_k[i])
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


def per_tile(v: np.ndarray) -> np.ndarray:
    """Sum over every screen tile."""
    h, w = v.shape
    ny, nx = -(-h // T), -(-w // T)
    return np.pad(v, ((0, ny * T - h), (0, nx * T - w))).reshape(ny, T, nx, T).sum((1, 3))


GREY = np.array([0.299, 0.587, 0.114], np.float32)


def exposed(p: Painter, photos: Photos, use: Sequence[int], log: Log = lambda text: None) -> float:
    """How long the photos were exposed (seconds), 0 if they are not smeared: photos taken while the camera turned fast are compared
    with drawings that are smeared more and more. What fits best is the time. The model should have learnt from photos of quiet moments
    only. It is still soft; how much, these photos tell, and the others are made as soft before they are compared. Any blur helps a
    little where the model is not exact, so the smear along the motion must fit clearly better than the same smear across it."""
    order = np.asarray(use)[np.argsort(photos.pace(use))]
    n = len(order)
    softer, times = np.array([0, 0.5, 0.7, 0.9, 1.2, 1.5, 1.9, 2.4]), np.r_[0, 2.0 ** np.arange(-9, -3.4, 0.25)]

    def compare(some: np.ndarray, blur: Sequence[float], tries: Sequence[float], across: bool = False) -> np.ndarray:
        wrong = np.zeros((len(blur), len(tries)))
        for i in np.unique(some):
            im, k = photos.at(i, 0.5)
            drawn = p.seen_as(photos.w2c[i], k)
            busy = per_tile(contrast(drawn[..., :3]))
            there = busy >= max(0.15 * T * T, np.quantile(busy, 0.6))
            if there.sum() < 20:
                continue
            where = np.repeat(np.repeat(there, T, 0), T, 1)[:im.shape[0], :im.shape[1]]
            soft = [cv2.GaussianBlur(im, (0, 0), b) if b else im for b in blur]
            level = im[where].mean(0) / np.maximum(drawn[where][:, :3].mean(0), 1e-3)
            for j, t in enumerate(tries):
                move = photos.smear(i, 0.5, t)
                if across and move is not None:
                    move = np.ascontiguousarray(move[:, ::-1] * np.float32([-1, 1]))
                seen = p.smeared(drawn, move, there.ravel())[where][:, :3] * level
                for b in range(len(blur)):
                    wrong[b, j] += np.abs(seen - soft[b][where]).mean()
        return wrong

    blur = softer[np.argmin(compare(order[:max(4, n // 16)][:14], softer, [0]))]
    some = order[np.linspace(0.55 * n, 0.95 * n - 1, 20).astype(int)]
    wrong = compare(some, [blur], times)[0]
    j = int(np.argmin(wrong))
    if j == 0 or wrong[j] > 0.985 * wrong[0] or wrong[j] > 0.99 * compare(some, [blur], times[j:j + 1], True)[0, 0]:
        return 0.0
    time_ = float(times[j])
    if 1 < j < len(times) - 1:                                         # between the steps
        a, b, c = wrong[j - 1:j + 2]
        time_ *= 2.0 ** (0.125 * (a - c) / max(a + c - 2 * b, 1e-9))
    log(f"the photos were exposed for 1/{1 / time_:.0f} s, that smears half of them by more than {time_ * np.median(photos.pace(use)):.0f} pixels")
    return time_


def aim(p: Painter, photos: Photos, use: Sequence[int], rounds: int = 2, part: float = 0.5) -> float:
    """Turns and moves every camera a little, until the drawing lies exactly on its photo (least squares on the differences).
    Returns how many pixels the middle of a photo moved, in the median."""
    from scipy.spatial.transform import Rotation
    hold = np.diag(13 / np.array([0.004] * 3 + [0.01] * 3) ** 2)       # rather not more than 0.2 degrees and 1 cm
    way = []
    for i in use:
        im, k = photos.at(i, part)
        one = np.stack([np.stack(paint.smear.py_func(e, *photos.tiles(i, part), k[0], k[1])) for e in np.eye(6)])      # (6, 2, rows, columns)
        so_far, smear = np.zeros(6), photos.smear(i, part)
        for _ in range(rounds):
            seen = p.seen_as(photos.w2c[i], k, smear)
            grey = seen[..., :3] @ GREY
            off = grey - im @ GREY
            gx, gy = cv2.Sobel(grey, cv2.CV_32F, 1, 0, scale=0.125), cv2.Sobel(grey, cv2.CV_32F, 0, 1, scale=0.125)
            trust = 1 / np.sqrt(off * off + 0.03 ** 2)
            xx, xy, yy, xo, yo = (per_tile(trust * v) for v in (gx * gx, gx * gy, gy * gy, gx * off, gy * off))
            u, v = one[:, 0], one[:, 1]
            left = np.tensordot(u * xx + v * xy, u, ((1, 2), (1, 2))) + np.tensordot(u * xy + v * yy, v, ((1, 2), (1, 2)))
            m = np.linalg.solve(left + hold, (u * xo + v * yo).sum((1, 2)) - hold @ so_far)
            so_far += m
            r, t = photos.w2c[i][:, :3], photos.w2c[i][:, 3]
            turn = Rotation.from_rotvec(-m[:3]).as_matrix()
            photos.w2c[i] = np.c_[turn @ r, turn @ (t - m[3:])]
        way.append(np.hypot(*(one[:, :, one.shape[2] // 2, one.shape[3] // 2].T @ so_far)) / part)
    return float(np.median(way)) if way else 0.0


def drop_ghosts(p: Painter, photos: Photos, depth: Callable[[int], Optional[np.ndarray]], use: Sequence[int], share: float = 0.2) -> int:
    """Removes splats where no surface can be, because the depth pictures look right past them. Walls stay."""
    got = [(i, depth(i)) for i in use[::-(-len(use) // 200) or 1]]
    got = [(i, d) for i, d in got if d is not None]
    got = [(i, d) for i, d in got if d.shape == got[0][1].shape]
    rows = np.nonzero(p.free > 0.5)[0]
    if len(got) < 12 or not len(rows):
        return 0
    k = np.array([photos.k[i] * (d.shape[1] / photos.k[i][4]) for i, d in got])
    past, there = paint.look_past(p.xyz[rows].astype(float), np.array([photos.w2c[i] for i, _ in got]), k, np.stack([d for _, d in got]).astype(np.float32))
    gone = np.zeros(len(p.xyz), bool)
    gone[rows] = past > share * (past + there)
    p.drop(gone)
    return int(gone.sum())


def cut(p: Painter, photos: Photos, use: Sequence[int], most: int, coarse: float = 0.9, plain: float = 0.4) -> int:
    """Splats that are coarser than a pixel of the best photo are cut in halves, those with the largest difference to the photos
    first, until there are most splats. Plain places are left alone."""
    n = len(p.xyz)
    wrong, pixel = np.zeros(n), np.full(n, np.inf)
    for i in use:
        good = photos.best[1.0][i]
        if not good.any():
            continue
        im, k = photos.at(i, 1.0)
        seen = p.seen_as(photos.w2c[i], k, photos.smear(i), good)
        off = np.abs(seen[..., :3] - im).mean(2) * (seen[..., 3] > 0.5)
        order, s = p.measure(np.dstack([off, off]), photos.w2c[i], k, good)
        wrong[order] += s[:, 0]
        shows = s[:, 2] > 0.3
        d = p.xyz[order[shows]] @ photos.w2c[i][2, :3] + photos.w2c[i][2, 3]
        pixel[order[shows]] = np.minimum(pixel[order[shows]], d / k[0])
    for _ in range(6):
        can = (np.exp(p.logs.max(1)) > coarse * pixel) & (p.busy >= plain) & (p.op > 0.2) & (p.free >= 0)
        m = min(most - len(p.xyz), int(can.sum()), n // 4)
        if m < 100:
            break
        rows = np.argpartition(np.where(can, -wrong, 1), m - 1)[:m]
        rest = np.ones(len(wrong), bool)
        rest[rows] = False
        p.halve(rows)
        wrong = np.concatenate([wrong[rest], np.tile(wrong[rows] / 2, 2)])
        pixel = np.concatenate([pixel[rest], np.tile(pixel[rows], 2)])
    return len(p.xyz) - n


def improve(p: Painter, photos: Photos, depth: Callable[[int], Optional[np.ndarray]] = lambda i: None, rounds: float = 6,
            seconds: float = 600, hold: Sequence[int] = (), log: Log = lambda text: None, seed: int = 0, most: int = 1_800_000) -> List[Group]:
    """The whole way: the room first, on photos of half size; then every place at full size from its best photos.
    rounds: how often to go through all photos. seconds: stop in time, whatever is reached. most: splats at the end."""
    rng, t0 = np.random.default_rng(seed), time.time()
    use = np.setdiff1d(np.arange(len(photos)), np.asarray(hold, int))
    bag: List[int] = []
    last: Dict[Tuple[float, int], np.ndarray] = {}

    def learn(steps: float, part: float, rate: Tuple[float, float], move: Tuple[float, float], until: float, wide: float = 1.0) -> int:
        """One photo after the other, only its screen tiles that are worth it: with chance wide all good ones, else only the best, and
        none that already fits. Step sizes fall from the first to the second value. until: share of the time after which this is over."""
        start = time.time() - t0
        for n in range(int(steps)):
            q = max(n / steps, (time.time() - t0 - start) / max(until * seconds - start, 1e-3))
            if q >= 1:
                return n
            if not bag:
                bag.extend(int(i) for i in rng.permutation(some))
            i = bag.pop()
            good = photos.good[part][i]
            active, before = good if rng.random() < wide else photos.best[part][i], last.get((part, i))
            if before is not None:
                active = active & (before > 0.0225)                    # 0.02 is no difference at all
            if not active.any():
                continue
            im, k = photos.at(i, part)
            loss = p.step(im, photos.w2c[i], k, rates(move[0] * (move[1] / move[0]) ** q, rate[0] * (rate[1] / rate[0]) ** q),
                          sharpness=part, name=(part, i), active=active, among=good, smear=photos.smear(i, part))
            last[part, i] = np.where(active, loss, 1 if before is None else before)
        return int(steps)

    n, some = len(use), use
    clock = lambda: f"{time.time() - t0:.0f} s"
    photos.choose(*MANY)
    pace = photos.pace(use)
    some = use[pace <= max(np.quantile(pace, 0.15), min(np.quantile(pace, 0.3), 3 / paint.EXPOSURE))]        # quiet moments
    done = learn(max(80, 0.1 * rounds * n), 0.5, (1.6, 1.3), (1.0, 0.8), 0.05)
    photos.exposure = exposed(p, photos, use, log)
    still = not photos.exposure                                        # nothing is smeared: many views of a place are worth more than the best few
    photos.choose(*((40, 40, 0.05) if still else MANY))
    some = use
    bag.clear()
    done += learn(0.3 * rounds * n, 0.5, (1.6, 1.2), (1.0, 0.7), 0.12)
    new = missing(p, photos, depth, use[::max(1, len(use) // 40)])
    moved = aim(p, photos, use)
    done += learn(0.6 * rounds * n, 0.5, (1.4, 0.7), (0.7, 0.3), 0.33, 0.6)
    p.drop((p.op < 0.05) & (p.free >= 0))
    gone = drop_ghosts(p, photos, depth, use)
    log(f"whole room: {done} steps, {new:,} splats added in holes, cameras put right by {moved:.1f} pixels, {clock()}")

    groups = find(p, photos, use[::max(1, len(use) // 45)])
    moved = aim(p, photos, use, 1)
    if not still:
        photos.choose(*FEW)
    done = learn(1.5 * rounds * n, 1.0, (1.0, 0.7), (0.3, 0.15), 0.6, 0.25)
    before = clock()
    finer = 0 if still else cut(p, photos, use[::2], most)             # sharp photos gain nothing from it, it only adds noise
    log(f"{done} steps at full size, cameras put right by {moved:.1f} pixels, {before}; {finer:,} splats more, {clock()}")
    done = learn(3.0 * rounds * n, 1.0, (1.0, 0.25), (0.25, 0.05), 0.95, 0.25)
    kinds = {k: sum(g.kind == k for g in groups) for k in KINDS}
    log(f"details: {len(groups)} groups (" + ", ".join(f"{v} {k}s" for k, v in kinds.items() if v) + f"), {done} steps, {clock()}")
    p.drop((p.op < 0.05) & (p.free >= 0))
    gone += drop_ghosts(p, photos, depth, use)
    log(f"{gone:,} splats that hung in the air removed")
    calm(p)
    return groups
