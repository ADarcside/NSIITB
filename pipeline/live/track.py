"""
Namma Space: where was the camera? Answered from the photos alone, for videos that know nothing about themselves.

The same details are found in many photos. Two photos that see them from different places start the map; photo after photo is
then placed by the details already on the map, new details are added, and everything is solved together again and again
(bundle adjustment, pipeline/live/align.py). The focal length and the bend of the lens are found on the way.
The result has no metres yet and may be tilted: pipeline/live/video.py takes both from the room.
Runs on the processor only; no COLMAP.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, List, NamedTuple, Sequence, Tuple

import cv2
import numpy as np

from pipeline.live.align import adjust, compare, find_details, same_places
from pipeline.live.session import Frame

Log = Callable[[str], None]
AFTER = (1, 2, 3, 5, 8, 12)               # photos that follow are compared at these distances
ALIKE = 7                                 # and with this many others that look alike
PIXELS = 2.5                              # a detail may be this far off (photo at 720 pixels)


class Track(NamedTuple):
    placed: np.ndarray                    # (n,) which photos have a position
    r: np.ndarray                         # (n, 3, 3) world to camera: x right, y down, z ahead
    c: np.ndarray                         # (n, 3) camera positions
    focal: float                          # in pixels of the photo as it is
    bend: float
    points: np.ndarray                    # (m, 3) details on the map
    error: float                          # median error left, in pixels of the photo as it is


def alike(found: Sequence[Tuple[np.ndarray, np.ndarray, float]], words: int = 64) -> np.ndarray:
    """How much every photo looks like every other one (each detail is compared with typical details, the rest is summed up)."""
    every = [d[1] for d in found]
    pool = np.concatenate([d[:: max(1, len(d) // 120)] for d in every if len(d)])
    cv2.setRNGSeed(1)
    _, _, centre = cv2.kmeans(pool[:20000], words, None, (cv2.TERM_CRITERIA_MAX_ITER, 12, 0), 1, cv2.KMEANS_PP_CENTERS)
    out = np.zeros((len(every), words * pool.shape[1]), np.float32)
    for i, d in enumerate(every):
        if len(d):
            near = (d @ centre.T - 0.5 * (centre ** 2).sum(1)).argmax(1)
            v = np.zeros((words, d.shape[1]), np.float32)
            np.add.at(v, near, d - centre[near])
            v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-6
            out[i] = (v / (np.linalg.norm(v) + 1e-6)).ravel()
    return out @ out.T


def match(photos: Sequence[Path], shape: Tuple[int, int], focal: float, log: Log) -> Tuple[np.ndarray, np.ndarray, np.ndarray, list]:
    """Details that several photos share: positions (from the middle of the photo, in pixels), photo numbers, starts, pairs."""
    h, w = shape
    n = len(photos)
    frames = [Frame(i, 0.0, 0, None, None, None, p, None) for i, p in enumerate(photos)]
    k = np.array([focal, focal, w / 2, h / 2, w, h])
    threads = cv2.getNumThreads()
    with ThreadPoolExecutor(max(1, min(8, os.cpu_count() or 1))) as pool:
        cv2.setNumThreads(1)
        found = list(pool.map(find_details, frames))
        cv2.setNumThreads(threads)
        look = alike(found)
        cv2.setNumThreads(1)
        pairs = {(i, i + d) for d in AFTER for i in range(n - d)}
        for i in range(n):
            taken: List[int] = []
            for j in np.argsort(-look[i]):
                if len(taken) >= ALIKE or look[i, j] < 0.02:
                    break
                if abs(j - i) > AFTER[-1] and all(abs(j - t) > 3 for t in taken):
                    taken.append(int(j))
                    pairs.add((min(i, int(j)), max(i, int(j))))
        todo = sorted(pairs)
        hits = list(pool.map(lambda p: compare(found[p[0]], found[p[1]], k, k, 20), todo))
        cv2.setNumThreads(threads)
    got = [(p, m) for p, m in zip(todo, hits) if m is not None]
    log(f"{len(got)} of {len(todo)} photo pairs match")
    if not got:
        return np.zeros((0, 2)), np.zeros(0, int), np.zeros(1, int), []
    where, cam, start = same_places(found, got)
    rows = [(i, j, found[i][0][m[:, 0]] - [w / 2, h / 2], found[j][0][m[:, 1]] - [w / 2, h / 2]) for (i, j), m in got]
    return where - [w / 2, h / 2], cam, start, rows


class Map:
    """Photos and details placed so far."""

    def __init__(self, uv: np.ndarray, cam: np.ndarray, start: np.ndarray, n: int, focal: float, unit: float) -> None:
        self.uv, self.cam, self.unit = uv, cam.astype(np.int64), unit
        self.point = np.repeat(np.arange(len(start) - 1), np.diff(start))
        self.r, self.c, self.placed = np.tile(np.eye(3), (n, 1, 1)), np.zeros((n, 3)), np.zeros(n, bool)
        self.x, self.on = np.zeros((len(start) - 1, 3)), np.zeros(len(start) - 1, bool)
        self.fine = np.ones(len(cam), bool)                            # observations that fit
        self.focal, self.first, self.bend = focal, focal, 0.0

    def straight(self, rows: np.ndarray) -> np.ndarray:
        """Directions in the camera, with the bend of the lens taken out."""
        q = self.uv[rows] / self.focal
        return q * (1 + self.bend * (q ** 2).sum(1))[:, None]

    def error(self, rows: np.ndarray) -> np.ndarray:
        i, p = self.cam[rows], self.point[rows]
        v = np.einsum("nij,nj->ni", self.r[i], self.x[p] - self.c[i])
        with np.errstate(divide="ignore", invalid="ignore"):
            e = np.linalg.norm(v[:, :2] / v[:, 2:] - self.straight(rows), axis=1) * self.focal / self.unit
        return np.where(v[:, 2] > 1e-3, e, 1e6)

    def add_points(self, least: float = 1.5) -> None:
        """Places details that at least two placed photos see from different directions."""
        for _ in range(2):
            rows = np.nonzero(self.placed[self.cam] & self.fine & ~self.on[self.point])[0]
            if not len(rows):
                return
            i, p = self.cam[rows], self.point[rows]
            d = np.concatenate([self.straight(rows), np.ones((len(rows), 1))], 1)
            d = np.einsum("nji,nj->ni", self.r[i], d)
            d /= np.linalg.norm(d, axis=1, keepdims=True)
            m = np.eye(3) - d[:, :, None] * d[:, None, :]
            b = np.einsum("nij,nj->ni", m, self.c[i])
            at = np.nonzero(np.r_[True, np.diff(p) != 0])[0]
            name, count = p[at], np.diff(np.r_[at, len(p)])
            a, b = np.add.reduceat(m, at), np.add.reduceat(b, at)
            open_ = np.linalg.eigvalsh(a)[:, 0] > (1 - np.cos(np.radians(least))) * count / 2
            ok = (count >= 2) & open_
            if not ok.any():
                return
            self.x[name[ok]] = np.linalg.solve(a[ok], b[ok][:, :, None])[:, :, 0]
            self.on[name[ok]] = True
            rows = rows[np.isin(p, name[ok])]
            wrong = self.error(rows) > 2 * PIXELS
            self.fine[rows[wrong]] = False
            left = np.bincount(self.point[rows[~wrong]], minlength=len(self.on))
            again = name[ok][(left[name[ok]] < count[ok]) | (left[name[ok]] < 2)]
            self.on[again] = False                                     # once more without the ones that do not fit

    def solve(self, rounds: Sequence[float], sure: Tuple[float, float], damp: float = 1e-4) -> float:
        """All photos and details together. Returns the median error in pixels."""
        rows = np.nonzero(self.placed[self.cam] & self.fine & self.on[self.point])[0]
        count = np.bincount(self.point[rows], minlength=len(self.on))
        self.on &= count >= 2
        rows = rows[self.on[self.point[rows]]]
        who, cam = np.unique(self.cam[rows], return_inverse=True)
        name, p = np.unique(self.point[rows], return_inverse=True)
        start = np.r_[np.nonzero(np.r_[True, np.diff(p) != 0])[0], len(p)]
        size = 2.5 / np.median(np.linalg.norm(self.x[self.point[rows]] - self.c[self.cam[rows]], axis=1))      # the solver thinks in metres
        f = np.full(len(who), self.first / self.unit)
        r, c, x, _, zoom, bend = adjust(self.r[who], self.c[who] * size, self.x[name] * size, start, cam.astype(np.int64),
                                        self.uv[rows] / self.unit, np.zeros(len(rows)), f, np.zeros((0, 2), int), None, rounds,
                                        zoom=self.focal / self.first, bend=self.bend, lens_sd=sure, damp=damp, anchor=False)
        self.r[who], self.c[who], self.x[name] = r, c / size, x / size
        self.focal, self.bend = self.first * zoom, bend
        seen = np.nonzero(self.placed[self.cam] & self.on[self.point])[0]
        e = self.error(seen)
        self.fine[seen] = e < 2 * PIXELS
        ok = np.bincount(self.point[seen[e < 2 * PIXELS]], minlength=len(self.on)) >= 2
        self.on &= ok
        return float(np.median(e[e < 2 * PIXELS])) if (e < 2 * PIXELS).any() else 1e6

    def place(self, i: int) -> bool:
        """Finds where photo i was taken from the details already on the map."""
        rows = np.nonzero((self.cam == i) & self.on[self.point])[0]
        if len(rows) < 20:
            return False
        q = self.straight(rows)
        ok, turn, move, good = cv2.solvePnPRansac(self.x[self.point[rows]], q, np.eye(3), None, iterationsCount=400,
                                                  reprojectionError=2 * PIXELS * self.unit / self.focal, flags=cv2.SOLVEPNP_EPNP)
        if not ok or good is None or len(good) < max(18, 0.3 * len(rows)):
            return False
        good = good.ravel()
        turn, move = cv2.solvePnPRefineLM(self.x[self.point[rows[good]]], q[good], np.eye(3), None, turn, move)
        self.r[i] = cv2.Rodrigues(turn)[0]
        self.c[i] = -self.r[i].T @ move.ravel()
        self.placed[i] = True
        self.fine[rows] = self.error(rows) < 2 * PIXELS
        return True


def begin(m: Map, rows: list, free: np.ndarray, tries: int = 60) -> bool:
    """Two photos that share many details and were taken from clearly different places."""
    rows = [q for q in rows if free[q[0]] and free[q[1]] and abs(q[1] - q[0]) >= 2]
    rows = sorted(rows, key=lambda q: -len(q[2]) * min(1.0, abs(q[1] - q[0]) / 8))[:tries]
    best: Tuple[float, int, int, np.ndarray, np.ndarray] = (0.0, 0, 0, np.eye(3), np.zeros(3))
    for i, j, a, b in rows:
        if len(a) < 40:
            continue
        a, b = (v / m.focal * (1 + m.bend * ((v / m.focal) ** 2).sum(1))[:, None] for v in (a, b))
        e, ok = cv2.findEssentialMat(a, b, np.eye(3), cv2.RANSAC, 0.999, 1.2 * m.unit / m.focal, maxIters=600)
        if e is None or e.shape != (3, 3):
            continue
        count, r, t, ok, x = cv2.recoverPose(e, a, b, np.eye(3), distanceThresh=60, mask=ok)
        ok = ok.ravel() > 0
        if ok.sum() < 30:
            continue
        x = (x[:3] / x[3]).T[ok]
        c = -r.T @ t.ravel()
        u, v = x / np.linalg.norm(x, axis=1, keepdims=True), (x - c) / np.linalg.norm(x - c, axis=1, keepdims=True)
        angle = np.degrees(np.median(np.arccos(np.clip((u * v).sum(1), -1, 1))))
        score = ok.sum() * min(angle, 12.0) if angle > 2 else 0.0
        if score > best[0]:
            best = (score, i, j, r, c)
    if best[0] == 0:
        return False
    _, i, j, r, c = best
    m.r[i], m.c[i], m.r[j], m.c[j] = np.eye(3), np.zeros(3), r, c
    m.placed[[i, j]] = True
    m.add_points()
    return bool(m.on.sum() >= 25)


def grow(m: Map, log: Log) -> float:
    """Places all photos that can be placed. Returns the error left."""
    error, tried = m.solve((8, 8, 4, 4), (0.02, 0.005)), {}
    while True:
        seen = np.bincount(m.cam[m.on[m.point]], minlength=len(m.placed)) * ~m.placed
        for i, at in tried.items():
            if seen[i] < 1.3 * at:
                seen[i] = 0                                            # did not work with about the same details
        best = seen.max()
        if best < 20:
            return error
        n = int(m.placed.sum())
        turn = [int(i) for i in np.argsort(-seen)[: max(1, n // 4)] if seen[i] >= max(20, 0.6 * best)]
        new = 0
        for i in turn:
            if m.place(i):
                new += 1
            else:
                tried[i] = int(seen[i])
        if not new:
            continue
        m.add_points()
        n += new
        error = m.solve((6, 6, 3, 3), (0.02, 0.005) if n < 8 else (0.15, 0.03) if n < 20 else (0.3, 0.06))
        m.add_points()


def follow(photos: Sequence[Path], focal: float = 0.0, log: Log = lambda text: None) -> Track:
    """Positions of the camera for photos in the order they were taken, all of one size and one lens."""
    first = cv2.imread(str(photos[0]), cv2.IMREAD_GRAYSCALE)
    h, w = first.shape
    unit = max(h, w) / 720                                             # errors are counted at this size
    guess = focal or 0.8 * max(h, w)
    n = len(photos)
    uv, cam, start, rows = match(photos, (h, w), guess, log)
    none = Track(np.zeros(n, bool), np.tile(np.eye(3), (n, 1, 1)), np.zeros((n, 3)), guess, 0.0, np.zeros((0, 3)), 1e6)
    if len(cam) < 200:
        return none
    best, left = none, np.ones(n, bool)
    for _ in range(4):                                                 # a break in the film: the longest piece counts
        m = Map(uv, cam, start, n, best.focal, unit)
        m.bend = best.bend
        if not begin(m, rows, left):
            break
        grow(m, log)
        for soft in ((6, 4, 4, 3, 3), (3, 2, 2, 2, 2), (2, 2, 2, 2)):
            error = m.solve(soft, (0.5, 0.1))
            m.add_points()
        if m.placed.sum() > best.placed.sum():
            best = Track(m.placed.copy(), m.r, m.c, m.focal, m.bend, m.x[m.on], error * unit)
        left &= ~m.placed
        if left.sum() <= max(best.placed.sum(), 12):
            break
    log(f"{best.placed.sum()} of {n} photos placed with {len(best.points):,} details, {best.error:.1f} pixels left, "
        f"focal length {best.focal / max(h, w):.3f} of the long side, bend {best.bend:+.3f}")
    return best
