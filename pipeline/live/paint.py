"""
Namma Space: colours for a scene that was measured, not trained.

The surface is cut into small tiles. Every tile takes its colours from the photos that saw it best (close, head-on, sharp,
nothing in front), with the brightness of all photos evened out first. Tiles with detail are cut into smaller flat splats,
plain ones stay whole, so a poster is sharp and a bare wall is cheap.
"""

from __future__ import annotations

from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np

SUB = 8                                   # samples along one side of a tile
KEEP = 3                                  # photos blended per tile


class Views(NamedTuple):
    """Everything about the photos except their pixels, which are read one at a time."""
    w2c: np.ndarray                       # (n, 3, 4) world to camera, x right, y down, z forward
    k: np.ndarray                         # (n, 6) fx, fy, cx, cy, w, h
    sharp: np.ndarray                     # (n,) 0 to 1


def to_view(pose: np.ndarray) -> np.ndarray:
    """World to camera with x right, y down, z forward."""
    r = pose[:3, :3] * [1, -1, -1]
    return np.concatenate([r.T, -(r.T @ pose[:3, 3])[:, None]], 1)


@nb.njit(parallel=True, cache=True, fastmath=True)
def nearest(xyz, half, w2c, k, shrink, h, w):
    """What stands in front: for every photo, in a small copy of it, the distance to the first tile (metres).
    Each pixel also takes the nearest value next to it, so that a tile beside an edge is not coloured by what hides it."""
    n = len(w2c)
    out = np.zeros((n, h, w), np.float32)
    for f in nb.prange(n):
        t, fx, fy, cx, cy = w2c[f], k[f, 0] / shrink, k[f, 1] / shrink, k[f, 2] / shrink, k[f, 3] / shrink
        z = np.full((h + 2, w + 2), np.float32(1e9))
        for i in range(len(xyz)):
            x, y, q = xyz[i, 0], xyz[i, 1], xyz[i, 2]
            d = t[2, 0] * x + t[2, 1] * y + t[2, 2] * q + t[2, 3]
            if d < 0.1:
                continue
            u = (t[0, 0] * x + t[0, 1] * y + t[0, 2] * q + t[0, 3]) / d * fx + cx
            v = (t[1, 0] * x + t[1, 1] * y + t[1, 2] * q + t[1, 3]) / d * fy + cy
            r = half * fx / d + 0.35
            if u < -r or v < -r or u > w + r or v > h + r:
                continue
            for a in range(max(0, int(v - r + 0.5)), min(h, int(v + r + 0.5))):
                for b in range(max(0, int(u - r + 0.5)), min(w, int(u + r + 0.5))):
                    if d < z[a + 1, b + 1]:
                        z[a + 1, b + 1] = d
        for a in range(h):
            for b in range(w):
                out[f, a, b] = z[a:a + 3, b:b + 3].min()
    return out


def stack(small: Sequence[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
    """Small photos in one block (they may differ in shape), and their sizes."""
    h, w = max(s.shape[0] for s in small), max(s.shape[1] for s in small)
    out = np.zeros((len(small), h, w, 3), np.uint8)
    for i, s in enumerate(small):
        out[i, :s.shape[0], :s.shape[1]] = s
    return out, np.array([s.shape[:2] for s in small])


@nb.njit(parallel=True, cache=True, fastmath=True)
def common(xyz, normal, w2c, k, front, shrink, small, shape, gain, near):
    """What the photos that can see a tile agree on: the middle colour, how many photos see it, how many of them show about that
    colour (within near), and from how far apart they look (degrees, about)."""
    n, m = len(xyz), len(w2c)
    colour, count, same, apart = np.zeros((n, 3), np.float32), np.zeros(n, np.int32), np.zeros(n, np.int32), np.zeros(n, np.float32)
    h, w = front.shape[1], front.shape[2]
    for i in nb.prange(n):
        x, y, z = xyz[i, 0], xyz[i, 1], xyz[i, 2]
        nx, ny, nz = normal[i, 0], normal[i, 1], normal[i, 2]
        look, way, c = np.empty((3, m), np.float32), np.empty((m, 3), np.float32), 0
        for f in range(m):
            t = w2c[f]
            d = t[2, 0] * x + t[2, 1] * y + t[2, 2] * z + t[2, 3]
            if d < 0.2 or d > 7:
                continue
            px = (t[0, 0] * x + t[0, 1] * y + t[0, 2] * z + t[0, 3]) / d
            py = (t[1, 0] * x + t[1, 1] * y + t[1, 2] * z + t[1, 3]) / d
            u, v = px * k[f, 0] + k[f, 2], py * k[f, 1] + k[f, 3]
            if min(u / k[f, 4], 1 - u / k[f, 4], v / k[f, 5], 1 - v / k[f, 5]) < 0.02:
                continue
            a = -((t[0, 0] * nx + t[0, 1] * ny + t[0, 2] * nz) * px + (t[1, 0] * nx + t[1, 1] * ny + t[1, 2] * nz) * py
                  + (t[2, 0] * nx + t[2, 1] * ny + t[2, 2] * nz)) / np.sqrt(px * px + py * py + 1)
            if a < 0.2:
                continue
            if front[f, min(h - 1, int(v / shrink)), min(w - 1, int(u / shrink))] < d - 0.035 - 2.2 * d * shrink / k[f, 0] * np.sqrt(1 - min(1.0, a) ** 2) / a:
                continue
            sh, sw = shape[f, 0], shape[f, 1]
            u, v = min(max(u / k[f, 4] * sw - 0.5, 0.0), sw - 1.001), min(max(v / k[f, 5] * sh - 0.5, 0.0), sh - 1.001)
            cc, rr = int(u), int(v)
            e, g = u - cc, v - rr
            for p in range(3):
                look[p, c] = gain[f, p] * ((small[f, rr, cc, p] * (1 - e) + small[f, rr, cc + 1, p] * e) * (1 - g)
                                           + (small[f, rr + 1, cc, p] * (1 - e) + small[f, rr + 1, cc + 1, p] * e) * g)
            q = np.sqrt(px * px + py * py + 1)
            for p in range(3):
                way[c, p] = (t[0, p] * px + t[1, p] * py + t[2, p]) / q
            c += 1
        count[i] = c
        if c == 0:
            continue
        for p in range(3):
            s = np.sort(look[p, :c])
            colour[i, p] = s[c // 2] if c % 2 else 0.5 * (s[c // 2 - 1] + s[c // 2])
        sx = sy = sz = 0.0
        for q in range(c):
            if max(abs(look[0, q] - colour[i, 0]), abs(look[1, q] - colour[i, 1]), abs(look[2, q] - colour[i, 2])) < near:
                same[i] += 1
                sx, sy, sz = sx + way[q, 0], sy + way[q, 1], sz + way[q, 2]
        if same[i]:
            apart[i] = 2 * np.degrees(np.arccos(min(1.0, np.sqrt(sx * sx + sy * sy + sz * sz) / same[i])))
    return colour, count, same, apart


@nb.njit(parallel=True, cache=True, fastmath=True)
def choose(xyz, normal, w2c, k, sharp, front, shrink, small=None, shape=None, gain=None, usual=None, limit=0.0):
    """The best KEEP photos for every tile: numbers (-1 = none) and scores. With usual (the colours from common): photos that show
    something quite different in that place are passed over, because somebody or something stood in front."""
    n, m = len(xyz), len(w2c)
    best = np.full((n, KEEP), -1, np.int32)
    score = np.zeros((n, KEEP), np.float32)
    h, w = front.shape[1], front.shape[2]
    for i in nb.prange(n):
        x, y, z = xyz[i, 0], xyz[i, 1], xyz[i, 2]
        nx, ny, nz = normal[i, 0], normal[i, 1], normal[i, 2]
        for f in range(m):
            t = w2c[f]
            d = t[2, 0] * x + t[2, 1] * y + t[2, 2] * z + t[2, 3]
            if d < 0.2 or d > 8:
                continue
            px = (t[0, 0] * x + t[0, 1] * y + t[0, 2] * z + t[0, 3]) / d
            py = (t[1, 0] * x + t[1, 1] * y + t[1, 2] * z + t[1, 3]) / d
            u, v = px * k[f, 0] + k[f, 2], py * k[f, 1] + k[f, 3]
            edge = min(u / k[f, 4], 1 - u / k[f, 4], v / k[f, 5], 1 - v / k[f, 5])
            if edge < 0.015:
                continue
            # how squarely the photo looks at the tile
            a = -((t[0, 0] * nx + t[0, 1] * ny + t[0, 2] * nz) * px + (t[1, 0] * nx + t[1, 1] * ny + t[1, 2] * nz) * py
                  + (t[2, 0] * nx + t[2, 1] * ny + t[2, 2] * nz)) / np.sqrt(px * px + py * py + 1)
            if a < 0.15:
                continue
            s = a / (d * d) * sharp[f] * min(1.0, edge / 0.12)
            if s <= score[i, KEEP - 1]:
                continue
            c, r = min(w - 1, int(u / shrink)), min(h - 1, int(v / shrink))
            if front[f, r, c] < d - 0.035 - 2.2 * d * shrink / k[f, 0] * np.sqrt(1 - min(1.0, a) ** 2) / a:
                continue                                                   # something stands in front
            if usual is not None and usual[i, 0] >= 0:
                c, r = min(shape[f, 1] - 1, int(u / k[f, 4] * shape[f, 1])), min(shape[f, 0] - 1, int(v / k[f, 5] * shape[f, 0]))
                if max(abs(small[f, r, c, 0] * gain[f, 0] - usual[i, 0]), abs(small[f, r, c, 1] * gain[f, 1] - usual[i, 1]),
                       abs(small[f, r, c, 2] * gain[f, 2] - usual[i, 2])) > limit:
                    continue
            j = KEEP - 1
            while j > 0 and s > score[i, j - 1]:
                score[i, j], best[i, j] = score[i, j - 1], best[i, j - 1]
                j -= 1
            score[i, j], best[i, j] = s, f
    return best, score


@nb.njit(parallel=True, cache=True, fastmath=True)
def sample(img, gain, w2c, k, xyz, ua, va, rows, w, colour, total):
    """Adds one photo's colours to the SUB x SUB samples of the tiles in rows, with weight w."""
    h, wd = img.shape[0], img.shape[1]
    for q in nb.prange(len(rows)):
        i, g = rows[q], w[q]
        for a in range(SUB):
            for b in range(SUB):
                fa, fb = (a + 0.5) / SUB - 0.5, (b + 0.5) / SUB - 0.5
                x = xyz[i, 0] + ua[i, 0] * fa + va[i, 0] * fb
                y = xyz[i, 1] + ua[i, 1] * fa + va[i, 1] * fb
                z = xyz[i, 2] + ua[i, 2] * fa + va[i, 2] * fb
                d = w2c[2, 0] * x + w2c[2, 1] * y + w2c[2, 2] * z + w2c[2, 3]
                u = (w2c[0, 0] * x + w2c[0, 1] * y + w2c[0, 2] * z + w2c[0, 3]) / d * k[0] + k[2] - 0.5
                v = (w2c[1, 0] * x + w2c[1, 1] * y + w2c[1, 2] * z + w2c[1, 3]) / d * k[1] + k[3] - 0.5
                u, v = min(max(u, 0.0), wd - 1.001), min(max(v, 0.0), h - 1.001)
                c, r = int(u), int(v)
                e, f = u - c, v - r
                for p in range(3):
                    colour[i, a, b, p] += g * gain[p] * (
                        (img[r, c, p] * (1 - e) + img[r, c + 1, p] * e) * (1 - f)
                        + (img[r + 1, c, p] * (1 - e) + img[r + 1, c + 1, p] * e) * f)
        total[i] += g


def even_out(seen: np.ndarray, colour: np.ndarray, count: int, rounds: int = 12) -> np.ndarray:
    """One brightness factor per photo and colour, so that the same place looks the same in every photo.

    seen (n, m) photo numbers or -1, colour (n, m, 3) what each photo shows at that place.
    """
    ok = (seen >= 0) & (colour.min(2) > 6) & (colour.max(2) < 249)
    ok &= ok.sum(1, keepdims=True) > 1
    gain = np.ones((count, 3))
    if not ok.any():
        return gain
    rows, cols = np.nonzero(ok)
    f, log = seen[rows, cols], np.log(colour[rows, cols])
    n = len(seen)
    g = np.zeros((count, 3))
    here = np.maximum(np.bincount(rows, minlength=n), 1)[:, None]
    per = np.bincount(f, minlength=count)[:, None]
    for _ in range(rounds):
        value = log + g[f]
        mean = np.stack([np.bincount(rows, value[:, p], n) for p in range(3)], 1) / here
        off = np.clip(mean[rows] - log, -0.7, 0.7)
        g = np.stack([np.bincount(f, off[:, p], count) for p in range(3)], 1) / (per + 30.0)
        g -= np.average(g, axis=0, weights=per[:, 0] + 1e-9)
    return np.exp(g)


@nb.njit(cache=True, fastmath=True)
def split(colour, limit):
    """Cuts every tile into 1, 4, 16 or 64 pieces, as fine as its detail needs.
    Rows of (tile, centre a, centre b, side as a share of the tile, red, green, blue)."""
    n = colour.shape[0]
    out, count = np.empty((2 * n + 64, 7), np.float32), 0
    stack = np.empty((3 * 8 + 4, 3), np.int64)
    for i in range(n):
        if count + SUB * SUB > len(out):
            more = np.empty((2 * len(out), 7), np.float32)
            more[:count] = out[:count]
            out = more
        stack[0] = (0, 0, SUB)
        top = 1
        while top:
            top -= 1
            a, b, s = stack[top]
            m0 = m1 = m2 = q = 0.0
            for r in range(a, a + s):
                for c in range(b, b + s):
                    x, y, z = colour[i, r, c, 0], colour[i, r, c, 1], colour[i, r, c, 2]
                    m0, m1, m2, q = m0 + x, m1 + y, m2 + z, q + x * x + y * y + z * z
            c = s * s
            m0, m1, m2 = m0 / c, m1 / c, m2 / c
            if s > 1 and q / c - m0 * m0 - m1 * m1 - m2 * m2 > limit * limit * 3 * np.sqrt(SUB / s):
                s //= 2
                for r in range(4):
                    stack[top] = (a + s * (r & 1), b + s * (r >> 1), s)
                    top += 1
                continue
            out[count, 0], out[count, 1], out[count, 2] = i, (a + s / 2) / SUB - 0.5, (b + s / 2) / SUB - 0.5
            out[count, 3], out[count, 4], out[count, 5], out[count, 6] = s / SUB, m0, m1, m2
            count += 1
    return out[:count]
