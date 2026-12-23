"""
Namma Space: makes the picture clean and sharp. The splats of a measured scene are rendered into the photos and adjusted,
step by step, until both look the same: colour, opacity, position, size and direction of every splat (Gaussian splatting,
Kerbl et al. 2023). Usually this needs a graphics card. Here the start is already close, because surface, camera positions
and colours are known, so a few hundred steps on a normal processor are enough.

Splats that no photo shows (the NOT SEEN tiles) are not touched.
"""

from __future__ import annotations

import time
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import numba as nb
import numpy as np

T, N = 16, 256                            # screen tiles: pixels along a side, and in all
CUT = 3.0                                 # a splat ends at this many standard deviations
F, U = np.float32, np.uint64
Log = Callable[[str], None]


@nb.njit(cache=True, fastmath=True, inline="always")
def _matrix(q0, q1, q2, q3):
    """Rotation from x, y, z, w."""
    x2, y2, z2 = q0 + q0, q1 + q1, q2 + q2
    return (F(1) - q1 * y2 - q2 * z2, q0 * y2 - q3 * z2, q0 * z2 + q3 * y2,
            q0 * y2 + q3 * z2, F(1) - q0 * x2 - q2 * z2, q1 * z2 - q3 * x2,
            q0 * z2 - q3 * y2, q1 * z2 + q3 * x2, F(1) - q0 * x2 - q1 * y2)


@nb.njit(parallel=True, cache=True, fastmath=True, error_model="numpy")
def _project(rows, xyz, logs, quat, w2c, k, w, h, soft, p, m, key):
    """The splats in rows on the screen: p = u, v, inverse covariance (3), reach x, reach y; m = 2x3 square root of the
    covariance; key = distance as a whole number, 0 for those that do not show."""
    r, t = w2c[:, :3], w2c[:, 3]
    fx, fy, cx, cy = k[0], k[1], k[2], k[3]
    for n in nb.prange(len(rows)):
        i = rows[n]
        key[n] = 0
        x, y, z = xyz[i, 0], xyz[i, 1], xyz[i, 2]
        d = r[2, 0] * x + r[2, 1] * y + r[2, 2] * z + t[2]
        if d < F(0.15):
            continue
        a, b = (r[0, 0] * x + r[0, 1] * y + r[0, 2] * z + t[0]) / d, (r[1, 0] * x + r[1, 1] * y + r[1, 2] * z + t[1]) / d
        u, v = a * fx + cx, b * fy + cy
        if u < -60 or v < -60 or u > w + 60 or v > h + 60:
            continue
        q = _matrix(quat[i, 0], quat[i, 1], quat[i, 2], quat[i, 3])
        gx, gy = fx / d, fy / d
        for c in range(3):
            s = np.exp(logs[i, c])
            e0 = r[0, 0] * q[c] + r[0, 1] * q[3 + c] + r[0, 2] * q[6 + c]
            e1 = r[1, 0] * q[c] + r[1, 1] * q[3 + c] + r[1, 2] * q[6 + c]
            e2 = r[2, 0] * q[c] + r[2, 1] * q[3 + c] + r[2, 2] * q[6 + c]
            m[i, c], m[i, 3 + c] = gx * (e0 - a * e2) * s, gy * (e1 - b * e2) * s
        s0 = m[i, 0] ** 2 + m[i, 1] ** 2 + m[i, 2] ** 2 + soft
        s1 = m[i, 0] * m[i, 3] + m[i, 1] * m[i, 4] + m[i, 2] * m[i, 5]
        s2 = m[i, 3] ** 2 + m[i, 4] ** 2 + m[i, 5] ** 2 + soft
        det = s0 * s2 - s1 * s1
        rx, ry = F(CUT) * np.sqrt(s0), F(CUT) * np.sqrt(s2)
        if rx > 200 or ry > 200 or u + rx < 0 or v + ry < 0 or u - rx > w or v - ry > h:
            continue
        p[i, 0], p[i, 1], p[i, 2], p[i, 3], p[i, 4], p[i, 5], p[i, 6] = u, v, s2 / det, -s1 / det, s0 / det, rx, ry
        key[n] = 1 + np.uint16(min(65000.0, 3000 * np.log2(d / F(0.15)) * F(3.0)))


@nb.njit(cache=True)
def _order(key, rows):
    """Splats that show, from near to far (counting sort)."""
    count = np.zeros(65537, np.int64)
    for i in range(len(key)):
        count[key[i]] += 1
    total = 0
    skip = count[0]
    count[0] = 0
    for v in range(1, 65537):
        c = count[v]
        count[v] = total
        total += c
    out = np.empty(len(key) - skip, np.int32)
    for i in range(len(key)):
        if key[i]:
            out[count[key[i]]] = rows[i]
            count[key[i]] += 1
    return out


@nb.njit(cache=True, fastmath=True, error_model="numpy")
def _bins(order, p, w, h, active):
    """For every screen tile that is worked on, the splats on it, near to far. An entry is one splat on one tile."""
    nx, ny = (w + T - 1) // T, (h + T - 1) // T
    n = len(order)
    first = np.zeros(n + 1, np.int64)
    count = np.zeros(nx * ny + 1, np.int64)
    for turn in range(2):
        if turn:
            start = np.cumsum(count)
            fill = start[:-1].copy()
            entry, splat = np.empty(start[-1], np.int64), np.empty(start[-1], np.int32)
        e = 0
        for q in range(n):
            i = order[q]
            a0, a1 = max(0, int(p[i, 0] - p[i, 5])) // T, min(w - 1, int(p[i, 0] + p[i, 5])) // T
            b0, b1 = max(0, int(p[i, 1] - p[i, 6])) // T, min(h - 1, int(p[i, 1] + p[i, 6])) // T
            for b in range(b0, b1 + 1):
                for a in range(a0, a1 + 1):
                    c = b * nx + a
                    if not active[c]:
                        continue
                    if turn:
                        entry[fill[c]], splat[fill[c]] = e, i
                        fill[c] += 1
                    else:
                        count[c + 1] += 1
                    e += 1
            first[q + 1] = e
    return first, start, entry, splat


@nb.njit(cache=True, fastmath=True, error_model="numpy")
def _tile(x0, y0, x1, y1, entry, splat, p, op, rgb, photo, out, grad, alpha, w, mode, sharpness):
    """Draws one screen tile. mode 0: picture into out; 1: each splat's share in the difference to the photo;
    2: for each splat the mean difference and the mean fourth channel of photo (its local contrast) where it shows.

    w holds ten small pictures of this tile one after the other, N numbers each: what still shines through, the colour (3), its
    difference to the photo (3), the difference weighted with the colours behind, and the pixel positions x and y. Each splat
    is one flat loop over whole rows with unsigned positions and no check for division by zero: only then does the compiler
    work on eight pixels at once.
    """
    n, wd, ht = len(splat), x1 - x0, y1 - y0
    n1, n2, n3, n4, n5, n6, n7, nx, ny = U(N), U(2 * N), U(3 * N), U(4 * N), U(5 * N), U(6 * N), U(7 * N), U(8 * N), U(9 * N)
    w[:N], w[N:8 * N] = 1, 0
    for j in range(N):
        w[8 * N + j], w[9 * N + j] = j % T, j // T
    last = n
    for q in range(n):
        i = splat[q]
        u, v, a, b, c = p[i, 0] - x0 - F(0.5), p[i, 1] - y0 - F(0.5), p[i, 2], p[i, 3], p[i, 4]
        ya, yb = max(0, int(np.ceil(v - p[i, 6]))), min(ht, int(v + p[i, 6]) + 1)
        o, r0, r1, r2, k = op[i], rgb[i, 0], rgb[i, 1], rgb[i, 2], U(q) * n1
        a, b, c = a * F(0.5 / 128), b * F(1.0 / 128), c * F(0.5 / 128)
        for z in range(ya * T, yb * T):
            j = U(z)
            dx, dy = w[j + nx] - u, w[j + ny] - v
            e = F(1) - (a * dx + b * dy) * dx - c * dy * dy
            e = e if e > F(0.9) else F(0.9)                              # never tiny numbers: they slow the processor down
            e = e * e
            e = e * e
            e = e * e
            e = e * e
            e = e * e
            e = e * e
            e = e * e                                                  # (1 - z / 128)^128, close to exp(-z)
            t = w[j]
            e = e * o if e > F(2e-6) else F(0)
            e = e if t > F(1e-6) else F(0)                               # nothing shines through any more
            alpha[k + j] = e
            g = t * e
            w[j] = t - g
            w[j + n1] += g * r0
            w[j + n2] += g * r1
            w[j + n3] += g * r2
        if q % 24 == 23:
            top = F(0)
            for y in range(ht):
                for x in range(wd):
                    top = max(top, w[y * T + x])
            if top < F(0.004):
                last = q + 1
                break
    loss = 0.0
    if mode == 0:
        for y in range(ht):
            for x in range(wd):
                j = y * T + x
                out[y0 + y, x0 + x, 0], out[y0 + y, x0 + x, 1], out[y0 + y, x0 + x, 2] = w[j + N], w[j + 2 * N], w[j + 3 * N]
                out[y0 + y, x0 + x, 3] = 1 - w[j]
        return loss
    d = np.zeros(N, F)
    for ch in range(3):
        gg = w[(4 + ch) * N:(5 + ch) * N]
        for y in range(ht):
            for x in range(wd):
                j = y * T + x
                d[j] = w[j + (1 + ch) * N] - photo[y0 + y, x0 + x, ch]
                s = np.sqrt(d[j] * d[j] + F(4e-4))                       # soft absolute difference
                loss += s
                gg[j] += s if mode == 2 else d[j] / s
        if mode == 1:                                                  # also the difference between neighbours: edges and texture
            for y in range(ht):
                for x in range(wd - 1):
                    j = y * T + x
                    f = d[j + 1] - d[j]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    gg[j + 1] += f
                    gg[j] -= f
            for y in range(ht - 1):
                for x in range(wd):
                    j = y * T + x
                    f = d[j + T] - d[j]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    gg[j + T] += f
                    gg[j] -= f
    if mode == 2:
        for y in range(ht):
            for x in range(wd):
                j = y * T + x
                w[j + 4 * N] = (w[j + 4 * N] + w[j + 5 * N] + w[j + 6 * N]) / 3
                w[j + 5 * N], w[j + 6 * N] = photo[y0 + y, x0 + x, 3], 1
    for q in range(last - 1, -1, -1):
        i = splat[q]
        u, v = p[i, 0] - x0 - F(0.5), p[i, 1] - y0 - F(0.5)
        ya, yb = max(0, int(np.ceil(v - p[i, 6]))), min(ht, int(v + p[i, 6]) + 1)
        r0, r1, r2, k = rgb[i, 0], rgb[i, 1], rgb[i, 2], U(q) * n1
        k0 = k1 = k2 = ga = gx = gy = xx = xy = yy = F(0)
        for z in range(ya * T, yb * T):
            j = U(z)
            dx, dy, e = w[j + nx] - u, w[j + ny] - v, alpha[k + j]
            g0, g1, g2, behind = w[j + n4], w[j + n5], w[j + n6], w[j + n7]
            inv = F(1) / (F(1) - e)
            was = w[j] * inv
            g = was * e
            k0 += g * g0
            k1 += g * g1
            k2 += g * g2
            f = g * (r0 * g0 + r1 * g1 + r2 * g2)
            da = f - behind * inv * e
            w[j + n7] = behind + f
            w[j] = was
            fx, fy = da * dx, da * dy
            ga += da
            gx += fx
            gy += fy
            xx += fx * dx
            xy += fx * dy
            yy += fy * dy
        z = entry[q]
        grad[z, 0], grad[z, 1], grad[z, 2], grad[z, 3], grad[z, 4] = k0, k1, k2, ga, gx
        grad[z, 5], grad[z, 6], grad[z, 7], grad[z, 8] = gy, xx, xy, yy
    return loss


@nb.njit(parallel=True, cache=True, fastmath=True, error_model="numpy")
def _draw(w, h, start, entry, splat, p, op, rgb, photo, out, grad, mode, sharpness, active, loss):
    """All screen tiles that are worked on. loss: mean difference of each of them."""
    nx, ny = (w + T - 1) // T, (h + T - 1) // T
    for c in nb.prange(nx * ny):
        if not active[c]:
            continue
        a, b = c % nx, c // nx
        s, e = start[c], start[c + 1]
        alpha, w_ = np.empty(max(1, e - s) * N, F), np.empty(10 * N, F)
        x1, y1 = min(w, a * T + T), min(h, b * T + T)
        loss[c] = _tile(a * T, b * T, x1, y1, entry[s:e], splat[s:e], p, op, rgb, photo, out, grad, alpha, w_, mode,
                        sharpness) / (3 * (x1 - a * T) * (y1 - b * T))


@nb.njit(parallel=True, cache=True, fastmath=True, error_model="numpy")
def _learn(order, first, grad, p, m, w2c, k, xyz, logs, quat, logit, rgb, op, m1, m2, count, rate, beta1, beta2, start_up,
           top_size, free):
    """Adam step for the splats that were on the screen."""
    r = w2c[:, :3]
    parts = 64
    for part in nb.prange(parts):
        s, g, n0, n1, step = np.empty(9, F), np.empty(13, F), np.empty(3, F), np.empty(3, F), np.empty(13, F)
        for q in range(part * len(order) // parts, (part + 1) * len(order) // parts):
            i = order[q]
            if free[i] < 0:
                continue
            s[:] = 0
            for e in range(first[q], first[q + 1]):
                for j in range(9):
                    s[j] += grad[e, j]
            # order: colour 3, opacity 1, position 3, size 3, turn 3
            g[0], g[1], g[2] = s[0], s[1], s[2]
            g[3] = s[3] * (1 - op[i])
            a, b, c = p[i, 2], p[i, 3], p[i, 4]
            du, dv = a * s[4] + b * s[5], b * s[4] + c * s[5]
            d = r[2, 0] * xyz[i, 0] + r[2, 1] * xyz[i, 1] + r[2, 2] * xyz[i, 2] + w2c[2, 3]
            qx, qy = (p[i, 0] - k[2]) / k[0], (p[i, 1] - k[3]) / k[1]
            # covariance: G = 1/2 S^-1 X S^-1, with X the weighted spread of the differences
            x0, x1, x2, x3 = a * s[6] + b * s[7], a * s[7] + b * s[8], b * s[6] + c * s[7], b * s[7] + c * s[8]
            g00, g01, g11 = F(0.5) * (x0 * a + x1 * b), F(0.5) * (x0 * b + x1 * c), F(0.5) * (x2 * b + x3 * c)
            for j in range(3):
                n0[j] = 2 * (g00 * m[i, j] + g01 * m[i, 3 + j])
                n1[j] = 2 * (g01 * m[i, j] + g11 * m[i, 3 + j])
                g[7 + j] = n0[j] * m[i, j] + n1[j] * m[i, 3 + j]
            cx, cy = du * k[0] / d, dv * k[1] / d
            cz = -(cx * qx + cy * qy) - (g[7] + g[8] + g[9]) / d       # further away also means smaller on the screen
            for j in range(3):
                g[4 + j] = r[0, j] * cx + r[1, j] * cy + r[2, j] * cz
            # turning about axis j of the splat sends axis a1 to a2 and a2 to -a1
            s0, s1, s2 = np.exp(logs[i, 0]), np.exp(logs[i, 1]), np.exp(logs[i, 2])
            g[10] = (n0[1] * m[i, 2] + n1[1] * m[i, 5]) * s1 / s2 - (n0[2] * m[i, 1] + n1[2] * m[i, 4]) * s2 / s1
            g[11] = (n0[2] * m[i, 0] + n1[2] * m[i, 3]) * s2 / s0 - (n0[0] * m[i, 2] + n1[0] * m[i, 5]) * s0 / s2
            g[12] = (n0[0] * m[i, 1] + n1[0] * m[i, 4]) * s0 / s1 - (n0[1] * m[i, 0] + n1[1] * m[i, 3]) * s1 / s0
            count[i] += 1
            late = min(count[i], len(start_up) - 1)
            f1, f2 = 1 / start_up[late, 0], 1 / start_up[late, 1]
            for j in range(13):
                v = g[j] if abs(g[j]) < F(1e6) else F(0)
                m1[i, j] = beta1 * m1[i, j] + (1 - beta1) * v
                m2[i, j] = beta2 * m2[i, j] + (1 - beta2) * v * v
                step[j] = rate[j] * (m1[i, j] * f1) / (np.sqrt(m2[i, j] * f2) + F(1e-12))
            for j in range(4, 13):
                step[j] *= free[i]
            for j in range(3):
                rgb[i, j] = min(F(1.05), max(F(-0.05), rgb[i, j] - step[j]))
                xyz[i, j] -= step[4 + j]
                logs[i, j] = min(top_size, max(F(-7.0), logs[i, j] - step[7 + j]))
            logit[i] = min(F(5.0), max(F(-6.0), logit[i] - step[3]))
            op[i] = 1 / (1 + np.exp(-logit[i]))
            # quaternion times small turn in the splat's own frame
            hx, hy, hz = -step[10] / 2, -step[11] / 2, -step[12] / 2
            x, y, z, w = quat[i, 0], quat[i, 1], quat[i, 2], quat[i, 3]
            x_, y_, z_ = x + w * hx + y * hz - z * hy, y + w * hy + z * hx - x * hz, z + w * hz + x * hy - y * hx
            w_ = w - x * hx - y * hy - z * hz
            size = np.sqrt(x_ * x_ + y_ * y_ + z_ * z_ + w_ * w_)
            quat[i, 0], quat[i, 1], quat[i, 2], quat[i, 3] = x_ / size, y_ / size, z_ / size, w_ / size


def tiles(w: int, h: int) -> int:
    return ((w + T - 1) // T) * ((h + T - 1) // T)


def _matrices(q: np.ndarray) -> np.ndarray:
    from scipy.spatial.transform import Rotation
    return Rotation.from_quat(q).as_matrix().astype(F)


class Painter:
    """Splats that can be drawn and adjusted. rgb and photos from 0 to 1; camera frame x right, y down, z forward."""

    PARTS = ("xyz", "logs", "quat", "rgb", "op", "logit", "free", "tag", "m1", "m2", "count")

    def __init__(self, splats: Dict[str, np.ndarray], free: Optional[np.ndarray] = None, soft: float = 0.1) -> None:
        """free: how much a splat may move, turn and grow: 1 fully, 0.1 on flat walls, -1 not at all, colour included."""
        a = lambda v: np.ascontiguousarray(v, F).copy()
        self.xyz, self.logs, self.quat, self.rgb = a(splats["xyz"]), a(np.log(splats["size"])), a(splats["quat"]), a(splats["rgb"])
        self.op = a(np.clip(splats["alpha"], 0.01, 0.99))
        self.logit = np.log(self.op / (1 - self.op)).astype(F)
        n = len(self.xyz)
        self.free = np.ones(n, F) if free is None else a(free)
        self.tag = np.zeros(n, np.int32)                               # number of the detail group it belongs to, 0 = none
        self.soft = F(soft)                                            # least size of a splat on the screen (pixels squared)
        self.m1, self.m2, self.count = np.zeros((n, 13), F), np.zeros((n, 13), F), np.zeros(n, np.int32)
        self._p, self._m, self._seen, self._all = np.empty((0, 7), F), np.empty((0, 6), F), {}, np.empty(0, np.int32)
        self.start_up = np.stack([1 - b ** np.arange(4000.0) for b in (0.9, 0.99)], 1).clip(1e-3).astype(F)            # Adam

    def _view(self, w2c: np.ndarray, k: Sequence[float], name: Optional[int] = None, active: Optional[np.ndarray] = None):
        """name: a photo that comes back again and again; the splats that show in it are remembered."""
        n, w, h = len(self.xyz), int(k[4]), int(k[5])
        if self._p.shape[0] != n:
            self._p, self._m, self._seen, self._all = np.empty((n, 7), F), np.empty((n, 6), F), {}, np.arange(n, dtype=np.int32)
        rows, uses = self._seen.get(name, (self._all, 0))
        key = np.empty(len(rows), np.uint16)
        w2c, k4 = np.ascontiguousarray(w2c, F), np.array(k[:4], F)
        _project(rows, self.xyz, self.logs, self.quat, w2c, k4, w, h, self.soft, self._p, self._m, key)
        order = _order(key, rows)
        if name is not None:
            if uses == 0:
                self._seen[name] = (np.sort(order), 1)
            elif uses < 12:
                self._seen[name] = (rows, uses + 1)
            else:
                del self._seen[name]                                   # look again at all of them now and then
        if active is None:
            active = np.ones(tiles(w, h), bool)
        return (w, h, w2c, k4, self._p, self._m, order, *_bins(order, self._p, w, h, active), active)

    def draw(self, w2c: np.ndarray, k: Sequence[float]) -> np.ndarray:
        """Picture (h, w, 4): red, green, blue, coverage."""
        w, h, _, _, p, _, _, _, start, entry, splat, active = self._view(w2c, k)
        out = np.zeros((h, w, 4), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, out, out, np.zeros((1, 9), F), 0, F(0), active, np.zeros(len(active), F))
        return out

    def step(self, photo: np.ndarray, w2c: np.ndarray, k: Sequence[float], rate: np.ndarray, top_size: float = -2.3,
             sharpness: float = 0.5, name: Optional[int] = None, active: Optional[np.ndarray] = None) -> np.ndarray:
        """One adjustment towards one photo. active: only these screen tiles. Returns the mean difference on each tile."""
        w, h, w2c, k4, p, m, order, first, start, entry, splat, active = self._view(w2c, k, name, active)
        grad, loss = np.zeros((len(entry), 9), F), np.zeros(len(active), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, np.ascontiguousarray(photo, F), np.zeros((1, 1, 4), F), grad, 1,
              F(sharpness), active, loss)
        _learn(order, first, grad, p, m, w2c, k4, self.xyz, self.logs, self.quat, self.logit, self.rgb, self.op, self.m1, self.m2,
               self.count, rate, F(0.9), F(0.99), self.start_up, F(top_size), self.free)
        return loss

    def measure(self, photo: np.ndarray, w2c: np.ndarray, k: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
        """Which splats show in a photo, and for each: sum of difference, contrast and share. photo has contrast as 4th channel."""
        w, h, _, _, p, _, order, first, start, entry, splat, active = self._view(w2c, k)
        grad = np.zeros((len(entry), 9), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, np.ascontiguousarray(photo, F), np.zeros((1, 1, 4), F), grad, 2, F(0),
              active, np.zeros(len(active), F))
        return order, np.add.reduceat(grad[:, :3], np.minimum(first[:-1], max(0, len(grad) - 1))) * (np.diff(first) > 0)[:, None]

    def cut(self, rows: np.ndarray) -> None:
        """Replaces splats by four smaller ones each, side by side along their two longest axes."""
        if not len(rows):
            return
        r = np.array(_matrices(self.quat[rows]))
        size = np.exp(self.logs[rows])
        long = np.argsort(-size, axis=1)[:, :2]
        q = np.arange(len(rows))
        axis = [r[q, :, long[:, j]] * size[q, long[:, j], None] for j in (0, 1)]
        logs = self.logs[rows].copy()
        logs[q, long[:, 0]] -= 0.55
        logs[q, long[:, 1]] -= 0.55
        first = True
        extra = []
        for a, b in ((-0.6, -0.6), (0.6, -0.6), (-0.6, 0.6), (0.6, 0.6)):
            at = self.xyz[rows] + a * axis[0] + b * axis[1]
            if first:
                place, first = at, False
            else:
                extra.append(at)
        self.xyz[rows], self.logs[rows] = place, logs
        self.m1[rows], self.m2[rows], self.count[rows] = 0, 0, 0
        n = 3 * len(rows)
        three = np.tile(rows, 3)
        self._append(dict(xyz=np.concatenate(extra), logs=np.tile(logs, (3, 1)), quat=self.quat[three], rgb=self.rgb[three],
                          op=self.op[three], logit=self.logit[three], free=self.free[three], tag=self.tag[three]), n)

    def add(self, xyz: np.ndarray, rgb: np.ndarray, size: np.ndarray, tag: np.ndarray, op: float = 0.6) -> None:
        """New round splats, free to become what the photos need."""
        n = len(xyz)
        self._append(dict(xyz=xyz, logs=np.repeat(np.log(size)[:, None], 3, 1), quat=np.tile([0.0, 0, 0, 1], (n, 1)), rgb=rgb,
                          op=np.full(n, op), logit=np.full(n, np.log(op / (1 - op))), free=np.ones(n), tag=tag), n)

    def _append(self, new: Dict[str, np.ndarray], n: int) -> None:
        new.update(m1=np.zeros((n, 13)), m2=np.zeros((n, 13)), count=np.zeros(n))
        for name in self.PARTS:
            old = getattr(self, name)
            setattr(self, name, np.concatenate([old, new[name].astype(old.dtype)]))

    def drop(self, gone: np.ndarray) -> None:
        for name in self.PARTS:
            setattr(self, name, getattr(self, name)[~gone])

    def showing(self, w2c: np.ndarray, k: Sequence[float]) -> np.ndarray:
        """Numbers of the splats that show in a view."""
        return self._view(w2c, k)[6]

    def part(self, rows: np.ndarray) -> "Painter":
        """A small model of some splats only, to work on quickly. Give it back with put."""
        q = object.__new__(Painter)
        for name in self.PARTS:
            setattr(q, name, getattr(self, name)[rows])
        q.soft, q.start_up = self.soft, self.start_up
        q._p, q._m, q._seen, q._all = np.empty((0, 7), F), np.empty((0, 6), F), {}, np.empty(0, np.int32)
        return q

    def put(self, rows: np.ndarray, q: "Painter") -> None:
        for name in self.PARTS:
            getattr(self, name)[rows] = getattr(q, name)

    def splats(self, least: float = 0.06) -> Tuple[Dict[str, np.ndarray], np.ndarray]:
        """The result, without splats that have become invisible; and which ones were kept."""
        keep = (self.op > least) | (self.free < 0)
        rgb = np.clip(self.rgb[keep], 0, 1).astype(float)
        return dict(xyz=self.xyz[keep].astype(float), alpha=self.op[keep].astype(float), rgb=rgb, f0=(rgb - 0.5) / 0.28209479,
                    size=np.exp(self.logs[keep]).astype(float), quat=self.quat[keep].astype(float)), keep


def rates(position: float = 1.0, all_: float = 1.0) -> np.ndarray:
    """Step sizes: colour, opacity (logit), position (m), size (log), turn (radians)."""
    return np.array([0.008] * 3 + [0.05] + [0.0008 * position] * 3 + [0.012] * 3 + [0.01] * 3, F) * F(all_)
