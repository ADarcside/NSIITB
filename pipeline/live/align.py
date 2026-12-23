"""
Namma Space: puts the pictures of a recording exactly in place.

A phone drifts by centimetres while you walk, and its depth is a few percent off. Both show as double edges. Here the photos
correct that: the same details are found in many photos, and all camera positions and detail positions are solved together
(bundle adjustment), held by what the phone does well: its steps from one photo to the next, and which way is down.
The detail positions then correct the depth pictures. Runs on the processor only; no COLMAP.
Also joins the parts of a recording that was interrupted (each part starts from its own origin).
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np
from scipy.linalg import cho_factor, cho_solve

from pipeline.live.livemap import LiveMap, _at, _slope
from pipeline.live.session import Frame, read_picture

LONG = 720                                # photos are searched at this size (long side)
PER_PHOTO = 1100                          # details kept per photo
Log = Callable[[str], None]


class Aligned(NamedTuple):
    poses: np.ndarray                     # (n, 4, 4) camera to world for all frames given
    stretch: np.ndarray                   # (n, 6) depth correction of each frame: factor = c0 + c1 x + c2 y + c3 xx + c4 xy + c5 yy
    moved: float                          # median correction of the positions (m)
    error_px: float                       # median error left in the photos
    details: int                          # details used
    ok: bool
    zoom: float = 1.0                     # factor for the focal length of the photos
    bend: float = 0.0                     # how much the lens bends straight lines (see session.unbend)


# ---------- finding the same details ----------

def find_details(frame: Frame) -> Tuple[np.ndarray, np.ndarray, float]:
    """Positions (full-size pixels), descriptors, and the scale the photo was searched at."""
    grey = read_picture(frame.image, cv2.IMREAD_GRAYSCALE)
    if grey is None:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), 1.0
    s = min(1.0, LONG / max(grey.shape))
    if grey.mean() < 80:                                               # dark: use the whole range
        grey = cv2.normalize(grey, None, 0, 255, cv2.NORM_MINMAX)
    if s < 1:
        grey = cv2.resize(grey, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    sift = cv2.SIFT_create(4 * PER_PHOTO, 3, 0.012, 12)
    points = sift.detect(grey, None)
    if not points:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), s
    # spread them over the photo: the strongest ones of each field
    xy, power = np.array([p.pt for p in points]), np.array([p.response for p in points])
    cell = (xy / np.array(grey.shape[::-1]) * [6, 8]).astype(int).clip(0, [5, 7]) @ [1, 6]
    order = np.lexsort((-power, cell))
    first = np.r_[0, np.nonzero(np.diff(cell[order]))[0] + 1]
    rank = np.arange(len(order)) - np.repeat(first, np.diff(np.r_[first, len(order)]))
    keep = order[np.argsort(rank, kind="stable")][:PER_PHOTO]
    points, d = sift.compute(grey, [points[i] for i in keep])
    d = np.sqrt(d / np.maximum(d.sum(1, keepdims=True), 1e-9)).astype(np.float32)                        # RootSIFT
    return ((np.array([p.pt for p in points], np.float32) + 0.5) / s).reshape(-1, 2), d, s


Found = Tuple[np.ndarray, np.ndarray, float]


def in_parallel(what: Callable, items: Sequence) -> list:
    threads = cv2.getNumThreads()
    cv2.setNumThreads(1)
    try:
        with ThreadPoolExecutor(max(1, min(8, os.cpu_count() or 1))) as pool:
            return list(pool.map(what, items))
    finally:
        cv2.setNumThreads(threads)


def all_details(frames: Sequence[Frame]) -> List[Found]:
    return in_parallel(find_details, frames)


def compare_all(found: Sequence[Found], pairs: Sequence[Tuple[int, int]], k: Sequence[np.ndarray], least: int = 15) -> list:
    return in_parallel(lambda p: compare(found[p[0]], found[p[1]], k[p[0]], k[p[1]], least), pairs)


def alike(found: Sequence[Tuple[np.ndarray, np.ndarray, float]], words: int = 64) -> np.ndarray:
    """How much every photo looks like every other one (each detail is compared with typical details, the rest is summed up)."""
    every = [d[1] for d in found]
    pool = [d[:: max(1, len(d) // 120)] for d in every if len(d)]
    if sum(map(len, pool)) < 2 * words:                                # black pictures
        return np.zeros((len(every), len(every)), np.float32)
    pool = np.concatenate(pool)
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


def spots(frames: Sequence[Frame], poses: np.ndarray) -> np.ndarray:
    """A few points in the room that each photo sees, from its depth: (n, 48, 3), nan if unknown."""
    out = np.full((len(frames), 48, 3), np.nan)
    for i, f in enumerate(frames):
        d = f.read_depth()
        if d is None:
            continue
        h, w = d.shape
        r, c = (v.ravel() for v in np.meshgrid(((np.arange(8) + 0.5) / 8 * h).astype(int), ((np.arange(6) + 0.5) / 6 * w).astype(int), indexing="ij"))
        z = d[r, c]
        p = np.stack([(c + 0.5 - f.kd[2]) / f.kd[0] * z, -(r + 0.5 - f.kd[3]) / f.kd[1] * z, -z], 1)
        p[z <= 0] = np.nan
        out[i] = p @ poses[i, :3, :3].T + poses[i, :3, 3]
    return out


def pairs_to_compare(frames: Sequence[Frame], poses: np.ndarray, others: int = 9) -> List[Tuple[int, int]]:
    """Photos that should show the same place: neighbours in time, and later returns to the same place."""
    n, p, out = len(frames), spots(frames, poses), set()
    k = np.array([f.k for f in frames])
    look = -poses[:, :3, 2]
    part = np.array([f.part for f in frames])
    for i in range(n):
        q = p[i][np.isfinite(p[i, :, 0])]
        if len(q) >= 8:
            v = np.einsum("nji,nmj->nmi", poses[:, :3, :3], q[None] - poses[:, None, :3, 3])
            z = -v[..., 2]
            with np.errstate(divide="ignore", invalid="ignore"):
                a, b = v[..., 0] / z * k[:, None, 0] / k[:, None, 4], v[..., 1] / z * k[:, None, 1] / k[:, None, 5]
            share = ((z > 0.2) & (np.abs(a) < 0.55) & (np.abs(b) < 0.55)).mean(1)
            share = np.where(look @ look[i] > 0.6, share, 0)
        else:
            share = np.zeros(n)
        for j in (i + 1, i + 2, i + 4):
            if j < n and part[j] == part[i] and (share[j] > 0.15 or j == i + 1):
                out.add((i, j))
        taken: List[int] = []
        for j in np.argsort(-share):
            if share[j] < 0.4 or len(taken) >= others:
                break
            if abs(j - i) > 6 and all(abs(j - t) > 5 for t in taken):
                taken.append(int(j))
                out.add((min(i, int(j)), max(i, int(j))))
    return sorted(out)


def compare(a: Tuple[np.ndarray, np.ndarray, float], b: Tuple[np.ndarray, np.ndarray, float], ka: np.ndarray, kb: np.ndarray,
            least: int = 15) -> Optional[np.ndarray]:
    """Details that are the same in both photos, checked against the geometry of two views: rows of (index a, index b)."""
    if len(a[0]) < least or len(b[0]) < least:
        return None
    s = a[1] @ b[1].T
    j = s.argmax(1)
    rows = np.arange(len(j))
    best = s[rows, j].copy()
    s[rows, j] = -1
    second = s.max(1)
    s[rows, j] = best
    good = (2 - 2 * best < 0.64 * (2 - 2 * second)) & (s.argmax(0)[j] == rows)
    i, j = rows[good], j[good]
    if len(i) < least:
        return None
    pa, pb = (a[0][i] - ka[2:4]) / ka[:2], (b[0][j] - kb[2:4]) / kb[:2]
    try:
        e, ok = cv2.findEssentialMat(pa.astype(np.float64), pb.astype(np.float64), np.eye(3), cv2.USAC_FAST, 0.999,
                                     1.6 / (0.5 * (ka[0] + kb[0])), maxIters=1000)
    except cv2.error:
        return None
    if e is None or ok is None or int(ok.sum()) < max(least, 0.35 * len(i)):
        return None
    ok = ok.ravel() > 0
    return np.stack([i[ok], j[ok]], 1)


def same_places(found: Sequence[Tuple[np.ndarray, np.ndarray, float]], got: Sequence[Tuple[Tuple[int, int], np.ndarray]]
                ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Joins the matches of all pairs: positions in the photos, their photo numbers, and where each place starts in those lists."""
    first = np.r_[0, np.cumsum([len(d[0]) for d in found])]
    a = np.concatenate([first[p[0]] + h[:, 0] for p, h in got])
    b = np.concatenate([first[p[1]] + h[:, 1] for p, h in got])
    group = _groups(a.astype(np.int64), b.astype(np.int64), int(first[-1]))
    used = np.unique(np.r_[a, b])
    cam = np.searchsorted(first, used, "right") - 1
    order = np.lexsort((cam, group[used]))
    used, cam, g = used[order], cam[order], group[used][order]
    twice = np.zeros(len(g), bool)                                     # two details of one photo in one group: a mix-up
    twice[1:] = (g[1:] == g[:-1]) & (cam[1:] == cam[:-1])
    _, name, count = np.unique(g, return_inverse=True, return_counts=True)
    keep = (np.bincount(name, twice) == 0)[name] & (count[name] >= 2)
    used, cam, g = used[keep], cam[keep], g[keep]
    return np.concatenate([d[0] for d in found])[used], cam, np.r_[np.nonzero(np.r_[True, np.diff(g) != 0])[0], len(g)]


@nb.njit(cache=True)
def _groups(a, b, n):
    """Union of all matches: a group number for every detail."""
    up = np.arange(n)
    for q in range(len(a)):
        x, y = a[q], b[q]
        while up[x] != x:
            up[x] = up[up[x]]
            x = up[x]
        while up[y] != y:
            up[y] = up[up[y]]
            y = up[y]
        if x != y:
            up[max(x, y)] = min(x, y)
    for x in range(n):
        while up[x] != up[up[x]]:
            up[x] = up[up[x]]
    return up


# ---------- solving for all positions together ----------

@nb.njit(cache=True, fastmath=True)
def _turn(w):
    """Small rotation vector to matrix."""
    t = np.sqrt((w * w).sum())
    k = np.array([[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]])
    if t < 1e-9:
        return np.eye(3) + k
    return np.eye(3) + np.sin(t) / t * k + (1 - np.cos(t)) / (t * t) * (k @ k)


@nb.njit(cache=True, fastmath=True)
def _build(r, c, x, start, cam, uv, z, f, bend, soft, depth_sd, s, g, hinv, bp, w_all):
    """Normal equations with the points taken out (Schur complement). Camera frame: x right, y down, z forward.
    r (n,3,3) world to camera, c (n,3) camera centres, x (m,3) points. The last two unknowns belong to the lens and are shared by
    all photos: the logarithm of a factor on the focal lengths, and the bend (see unbend). Returns the robust cost."""
    cost, jc, jp, e = 0.0, np.zeros((3, 6)), np.zeros((3, 3)), np.zeros(3)
    lens, jf = len(s) - 2, np.zeros((2, 2))
    for p in range(len(x)):
        h, b, hf = np.zeros((3, 3)), np.zeros(3), np.zeros((3, 2))
        a0, a1 = start[p], start[p + 1]
        for o in range(a0, a1):
            i = cam[o]
            dx, dy, dz = x[p, 0] - c[i, 0], x[p, 1] - c[i, 1], x[p, 2] - c[i, 2]
            q0 = r[i, 0, 0] * dx + r[i, 0, 1] * dy + r[i, 0, 2] * dz
            q1 = r[i, 1, 0] * dx + r[i, 1, 1] * dy + r[i, 1, 2] * dz
            q2 = r[i, 2, 0] * dx + r[i, 2, 1] * dy + r[i, 2, 2] * dz
            w_all[o] = 0
            if q2 < 0.1:
                continue
            fz = f[i] / q2
            out2 = (uv[o, 0] ** 2 + uv[o, 1] ** 2) / (f[i] * f[i])
            e[0], e[1] = q0 * fz - uv[o, 0] * (1 + bend * out2), q1 * fz - uv[o, 1] * (1 + bend * out2)
            far2 = (e[0] ** 2 + e[1] ** 2) / (soft * soft)
            wt = 1.0 / (1.0 + far2)                                    # Cauchy: wrong matches lose their say
            cost += soft * soft * np.log(1 + far2)
            # d(pixel)/d(point in camera)
            j00, j02, j11, j12 = fz, -q0 * fz / q2, fz, -q1 * fz / q2
            for k in range(3):
                jp[0, k] = j00 * r[i, 0, k] + j02 * r[i, 2, k]
                jp[1, k] = j11 * r[i, 1, k] + j12 * r[i, 2, k]
                jp[2, k] = 0.0
            # turning the camera by a small w (R becomes exp(w) R) moves the point q by w x q; moving it by t moves it by -R t
            jc[0, 0], jc[0, 1], jc[0, 2] = j02 * q1, j00 * q2 - j02 * q0, -j00 * q1
            jc[1, 0], jc[1, 1], jc[1, 2] = -j11 * q2 + j12 * q1, -j12 * q0, j11 * q0
            for k in range(3):
                jc[0, 3 + k], jc[1, 3 + k] = -jp[0, k], -jp[1, k]
            m = 2
            if z[o] > 0:                                               # the phone's own depth, trusted a little
                sd = depth_sd * z[o]
                e2 = (q2 - z[o]) / sd
                wd = 1.0 / (1.0 + e2 * e2 / 4)
                cost += 4 * np.log(1 + e2 * e2 / 4)
                k2 = np.sqrt(wd / wt) / sd
                e[2] = e2 * np.sqrt(wd / wt)
                for k in range(3):
                    jp[2, k] = r[i, 2, k] * k2
                jc[2, 0], jc[2, 1], jc[2, 2] = q1 * k2, -q0 * k2, 0.0
                for k in range(3):
                    jc[2, 3 + k] = -jp[2, k]
                m = 3
            w_all[o] = wt
            jf[0, 0], jf[1, 0] = q0 * fz, q1 * fz
            jf[0, 1], jf[1, 1] = -uv[o, 0] * out2, -uv[o, 1] * out2
            for a in range(2):
                g[lens + a] += wt * (jf[0, a] * e[0] + jf[1, a] * e[1])
                for v in range(2):
                    s[lens + a, lens + v] += wt * (jf[0, a] * jf[0, v] + jf[1, a] * jf[1, v])
                for u in range(3):
                    hf[u, a] += wt * (jf[0, a] * jp[0, u] + jf[1, a] * jp[1, u])
                for u in range(6):
                    t = wt * (jf[0, a] * jc[0, u] + jf[1, a] * jc[1, u])
                    s[6 * i + u, lens + a] += t
                    s[lens + a, 6 * i + u] += t
            for u in range(3):
                for v in range(3):
                    t = 0.0
                    for k in range(m):
                        t += jp[k, u] * jp[k, v]
                    h[u, v] += wt * t
                t = 0.0
                for k in range(m):
                    t += jp[k, u] * e[k]
                b[u] += wt * t
            for u in range(6):
                t = 0.0
                for k in range(m):
                    t += jc[k, u] * e[k]
                g[6 * i + u] += wt * t
                for v in range(6):
                    t = 0.0
                    for k in range(m):
                        t += jc[k, u] * jc[k, v]
                    s[6 * i + u, 6 * i + v] += wt * t
                for v in range(3):
                    t = 0.0
                    for k in range(m):
                        t += jc[k, u] * jp[k, v]
                    hinv[o, u, v] = wt * t                             # camera-point block, one per observation
        for k in range(3):
            h[k, k] += 0.01                                            # any more would hold the scale of the whole room back
        hi = np.linalg.inv(h)
        bp[p, :3] = hi @ b
        hfi = hi @ hf
        for a in range(2):
            for k in range(3):
                g[lens + a] -= hfi[k, a] * b[k]
                for v in range(2):
                    s[lens + a, lens + v] -= hf[k, a] * hfi[k, v]
        for o in range(a0, a1):
            if w_all[o] == 0:
                continue
            i = cam[o]
            wh = hinv[o] @ hi
            for u in range(6):
                t = 0.0
                for k in range(3):
                    t += wh[u, k] * b[k]
                g[6 * i + u] -= t
            for a in range(2):
                for u in range(6):
                    t = 0.0
                    for k in range(3):
                        t += hinv[o, u, k] * hfi[k, a]
                    s[6 * i + u, lens + a] -= t
                    s[lens + a, 6 * i + u] -= t
            for q in range(a0, a1):
                if w_all[q] == 0:
                    continue
                j = cam[q]
                for u in range(6):
                    for v in range(6):
                        s[6 * i + u, 6 * j + v] -= wh[u, 0] * hinv[q, v, 0] + wh[u, 1] * hinv[q, v, 1] + wh[u, 2] * hinv[q, v, 2]
        # kept for the points: hi and h_cp are combined after the cameras are solved
        for u in range(3):
            for v in range(3):
                bp[p, 3 + 3 * u + v] = hi[u, v]
            for a in range(2):
                bp[p, 12 + 2 * u + a] = hfi[u, a]
    return cost


@nb.njit(cache=True, fastmath=True)
def _points(start, cam, hcp, bp, w_all, step, x):
    """Moves the points after the cameras have moved."""
    for p in range(len(x)):
        t = np.zeros(3)
        for o in range(start[p], start[p + 1]):
            if w_all[o] > 0:
                for v in range(3):
                    for u in range(6):
                        t[v] += hcp[o, u, v] * step[6 * cam[o] + u]
        for u in range(3):
            d = -bp[p, u] - bp[p, 12 + 2 * u] * step[len(step) - 2] - bp[p, 13 + 2 * u] * step[len(step) - 1]
            for v in range(3):
                d -= bp[p, 3 + 3 * u + v] * t[v]
            x[p, u] += min(0.5, max(-0.5, d))


def _log(r: np.ndarray) -> np.ndarray:
    """Rotation matrices (n, 3, 3) to vectors."""
    from scipy.spatial.transform import Rotation
    return Rotation.from_matrix(r).as_rotvec()


def adjust(r: np.ndarray, c: np.ndarray, x: np.ndarray, start: np.ndarray, cam: np.ndarray, uv: np.ndarray, z: np.ndarray,
           f: np.ndarray, steps: np.ndarray, down: Optional[np.ndarray], rounds: Sequence[float] = (24, 24, 12, 12, 6, 6, 3, 3, 2, 2, 2, 2), loose: float = 4.0,
           zoom: float = 1.0, bend: float = 0.0, lens_sd: Tuple[float, float] = (0.004, 0.01), damp: float = 1e-6,
           anchor: bool = True) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Bundle adjustment. steps: rows (i, j) of photos that follow each other in the same part; down (n, 3): gravity as each
    camera measured it, or None; zoom, bend: first guess for the lens, lens_sd: how sure the lens is known (focal length, bend).
    Returns turns, centres, points, the weight that every observation kept, the factor on all focal lengths, and the bend.
    anchor: keep the first photo where it is; without it only damp holds the whole."""
    n = len(r)
    r, c, x = r.copy(), c.copy(), x.copy()
    i, j = steps[:, 0], steps[:, 1]
    rel_r = np.einsum("nij,nkj->nik", r[j], r[i])                      # measured: camera i to camera j
    rel_t = np.einsum("nij,nj->ni", r[i], c[j] - c[i])
    dist = np.linalg.norm(rel_t, axis=1)
    wt_t, wt_r = 1 / (0.006 + 0.012 * dist) ** 2, 1 / np.radians(0.25) ** 2
    hcp, bp, w_all = np.zeros((len(cam), 6, 3)), np.zeros((len(x), 18)), np.zeros(len(cam))
    eye, lens = np.eye(3), np.array([np.log(zoom), bend])
    sure = 1 / np.array(lens_sd) ** 2
    for soft in rounds:
        s, g = np.zeros((6 * n + 2, 6 * n + 2)), np.zeros(6 * n + 2)
        # the phone's depth helps to begin with, but at edges it is too short: the steps between photos set the scale in the end
        _build(r, c, x, start, cam, uv, z, f * np.exp(lens[0]), float(lens[1]), float(soft), 0.06 if soft > 6 else loose, s, g, hcp, bp, w_all)
        # steps between photos: turn error seen from camera j, move error seen from camera i
        now_r = np.einsum("nij,nkj->nik", r[j], r[i])
        er = _log(np.einsum("nij,nkj->nik", now_r, rel_r))
        et = np.einsum("nij,nj->ni", r[i], c[j] - c[i]) - rel_t
        for q in range(len(i)):
            a, b = 6 * i[q], 6 * j[q]
            # turning camera by w: R -> exp(w) R
            ja, jb = -now_r[q], eye
            for (u, ju), (v, jv) in (((a, ja), (a, ja)), ((a, ja), (b, jb)), ((b, jb), (a, ja)), ((b, jb), (b, jb))):
                s[u:u + 3, v:v + 3] += wt_r * ju.T @ jv
            g[a:a + 3] += wt_r * ja.T @ er[q]
            g[b:b + 3] += wt_r * er[q]
            v_ = et[q] + rel_t[q]
            skew = np.array([[0, -v_[2], v_[1]], [v_[2], 0, -v_[0]], [-v_[1], v_[0], 0]])
            jt = np.zeros((3, 12))
            jt[:, 0:3], jt[:, 3:6], jt[:, 9:12] = -skew, -r[i[q]], r[i[q]]
            at = np.r_[a:a + 6, b:b + 6]
            s[np.ix_(at, at)] += wt_t[q] * jt.T @ jt
            g[at] += wt_t[q] * jt.T @ et[q]
        # gravity: the phone knows which way is down to half a degree
        d = np.einsum("nij,j->ni", r, np.array([0.0, -1, 0]))
        wg = 1 / np.radians(0.5) ** 2
        for q in range(n if down is not None else 0):
            k = np.array([[0, -d[q, 2], d[q, 1]], [d[q, 2], 0, -d[q, 0]], [-d[q, 1], d[q, 0], 0]])
            s[6 * q:6 * q + 3, 6 * q:6 * q + 3] += wg * k.T @ k
            g[6 * q:6 * q + 3] += wg * -k.T @ (d[q] - down[q])
        if anchor:
            s[:6, :6] += np.eye(6) * 1e8
        s[[-2, -1], [-2, -1]] += sure
        g[-2:] += lens * sure
        s[np.arange(6 * n), np.arange(6 * n)] *= 1 + damp
        try:
            step = -cho_solve(cho_factor(s, overwrite_a=True, check_finite=False), g, check_finite=False)
        except np.linalg.LinAlgError:                                  # too few details to hold a photo
            break
        step = np.clip(step, -0.35, 0.35)
        _points(start, cam, hcp, bp, w_all, step, x)
        for q in range(n):
            r[q] = _turn(step[6 * q:6 * q + 3]) @ r[q]
        c += step[:-2].reshape(n, 6)[:, 3:]
        lens += step[-2:]
    return r, c, x, w_all, float(np.exp(lens[0])), float(lens[1])


# ---------- correcting depth ----------

def fit_stretch(ratio: np.ndarray, x: np.ndarray, y: np.ndarray, base: float) -> np.ndarray:
    """Smooth factor over the picture from the details in it; stays near base where there are none."""
    out = np.array([base, 0, 0, 0, 0, 0])
    if len(ratio) < 12:
        return out
    a = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], 1)
    w = np.ones(len(ratio))
    prior = np.diag([6.0, 25, 25, 60, 60, 60])
    for _ in range(6):
        out = np.linalg.solve(a.T @ (a * w[:, None]) + prior, a.T @ (w * ratio) + prior @ [base, 0, 0, 0, 0, 0])
        e = ratio - a @ out
        w = 1 / (1 + (e / 0.03) ** 2)
    return out


# ---------- the whole step ----------

def join_parts(frames: Sequence[Frame], known: Optional[Dict[str, Sequence[float]]] = None, log: Log = lambda text: None
               ) -> Tuple[List[Frame], Dict[int, Found], float]:
    """An interrupted recording has parts, each with its own origin. They are put together by photos that show the same things
    (their depth gives the distance), or else where the phone thought it was (known: part to 16 numbers, column by column).
    Returns the frames in one world, the details found on the way, and the seconds that could not be placed."""
    parts = {p: [i for i, f in enumerate(frames) if f.part == p] for p in sorted({f.part for f in frames})}
    if len(parts) < 2:
        return list(frames), {}, 0.0
    fs = [f for f in frames if f.image]
    found = all_details(fs) if len(fs) > 1 else []
    links: Dict[Tuple[int, int], List[Tuple[float, np.ndarray, np.ndarray, int]]] = {}
    if sum(len(d[0]) for d in found) > 500:
        look, part = alike(found), np.array([f.part for f in fs])
        pairs = set()
        for i in range(len(fs)):
            for p in parts:
                if p != fs[i].part:
                    j = np.nonzero(part == p)[0]
                    pairs |= {(min(i, int(q)), max(i, int(q))) for q in j[np.argsort(-look[i, j])[:3]] if look[i, q] > 0.02}
        todo = sorted(pairs, key=lambda q: -look[q])[:80 * len(parts)]
        for (i, j), m in zip(todo, compare_all(found, todo, [f.k for f in fs])):
            for a, b, rows in ((i, j, m), (j, i, None if m is None else m[:, ::-1])):
                got = None if rows is None else _seen_from(fs[a], fs[b], found[a][0][rows[:, 0]], found[b][0][rows[:, 1]])
                if got:
                    links.setdefault((fs[a].part, fs[b].part), []).append(got)
    # the biggest part first, then always the part with the surest link to what is there
    world: Dict[int, np.ndarray] = {max(parts, key=lambda p: len(parts[p])): np.eye(4)}
    while len(world) < len(parts):
        best = max(((*_agree(rows), a, b) for (a, b), rows in links.items() if a in world and b not in world),
                   key=lambda t: t[0], default=(0, None, 0, 0))
        if best[0] < 25:
            break
        world[best[3]] = world[best[2]] @ best[1]
    base = np.eye(4)
    given = {0: np.eye(4), **{int(p): np.array(m, float).reshape(4, 4).T for p, m in (known or {}).items()}}
    sure = next((p for p in world if p in given), None)
    if sure is not None:
        base = world[sure] @ np.linalg.inv(given[sure])
    guessed = [p for p in parts if p not in world and p in given and sure is not None]
    world.update({p: base @ given[p] for p in guessed})
    lost = [p for p in parts if p not in world]
    seconds = sum(frames[parts[p][-1]].t - frames[parts[p][0]].t for p in lost)
    log(f"{len(parts)} parts: {len(world) - len(guessed)} put together by their photos, {len(guessed)} by the phone, "
        f"{len(lost)} left out ({seconds:.0f} s)")
    return ([f._replace(pose=world[f.part] @ f.pose) for f in frames if f.part in world], {f.i: d for f, d in zip(fs, found)}, seconds)


def _seen_from(a: Frame, b: Frame, pa: np.ndarray, pb: np.ndarray) -> Optional[Tuple[float, np.ndarray, np.ndarray, int]]:
    """Where photo b was taken in the world of photo a, from details with a depth in photo a: heading of world b in world a, the
    camera position in both worlds, and the number of details that agree."""
    d = a.read_depth()
    if d is None:
        return None
    q = (pa - a.k[2:4]) / a.k[:2]
    c, r = (np.floor(q[:, i] * a.kd[i] + a.kd[2 + i]).astype(int).clip(0, d.shape[1 - i] - 1) for i in (0, 1))
    z = d[r, c]
    ok = z > 0
    if ok.sum() < 12:
        return None
    x = np.stack([q[ok, 0] * z[ok], -q[ok, 1] * z[ok], -z[ok]], 1) @ a.pose[:3, :3].T + a.pose[:3, 3]
    done, turn, move, good = cv2.solvePnPRansac(x, pb[ok].astype(np.float64), np.array([[b.k[0], 0, b.k[2]], [0, b.k[1], b.k[3]], [0, 0, 1]]), None,
                                                iterationsCount=500, reprojectionError=12 * max(b.k[4:6]) / 960, flags=cv2.SOLVEPNP_EPNP)
    if not done or good is None or len(good) < 10:
        return None
    r = cv2.Rodrigues(turn)[0]
    here = -r.T @ move.ravel()                                         # camera b in world a
    m = (r.T * [1, -1, -1]) @ b.pose[:3, :3].T                         # world b to world a: only a turn around the vertical
    if m[1, 1] < np.cos(np.radians(6)):
        return None
    return float(np.arctan2(m[0, 2] - m[2, 0], m[0, 0] + m[2, 2])), here, b.pose[:3, 3], len(good)


def _agree(rows: List[Tuple[float, np.ndarray, np.ndarray, int]]) -> Tuple[int, Optional[np.ndarray]]:
    """The placement that most photo pairs agree on, and how many details speak for it."""
    best: Tuple[int, Optional[np.ndarray]] = (0, None)
    turn = lambda a: np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
    for angle, here, there, _ in rows:
        move = here - turn(angle) @ there
        with_it = [q for q in rows if abs(np.angle(np.exp(1j * (q[0] - angle)))) < np.radians(8)
                   and np.linalg.norm(turn(angle) @ q[2] + move - q[1]) < 0.4]
        score = sum(q[3] for q in with_it) if len(with_it) > 1 else 0
        if score > best[0]:
            w = np.array([q[3] for q in with_it], float)
            a = float(np.angle(np.sum(w * np.exp(1j * np.array([q[0] for q in with_it])))))
            m = np.eye(4)
            m[:3, :3] = turn(a)
            m[:3, 3] = np.sum([v * (q[1] - turn(a) @ q[2]) for v, q in zip(w, with_it)], axis=0) / w.sum()
            best = (int(score), m)
    return best


def align(frames: Sequence[Frame], log: Log = lambda text: None, known: Optional[Dict[int, Found]] = None) -> Aligned:
    """Corrected camera positions and depth factors for all frames of a recording (with and without a photo). Uses the photos if
    they can be matched, else the depth alone, and keeps a result only if the depth pictures fit together better than before."""
    found = align_by_photos(frames, log, known)
    if found.ok:
        before, after = agreement(frames, None), agreement(frames, found)
        log(f"depth within 3 cm of the map: {100 * before:.0f} -> {100 * after:.0f} percent")
        if after >= before - 0.01 or np.isnan(after):
            return found
        log("the photos made it worse, so they are not used for this")
    return align_by_map(frames, log)


def agreement(frames: Sequence[Frame], fix: Optional[Aligned]) -> float:
    """Share of the depth that lies within 3 cm of the surface that all depth pictures make together."""
    use = [i for i, f in enumerate(frames) if f.depth]
    if len(use) < 5:
        return float("nan")
    use = use[::max(1, len(use) // 250)]
    m, pictures = LiveMap(0.05, colour=False), []
    for i in use:
        f = frames[i] if fix is None else frames[i]._replace(pose=fix.poses[i], stretch=fix.stretch[i])
        d = f.read_depth()
        if d is not None:
            pictures.append((d, f.pose, f.kd))
            m.add(*pictures[-1])
    pts = []
    for d, pose, kd in pictures:
        r, c = np.mgrid[3:d.shape[0]:7, 3:d.shape[1]:7]
        z = d[r, c]
        ok = (z > 0.3) & (z < 4)
        q = np.stack([(c[ok] + 0.5 - kd[2]) / kd[0] * z[ok], -(r[ok] + 0.5 - kd[3]) / kd[1] * z[ok], -z[ok]], 1)
        pts.append(q @ pose[:3, :3].T + pose[:3, 3])
    pts, near = np.concatenate(pts), np.zeros(2)
    n = np.zeros(len(pts), np.int64)
    _pull(pts, n, np.ones(len(pts)), np.zeros((1, 3)), np.zeros(1), np.zeros((1, 3)), m.table, m.tsdf[:m.n], m.weight[:m.n], m.voxel,
          m.trunc, 0.13, np.zeros((1, 4, 4)), np.zeros((1, 4)), near)
    return float(near[1] / len(pts))


def align_by_photos(frames: Sequence[Frame], log: Log = lambda text: None, known: Optional[Dict[int, Found]] = None) -> Aligned:
    all_poses = np.array([f.pose for f in frames])
    same = Aligned(all_poses, np.tile([1.0, 0, 0, 0, 0, 0], (len(frames), 1)), 0.0, 0.0, 0, False)
    photo = [i for i, f in enumerate(frames) if f.image]
    if len(photo) < 6:
        return same
    fs, poses = [frames[i] for i in photo], all_poses[photo].copy()
    found = [known[f.i] for f in fs] if known else all_details(fs)
    pairs = pairs_to_compare(fs, poses)
    hits = compare_all(found, pairs, [f.k for f in fs])
    got = [(p, h) for p, h in zip(pairs, hits) if h is not None]
    log(f"{len(got)} of {len(pairs)} photo pairs match")
    if len(got) < len(photo) // 2:
        return same
    where, cam, start = same_places(found, got)
    if len(cam) < 200:
        return same

    k = np.array([f.k for f in fs])
    f = 0.5 * (k[:, 0] + k[:, 1])
    uv = (where - k[cam, 2:4]) / k[cam, :2] * f[cam, None]             # square pixels, centre at 0
    z, even = np.zeros(len(cam)), np.zeros(len(cam), bool)
    depth = [d.read_depth() for d in fs]
    for i, d in enumerate(depth):
        on = np.nonzero(cam == i)[0]
        if d is None or not len(on):
            continue
        kd = fs[i].kd
        cc = np.floor(uv[on, 0] / f[i] * kd[0] + kd[2]).astype(int)
        rr = np.floor(uv[on, 1] / f[i] * kd[1] + kd[3]).astype(int)
        ok = (cc >= 0) & (rr >= 0) & (cc < d.shape[1]) & (rr < d.shape[0])
        box = np.ones((7, 7), np.uint8)
        steep = (cv2.dilate(d, box) - cv2.erode(np.where(d > 0, d, 99).astype(np.float32), box)) / np.maximum(d, 0.1)
        z[on[ok]] = np.where(steep[rr[ok], cc[ok]] < 0.3, d[rr[ok], cc[ok]], 0)                    # not on a depth step
        even[on[ok]] = steep[rr[ok], cc[ok]] < 0.08

    r = np.einsum("nij->nji", poses[:, :3, :3] * [1, -1, -1])
    c = poses[:, :3, 3].copy()
    # first guess for each detail: the average of what the photos with depth say, else two metres ahead
    guess = np.where(z > 0, z, 2.0)
    ray = np.concatenate([uv / f[cam, None], np.ones((len(uv), 1))], 1) * guess[:, None]
    world = np.einsum("nji,nj->ni", r[cam], ray) + c[cam]
    w = np.where(z > 0, 1.0, 1e-3)
    x = np.add.reduceat(world * w[:, None], start[:-1]) / np.add.reduceat(w, start[:-1])[:, None]

    part = np.array([v.part for v in fs])
    q = np.nonzero(part[1:] == part[:-1])[0]
    steps = np.stack([q, q + 1], 1)
    down = np.einsum("nij,j->ni", r, np.array([0.0, -1, 0]))
    r2, c2, x2, _, zoom, bend = adjust(r, c, x, start, cam.astype(np.int64), uv.astype(np.float64), z, f, steps, down)

    p = np.repeat(np.arange(len(x2)), np.diff(start))
    v = np.einsum("nij,nj->ni", r2[cam], x2[p] - c2[cam])
    f = f * zoom
    uv = uv * (1 + bend * (uv ** 2).sum(1) / f[cam] ** 2)[:, None]
    e = np.linalg.norm(v[:, :2] / v[:, 2:] * f[cam, None] - uv, axis=1)
    good = (e < 3) & (v[:, 2] > 0.1)
    fixed = np.tile(np.eye(4), (len(fs), 1, 1))
    fixed[:, :3, :3], fixed[:, :3, 3] = np.einsum("nji->nij", r2) * [1, -1, -1], c2

    # depth: compare with the solved detail positions
    # only where the surface around it is even: next to an edge a phone measures too short
    ratio = np.where(good & even & (z > 0), v[:, 2] / np.maximum(z, 1e-6), np.nan)
    ratio[~((ratio > 0.8) & (ratio < 1.25))] = np.nan
    base = float(np.nanmedian(ratio)) if np.isfinite(ratio).any() else 1.0
    stretch = np.zeros((len(fs), 6))
    for i, fr in enumerate(fs):
        on = np.nonzero((cam == i) & np.isfinite(ratio))[0]
        kd = fr.kd if fr.kd is not None else [1, 1, 0, 0, 2, 2]
        px = (uv[on, 0] / f[i] * kd[0] + kd[2]) / kd[4] * 2 - 1
        py = (uv[on, 1] / f[i] * kd[1] + kd[3]) / kd[5] * 2 - 1
        stretch[i] = fit_stretch(ratio[on], px, py, float(np.median(ratio[on])) if len(on) > 40 else base)

    moved = float(np.median(np.linalg.norm(c2 - c, axis=1)))
    log(f"{len(x2):,} details in {len(fs)} photos: positions moved by {100 * moved:.1f} cm, {np.median(e[good]):.1f} pixels left, "
        f"depth was off by {100 * (1 / base - 1):+.1f} percent, focal length by {100 * (zoom - 1):+.2f}, bend {bend:+.4f}")
    return Aligned(*spread(frames, photo, all_poses, fixed, stretch), moved, float(np.median(e[good])), len(x2), True, zoom, bend)


def spread(frames: Sequence[Frame], photo: Sequence[int], old: np.ndarray, new: np.ndarray, stretch: np.ndarray
           ) -> Tuple[np.ndarray, np.ndarray]:
    """Gives the frames between two photos the correction in between."""
    from scipy.spatial.transform import Rotation, Slerp
    n, at = len(frames), np.array(photo)
    fix = np.einsum("nij,njk->nik", new, np.linalg.inv(old[at]))       # world to world, per photo
    t = np.arange(n).clip(at[0], at[-1])
    turn = Slerp(at, Rotation.from_matrix(fix[:, :3, :3]))(t).as_matrix()
    # interpolate the position itself, not the shift of the far-away origin
    out = np.tile(np.eye(4), (n, 1, 1))
    out[:, :3, :3] = turn @ old[:, :3, :3]
    shift = new[:, :3, 3] - old[at, :3, 3]
    out[:, :3, 3] = old[:, :3, 3] + np.stack([np.interp(t, at, shift[:, k]) for k in range(3)], 1)
    row = np.stack([np.interp(t, at, stretch[:, k]) for k in range(6)], 1)
    return out, row


# ---------- without photos: depth pictures against the map ----------

@nb.njit(parallel=True, cache=True, fastmath=True, error_model="numpy")
def _pull(points, node, sigma, shift, turn, pivot, table, tsdf, weight, voxel, trunc, reach, h, b, near):
    """How far each point is from the map's surface, and which way each node (one second) would have to move."""
    n = len(shift)
    parts = 16
    hh, bb = np.zeros((parts, n, 4, 4)), np.zeros((parts, n, 4))
    hits = np.zeros((parts, 2))
    for part in nb.prange(parts):
        g, j = np.zeros(3), np.zeros(4)
        for q in range(part * len(points) // parts, (part + 1) * len(points) // parts):
            k = node[q]
            c, s = np.cos(turn[k]), np.sin(turn[k])
            dx, dz = points[q, 0] - pivot[k, 0], points[q, 2] - pivot[k, 2]
            x = c * dx + s * dz + pivot[k, 0] + shift[k, 0]
            y = points[q, 1] + shift[k, 1]
            z = -s * dx + c * dz + pivot[k, 2] + shift[k, 2]
            i0, i1, i2 = int(np.floor(x / voxel)), int(np.floor(y / voxel)), int(np.floor(z / voxel))
            v, vn = _at(table, i0, i1, i2)
            if v < 0 or weight[v, vn] < 1.0 or abs(tsdf[v, vn]) > 0.98:
                continue
            if not _slope(table, tsdf, weight, i0, i1, i2, tsdf[v, vn], 0.5, g):
                continue
            size = np.sqrt((g * g).sum())
            if size < 0.08:
                continue
            d = (tsdf[v, vn] + g[0] * (x / voxel - i0 - 0.5) + g[1] * (y / voxel - i1 - 0.5) + g[2] * (z / voxel - i2 - 0.5)) / size * voxel
            hits[part, 0] += 1
            hits[part, 1] += abs(d) < 0.03
            if abs(d) > reach:
                continue
            w = 1 / (sigma[q] * sigma[q]) / (1 + (d / (2 * sigma[q])) ** 2)
            for a in range(3):
                j[a] = g[a] / size
            j[3] = j[0] * (z - pivot[k, 2] - shift[k, 2]) - j[2] * (x - pivot[k, 0] - shift[k, 0])          # turning about up
            for a in range(4):
                bb[part, k, a] += w * j[a] * d
                for e in range(4):
                    hh[part, k, a, e] += w * j[a] * j[e]
    h[:], b[:] = 0, 0
    for part in range(parts):
        h += hh[part]
        b += bb[part]
        near[0] += hits[part, 0]
        near[1] += hits[part, 1]


def align_by_map(frames: Sequence[Frame], log: Log = lambda text: None, rebuilds: int = 3) -> Aligned:
    """Corrects slow drift with the depth pictures alone: one shift and one turn per second, so that every second fits the map that
    all of them make together, and neighbouring seconds stay together."""
    depth = {i: d for i, f in enumerate(frames) if f.depth for d in [f.read_depth()] if d is not None}
    use = sorted(depth)
    poses = np.array([f.pose for f in frames])
    same = Aligned(poses, np.tile([1.0, 0, 0, 0, 0, 0], (len(frames), 1)), 0.0, 0.0, 0, False)
    if len(use) < 20:
        return same
    t = np.array([frames[i].t for i in use])
    part = np.array([frames[i].part for i in use])
    second = np.floor(t).astype(int) + 100000 * part
    names, node = np.unique(second, return_inverse=True)
    pts, own, far, pivot = [], [], [], np.zeros((len(names), 3))
    for i, k in zip(use, node):
        d, kd = depth[i], frames[i].kd
        r, c = np.mgrid[2:d.shape[0]:4, 2:d.shape[1]:4]
        z = d[r, c]
        ok = (z > 0.3) & (z < 5)
        z = z[ok]
        q = np.stack([(c[ok] + 0.5 - kd[2]) / kd[0] * z, -(r[ok] + 0.5 - kd[3]) / kd[1] * z, -z], 1)
        pts.append(q @ poses[i, :3, :3].T + poses[i, :3, 3])
        own.append(np.full(len(z), k))
        far.append(z)
        pivot[k] = poses[i, :3, 3]
    points, own, far = np.concatenate(pts), np.concatenate(own), np.concatenate(far)
    sigma = 0.012 + 0.012 * far ** 2
    n = len(names)
    shift, turn = np.zeros((n, 3)), np.zeros(n)
    chain = np.nonzero(np.diff(names) < 50000)[0]

    def moved() -> np.ndarray:
        out = poses.copy()
        k = node[np.searchsorted(use, np.arange(len(frames))).clip(0, len(use) - 1)]
        c, s = np.cos(turn[k]), np.sin(turn[k])
        r = np.zeros((len(frames), 3, 3))
        r[:, 0, 0], r[:, 0, 2], r[:, 1, 1], r[:, 2, 0], r[:, 2, 2] = c, s, 1, -s, c
        out[:, :3, :3] = r @ poses[:, :3, :3]
        out[:, :3, 3] = np.einsum("nij,nj->ni", r, poses[:, :3, 3] - pivot[k]) + pivot[k] + shift[k]
        return out

    share = []
    for turn_no in range(rebuilds + 1):
        now, m = moved(), LiveMap(0.05, colour=False)
        for i in use:
            m.add(depth[i], now[i], frames[i].kd)
        for solve in range(2):
            h, b, near = np.zeros((n, 4, 4)), np.zeros((n, 4)), np.zeros(2)
            _pull(points, own.astype(np.int64), sigma, shift, turn, pivot, m.table, m.tsdf[:m.n], m.weight[:m.n], m.voxel, m.trunc,
                  0.13, h, b, near)
            if solve == 0:
                share.append(near[1] / max(1.0, near[0]))
            if turn_no == rebuilds:
                break
            big, rhs = np.zeros((4 * n, 4 * n)), b.ravel().copy()
            for k in range(n):
                # many points of one picture share the same error: count them as a few hundred
                e = 300.0 / max(300.0, h[k].trace() * sigma.mean() ** 2)
                big[4 * k:4 * k + 4, 4 * k:4 * k + 4] = e * h[k] + np.eye(4) * 1.0
                rhs[4 * k:4 * k + 4] *= e
            tie = np.array([1 / 0.01 ** 2] * 3 + [1 / np.radians(0.15) ** 2])
            state = np.concatenate([shift, turn[:, None]], 1)
            for k in chain:
                a, c = np.arange(4 * k, 4 * k + 4), np.arange(4 * k + 4, 4 * k + 8)
                big[a, a] += tie
                big[c, c] += tie
                big[a, c] -= tie
                big[c, a] -= tie
                e = tie * (state[k + 1] - state[k])
                rhs[a] -= e
                rhs[c] += e
            big[np.arange(4), np.arange(4)] += 1e8
            step = -np.linalg.solve(big, rhs).reshape(n, 4)
            shift, turn = shift + step[:, :3].clip(-0.1, 0.1), turn + step[:, 3].clip(-0.05, 0.05)
    out, move = moved(), 0.0
    move = float(np.median(np.linalg.norm(out[:, :3, 3] - poses[:, :3, 3], axis=1)))
    log(f"no use of the photos: positions fitted to the depth map, moved by {100 * move:.1f} cm, "
        f"{100 * share[0]:.0f} -> {100 * share[-1]:.0f} percent of the depth within 3 cm of it")
    if share[-1] < share[0]:
        return same
    return Aligned(out, same.stretch, move, 0.0, 0, True)
