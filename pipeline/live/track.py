"""
Namma Space: where was the camera? Answered from the photos alone, for videos that know nothing about themselves.

The same details are found in many photos. Two photos that see them from different places start the map; photo after photo is
then placed by the details already on the map, new details are added, and everything is solved together again and again
(bundle adjustment, pipeline/live/align.py). The focal length and the bend of the lens are found on the way.
The result has no metres yet and may be tilted: pipeline/live/video.py takes both from the room.
Runs on the processor only; no COLMAP.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Sequence, Tuple

import cv2
import numpy as np
from scipy.sparse import csr_matrix

from pipeline.live.align import adjust, alike, all_details, compare_all, same_places
from pipeline.live.session import Frame, read_picture

Log = Callable[[str], None]
AFTER = (1, 2, 3, 5, 8, 12)               # photos that follow are compared at these distances
ALIKE = 7                                 # and with this many others that look alike
ENOUGH = 16                               # photos of one detail that are used when everything is solved together
SMALL = 60                                   # up to this many photos everything is solved again after every step
PIXELS = 2.5                              # a detail may be this far off (photo at 720 pixels)


class Track(NamedTuple):
    placed: np.ndarray                    # (n,) which photos have a position
    r: np.ndarray                         # (n, 3, 3) world to camera: x right, y down, z ahead
    c: np.ndarray                         # (n, 3) camera positions
    focal: float                          # in pixels of the photo as it is
    bend: float
    points: np.ndarray                    # (m, 3) details on the map
    error: float                          # median error left, in pixels of the photo as it is
    partners: Dict[int, List[int]]        # for every photo the others to compare it with


def match(photos: Sequence[Path], shape: Tuple[int, int], focal: float, log: Log) -> Tuple[np.ndarray, np.ndarray, np.ndarray, list]:
    """Details that several photos share: positions (from the middle of the photo, in pixels), photo numbers, starts, pairs."""
    h, w = shape
    n = len(photos)
    frames = [Frame(i, 0.0, 0, None, None, None, p, None) for i, p in enumerate(photos)]
    k = np.array([focal, focal, w / 2, h / 2, w, h])
    found = all_details(frames)
    look = alike(found)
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
    hits = compare_all(found, todo, [k] * n, 20)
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
        # in a slow film one detail shows in a hundred pictures: ENOUGH of them, evenly spread, say the same in a fraction of the time
        count = count[self.point[rows]]
        at = np.arange(len(rows)) - np.maximum.accumulate(np.where(np.r_[True, np.diff(self.point[rows]) != 0], np.arange(len(rows)), 0))
        rows = rows[(count <= ENOUGH) | (at * ENOUGH // count != (at - 1) * ENOUGH // count)]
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

    def partners(self, most: int = 12, least: int = 25) -> Dict[int, List[int]]:
        """For every photo the others to compare it with, the most useful first: together they should show every detail from two
        or three clearly different places."""
        rows = np.nonzero(self.placed[self.cam] & self.fine & self.on[self.point])[0]
        seen = csr_matrix((np.ones(len(rows), np.int32), (self.cam[rows], self.point[rows])), (len(self.placed), len(self.on)))
        shared = (seen @ seen.T).tolil()
        out: Dict[int, List[int]] = {}
        for i in np.nonzero(self.placed)[0]:
            p = seen.indices[seen.indptr[i]:seen.indptr[i + 1]]
            others = [j for j, n in zip(shared.rows[i], shared.data[i]) if n >= least and j != i]
            if not others or not len(p):
                continue
            d = self.x[p] - self.c[i]
            d /= np.linalg.norm(d, axis=1, keepdims=True)
            good = np.zeros((len(others), len(p)))
            for q, j in enumerate(others):
                has = np.isin(p, seen.indices[seen.indptr[j]:seen.indptr[j + 1]])
                e = self.x[p[has]] - self.c[j]
                angle = np.degrees(np.arccos(np.clip((d[has] * e).sum(1) / np.linalg.norm(e, axis=1), -1, 1)))
                good[q, has] = np.exp(-(np.log(np.maximum(angle, 0.1) / 9.0) / 0.7) ** 2 / 2)
            have, chosen = np.zeros(len(p)), []
            while len(chosen) < min(most, len(others)):
                gain = (np.minimum(have + good, 2.5) - np.minimum(have, 2.5)).sum(1) + 0.03 * good.sum(1)
                gain[chosen] = -1
                q = int(np.argmax(gain))
                if gain[q] < 1:
                    break
                chosen.append(q)
                have += good[q]
            out[int(i)] = [int(others[q]) for q in chosen]
        return out

    def place(self, i: int, least: int = 18, share: float = 0.3) -> bool:
        """Finds where photo i was taken from the details already on the map."""
        rows = np.nonzero((self.cam == i) & self.on[self.point])[0]
        if len(rows) < least:
            return False
        q = self.straight(rows)
        ok, turn, move, good = cv2.solvePnPRansac(self.x[self.point[rows]], q, np.eye(3), None, iterationsCount=400,
                                                  reprojectionError=2 * PIXELS * self.unit / self.focal, flags=cv2.SOLVEPNP_EPNP)
        if not ok or good is None or len(good) < max(least, share * len(rows)):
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
    error, tried, thin = m.solve((8, 8, 4, 4), (0.02, 0.005)), {}, set()
    solved = int(m.placed.sum())                                       # photos on the map when everything was last solved together
    while True:
        seen = np.bincount(m.cam[m.on[m.point]], minlength=len(m.placed)) * ~m.placed
        for i, at in tried.items():
            if seen[i] < 1.3 * at:
                seen[i] = 0                                            # did not work with about the same details
        best, n = seen.max(), int(m.placed.sum())
        if best < 20:                                                  # only thin links are left: one photo at a time, and strictly
            m.add_points(0.8)
            seen = np.bincount(m.cam[m.on[m.point]], minlength=len(m.placed)) * ~m.placed
            seen[list(thin)] = 0
            i = int(np.argmax(seen))
            if n < 12 or seen[i] < 12:
                return error if n == solved else m.solve((6, 6, 3, 3), (0.3, 0.06))
            thin.add(i)
            if m.place(i, 11, 0.6):
                m.add_points()
                if n < SMALL:
                    error, solved = m.solve((3, 3, 2, 2), (0.3, 0.06)), n + 1
                m.placed[i] = (m.on[m.point] & m.fine & (m.cam == i)).sum() >= 10
                tried.clear()
            continue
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
        if n < SMALL or n > 1.15 * solved:                             # a few photos more hardly change a big map
            error, solved = m.solve((6, 6, 3, 3), (0.02, 0.005) if n < 8 else (0.15, 0.03) if n < 20 else (0.3, 0.06)), n
            m.add_points()


def join(a: Map, b: Map) -> bool:
    """Takes the photos of map b over into map a, by the photos that both have placed."""
    both, new = np.nonzero(a.placed & b.placed)[0], b.placed & ~a.placed
    if len(both) < 3 or not new.any():
        return False
    turn = np.einsum("nji,njk->ik", a.r[both], b.r[both])              # b's world to a's world
    u, _, v = np.linalg.svd(turn)
    turn = u @ np.diag([1, 1, np.linalg.det(u @ v)]) @ v
    pa, pb = a.c[both], b.c[both] @ turn.T
    da, db = (np.linalg.norm(p[:, None] - p[None], axis=2)[np.triu_indices(len(p), 1)] for p in (pa, pb))
    far = db > 0.3 * db.max()
    size = float(np.median(da[far] / db[far]))
    move = np.median(pa - size * pb, axis=0)
    off = np.linalg.norm(size * pb + move - pa, axis=1)
    if np.median(off) > 0.15 * da.max() + 1e-9:
        return False
    a.r[new], a.c[new] = b.r[new] @ turn.T, size * b.c[new] @ turn.T + move
    a.placed |= new
    rows = np.nonzero(new[a.cam])[0]
    a.fine[rows] = True
    a.on[np.unique(a.point[rows])] = False                             # details are placed again with all photos
    a.add_points()
    a.solve((12, 8, 6, 4, 4), (0.05, 0.01))
    a.add_points()
    return True


def follow(photos: Sequence[Path], focal: float = 0.0, log: Log = lambda text: None) -> Track:
    """Positions of the camera for photos in the order they were taken, all of one size and one lens."""
    h, w = read_picture(photos[0], cv2.IMREAD_GRAYSCALE).shape
    unit = max(h, w) / 720                                             # errors are counted at this size
    guess = focal or 0.8 * max(h, w)
    n = len(photos)
    uv, cam, start, rows = match(photos, (h, w), guess, log)
    none = Track(np.zeros(n, bool), np.tile(np.eye(3), (n, 1, 1)), np.zeros((n, 3)), guess, 0.0, np.zeros((0, 3)), 1e6, {})
    if len(cam) < 200:
        return none
    pieces: List[Map] = []
    left = np.ones(n, bool)
    while left.sum() >= 8 and len(pieces) < 6:                         # weak links in the film give several pieces
        m = Map(uv, cam, start, n, pieces[0].focal if pieces else guess, unit)
        m.bend = pieces[0].bend if pieces else 0.0
        if not begin(m, rows, left):
            break
        grow(m, log)
        left &= ~m.placed
        pieces.append(m)
    if not pieces:
        return none
    pieces.sort(key=lambda q: -q.placed.sum())
    m, rest = pieces[0], pieces[1:]
    log("pieces of the film: " + ", ".join(str(int(q.placed.sum())) for q in pieces))
    while any(join(m, q) for q in rest):
        grow(m, log)
    for soft in ((6, 4, 4, 3, 3), (3, 2, 2, 2, 2), (2, 2, 2, 2)):
        error = m.solve(soft, (0.5, 0.1))
        m.add_points()
    best = Track(m.placed.copy(), m.r, m.c, m.focal, m.bend, m.x[m.on], error * unit, m.partners())
    log(f"{best.placed.sum()} of {n} photos placed with {len(best.points):,} details, {best.error:.1f} pixels left, "
        f"focal length {best.focal / max(h, w):.3f} of the long side, bend {best.bend:+.3f}")
    return best
