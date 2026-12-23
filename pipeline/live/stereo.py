"""
Namma Space: depth pictures from photos whose positions are known. For recordings without a depth sensor.

A room is mostly floor, walls and things that stand square in it. So every photo is compared with a few others on planes in the
three directions of the room, a few centimetres apart: where the plane is right, all photos show the same picture on it.
Plain areas take the plane of their edges. What the depth pictures do not agree on is dropped.
Runs on the processor only, no trained model.
"""

from __future__ import annotations

from typing import List, NamedTuple, Sequence, Tuple

import cv2
import numba as nb
import numpy as np

LONG = 320                                # photos are compared at this size (long side)
NEAR, FAR = 0.35, 6.5
WINDOW = (7, 7)
NONE = 255                                # cost of a plane that is behind the camera or too far


class View(NamedTuple):
    grey: np.ndarray                      # float32
    r: np.ndarray                         # world to camera: x right, y down, z ahead
    c: np.ndarray                         # camera position (room frame, metres)
    k: np.ndarray                         # 3x3
    mean: np.ndarray
    spread: np.ndarray                    # local contrast


def view(rgb: np.ndarray, r: np.ndarray, c: np.ndarray, k: Sequence[float]) -> View:
    h, w = rgb.shape[:2]
    s = LONG / max(h, w)
    small = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
    m, spread = _local(g)
    sx, sy = g.shape[1] / w, g.shape[0] / h
    return View(g, r, c, np.array([[k[0] * sx, 0, k[2] * sx], [0, k[1] * sy, k[3] * sy], [0, 0, 1.0]]), m, spread)


def _local(g: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    m = cv2.blur(g, WINDOW)
    return m, cv2.sqrt(cv2.max(cv2.blur(g * g, WINDOW) - m * m, 0.0))


@nb.njit(cache=True, fastmath=True, nogil=True)
def _together(prod, gm, gs, mean, spread, weight, z0, z1, ray, dist, keep, out):
    """Similarity in all photos to one cost: the better half of them counts, so a photo that sees something else there does no harm."""
    n, h, w = prod.shape
    s = np.zeros(n)
    for y in range(h):
        for x in range(w):
            z = dist / ray[y, x] if ray[y, x] != 0 else -1.0
            if not (z0 < z < z1):
                out[y, x] = 255
                continue
            m = 0
            for i in range(n):
                if gs[i, y, x] < 100:                                  # else beyond the edge of the other photo
                    v = (prod[i, y, x] - gm[i, y, x] * mean[y, x]) / (gs[i, y, x] * spread[y, x] + 2.0)
                    j = m
                    while j > 0 and s[j - 1] < v:
                        s[j] = s[j - 1]
                        j -= 1
                    s[j] = v
                    m += 1
            if m < 2:
                out[y, x] = 128 if m == 0 else 120
                continue
            k = min(m, keep)
            v = 0.0
            for j in range(k):
                v += s[j]
            v = max(0.0, v / k) * weight[y, x]
            out[y, x] = np.uint8(min(250.0, 128.0 * (1.0 - v)))


def costs(ref: View, others: Sequence[View], axis: int, places: np.ndarray, plain: float = 2.5) -> np.ndarray:
    """How badly the photos fit on each plane (coordinate axis = place): (h, w, places), 0 to 250, 255 impossible."""
    h, w = ref.grey.shape
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    ray = ((x + 0.5 - ref.k[0, 2]) / ref.k[0, 0] * ref.r[0, axis] + (y + 0.5 - ref.k[1, 2]) / ref.k[1, 1] * ref.r[1, axis] + ref.r[2, axis]).astype(np.float32)
    out = np.empty((len(places), h, w), np.uint8)
    half, n = np.array([[1, 0, 0.5], [0, 1, 0.5], [0, 0, 1.0]]), ref.r[:, axis]
    before, after = np.linalg.inv(ref.k) @ half, [np.linalg.inv(half) @ o.k for o in others]
    rel = [(o.r @ ref.r.T, o.r @ (ref.c - o.c)) for o in others]
    weight = ref.spread ** 2 / (ref.spread ** 2 + plain ** 2)          # plain areas say nothing themselves
    prod, gm, gs = (np.empty((len(others), h, w), np.float32) for _ in range(3))
    lo, hi = float(ray.min()), float(ray.max())
    for q, at in enumerate(places):
        dist = float(at - ref.c[axis])
        ends = [dist / v for v in (lo, hi) if v * dist > 0]
        if not ends or min(ends) > FAR:
            out[q] = NONE
            continue
        for i, o in enumerate(others):
            m = after[i] @ (rel[i][0] + np.outer(rel[i][1], n) / dist) @ before
            g = cv2.warpPerspective(o.grey, m, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=-1000)
            gm[i], gs[i] = _local(g)
            prod[i] = cv2.blur(g * ref.grey, WINDOW)
        _together(prod, gm, gs, ref.mean, ref.spread, weight, NEAR, FAR, ray, dist, max(2, (len(others) + 1) // 2), out[q])
    return np.ascontiguousarray(out.transpose(1, 2, 0))


@nb.njit(cache=True, fastmath=True, nogil=True)
def _smooth(cost, edge, small, big):
    """Neighbouring pixels should lie on the same plane, unless the photo has an edge there (semi-global matching, 4 directions)."""
    h, w, n = cost.shape
    total = np.zeros((h, w, n), np.uint16)
    for way in range(4):
        across = way < 2
        lines, length = (h, w) if across else (w, h)
        last, now = np.zeros(n + 2, np.float32), np.zeros(n + 2, np.float32)
        for a in range(lines):
            low = 0.0
            for step in range(length):
                b = step if way % 2 == 0 else length - 1 - step
                y, x = (a, b) if across else (b, a)
                p2 = big / (1.0 + edge[y, x] * 0.08)
                p2 = p2 if p2 > 2 * small else 2 * small
                new = 1e9
                if step == 0:
                    for d in range(n):
                        now[d + 1] = cost[y, x, d]
                        new = min(new, now[d + 1])
                else:
                    for d in range(1, n + 1):
                        v = last[d]
                        v = min(v, last[d - 1] + small)
                        v = min(v, last[d + 1] + small)
                        v = min(v, low + p2)
                        v = v - low + cost[y, x, d - 1]
                        now[d] = v
                        new = min(new, v)
                now[0], now[n + 1] = 1e9, 1e9
                low = new
                for d in range(n):
                    total[y, x, d] += np.uint16(min(now[d + 1], 16000.0))
                last, now = now, last
    return total


@nb.njit(cache=True, fastmath=True, nogil=True)
def _pick(total, cost, best, sure, place):
    """The plane with the lowest cost, between the steps too."""
    h, w, n = total.shape
    for y in range(h):
        for x in range(w):
            k, v = 0, 1 << 30
            for d in range(n):
                if cost[y, x, d] != 255 and total[y, x, d] < v:
                    k, v = d, int(total[y, x, d])
            if v >= best[y, x]:
                continue
            best[y, x], sure[y, x], place[y, x] = v, cost[y, x, k], k
            if 0 < k < n - 1 and cost[y, x, k - 1] != 255 and cost[y, x, k + 1] != 255:
                a, b, c = float(total[y, x, k - 1]), float(v), float(total[y, x, k + 1])
                if a + c - 2 * b > 0:
                    place[y, x] = k + 0.5 * (a - c) / (a + c - 2 * b)


def spaced(low: float, high: float, at: float) -> np.ndarray:
    """Places of the planes between low and high: 2 cm apart near the camera (at), 8 cm where that is less than a pixel."""
    out = []
    for way, end in ((-1, at - low), (1, high - at)):
        d, side = 0.12, []
        while d < end:
            side.append(at + way * d)
            d += min(0.08, max(0.02, 0.02 * d * d))
        out += side[::-1] if way < 0 else side
    return np.array(out)


def depth(ref: View, others: Sequence[View], room: Sequence[float], small: float = 6, big: float = 70) -> Tuple[np.ndarray, np.ndarray]:
    """Depth along the camera axis (0 unknown) and the cost of the match (0 good, 128 says nothing). room: length, width, height."""
    h, w = ref.grey.shape
    y, x = np.mgrid[0:h, 0:w]
    ray = np.stack([(x + 0.5 - ref.k[0, 2]) / ref.k[0, 0], (y + 0.5 - ref.k[1, 2]) / ref.k[1, 1], np.ones((h, w))], 2) @ ref.r
    edge = cv2.magnitude(cv2.Sobel(ref.grey, cv2.CV_32F, 1, 0, scale=0.25), cv2.Sobel(ref.grey, cv2.CV_32F, 0, 1, scale=0.25))
    best, sure, z = np.full((h, w), 1 << 29, np.int64), np.full((h, w), 255, np.uint8), np.zeros((h, w))
    for axis, (a, b) in enumerate(((-room[0] / 2, room[0] / 2), (0.0, room[2]), (-room[1] / 2, room[1] / 2))):
        places = spaced(a - 0.3, b + 0.3, float(ref.c[axis]))
        cost = costs(ref, others, axis, places)
        place = np.full((h, w), -1.0)
        _pick(_smooth(cost, edge, small, big), cost, best, sure, place)
        new = place >= 0
        with np.errstate(divide="ignore", invalid="ignore"):
            z[new] = ((np.interp(place, np.arange(len(places)), places) - ref.c[axis]) / ray[..., axis])[new]
    z[~((z > NEAR) & (z < FAR))] = 0
    return z.astype(np.float32), sure


@nb.njit(cache=True, fastmath=True, nogil=True)
def _vote(z, r, c, k, zs, rs, cs, ks, yes, no):
    """How many other depth pictures see each point where this one puts it, and how many look right through it."""
    h, w = z.shape
    for y in range(h):
        for x in range(w):
            d = z[y, x]
            if d <= 0:
                continue
            a, b = (x + 0.5 - k[0, 2]) / k[0, 0] * d, (y + 0.5 - k[1, 2]) / k[1, 1] * d
            px = r[0, 0] * a + r[1, 0] * b + r[2, 0] * d + c[0]
            py = r[0, 1] * a + r[1, 1] * b + r[2, 1] * d + c[1]
            pz = r[0, 2] * a + r[1, 2] * b + r[2, 2] * d + c[2]
            for i in range(len(zs)):
                qx, qy, qz = px - cs[i, 0], py - cs[i, 1], pz - cs[i, 2]
                u = rs[i, 0, 0] * qx + rs[i, 0, 1] * qy + rs[i, 0, 2] * qz
                v = rs[i, 1, 0] * qx + rs[i, 1, 1] * qy + rs[i, 1, 2] * qz
                f = rs[i, 2, 0] * qx + rs[i, 2, 1] * qy + rs[i, 2, 2] * qz
                if f < 0.2:
                    continue
                col, row = int(np.floor(u / f * ks[i, 0, 0] + ks[i, 0, 2])), int(np.floor(v / f * ks[i, 1, 1] + ks[i, 1, 2]))
                if col < 0 or row < 0 or col >= w or row >= h or zs[i, row, col] <= 0:
                    continue
                off = zs[i, row, col] - f
                if abs(off) < 0.02 + 0.02 * f:
                    yes[y, x] += 1
                elif off > 0.06 + 0.04 * f:
                    no[y, x] += 1


def far_side(v: View, room: Sequence[float]) -> np.ndarray:
    """Depth at which the line of sight of every pixel leaves the room."""
    h, w = v.grey.shape
    y, x = np.mgrid[0:h, 0:w]
    ray = np.stack([(x + 0.5 - v.k[0, 2]) / v.k[0, 0], (y + 0.5 - v.k[1, 2]) / v.k[1, 1], np.ones((h, w))], 2) @ v.r
    low, high = np.array([-room[0] / 2, 0, -room[1] / 2]), np.array([room[0] / 2, room[2], room[1] / 2])
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(ray > 0, (high - v.c) / ray, (low - v.c) / ray).min(2)
    return np.where((z > NEAR) & (z < FAR + 1), z, 0).astype(np.float32)


class Together:
    """Depth pictures of one room that check each other."""

    def __init__(self, depths: Sequence[np.ndarray], views: Sequence[View], partners: Sequence[Sequence[int]]) -> None:
        self.z, self.views, self.partners = np.stack(depths), views, [np.array(p, int) for p in partners]
        self.r, self.c, self.k = np.array([v.r for v in views]), np.array([v.c for v in views]), np.array([v.k for v in views])

    def votes(self, i: int, z: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        yes, no, o, v = np.zeros(z.shape, np.int32), np.zeros(z.shape, np.int32), self.partners[i], self.views[i]
        if len(o):
            _vote(z, v.r, v.c, v.k, self.z[o], self.r[o], self.c[o], self.k[o], yes, no)
        return yes, no

    def check(self, room: Sequence[float]) -> None:
        """Keeps only what at least two others confirm, and more of them confirm than look through it. On the walls, the floor and
        the ceiling of the room one is enough."""
        out = []
        for i, z in enumerate(self.z):
            yes, no = self.votes(i, z)
            flat = np.abs(z - far_side(self.views[i], room)) < 0.04 + 0.02 * z
            out.append(np.where(((yes >= 2) & (yes > no)) | ((yes >= 1) & flat & (yes >= no)), z, 0))
        self.z = np.stack(out).astype(np.float32)
