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

T = 16                                    # screen tiles, pixels
CUT = 3.0                                 # a splat ends at this many standard deviations
F = np.float32
Log = Callable[[str], None]


@nb.njit(cache=True, fastmath=True, inline="always")
def _matrix(q0, q1, q2, q3):
    """Rotation from x, y, z, w."""
    x2, y2, z2 = q0 + q0, q1 + q1, q2 + q2
    return (F(1) - q1 * y2 - q2 * z2, q0 * y2 - q3 * z2, q0 * z2 + q3 * y2,
            q0 * y2 + q3 * z2, F(1) - q0 * x2 - q2 * z2, q1 * z2 - q3 * x2,
            q0 * z2 - q3 * y2, q1 * z2 + q3 * x2, F(1) - q0 * x2 - q1 * y2)


@nb.njit(parallel=True, cache=True, fastmath=True)
def _project(xyz, logs, quat, w2c, k, w, h, soft, p, m, key):
    """Splats on the screen: p = u, v, inverse covariance (3), reach x, reach y; m = 2x3 square root of the covariance."""
    r, t = w2c[:, :3], w2c[:, 3]
    fx, fy, cx, cy = k[0], k[1], k[2], k[3]
    for i in nb.prange(len(xyz)):
        key[i] = 0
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
        key[i] = 1 + np.uint16(min(65000.0, 3000 * np.log2(d / F(0.15)) * F(3.0)))


@nb.njit(cache=True)
def _order(key):
    """Visible splats from near to far (counting sort)."""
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
            out[count[key[i]]] = i
            count[key[i]] += 1
    return out


@nb.njit(cache=True, fastmath=True)
def _bins(order, p, w, h):
    """For every screen tile the splats on it, near to far. An entry is one splat on one tile."""
    nx, ny = (w + T - 1) // T, (h + T - 1) // T
    n = len(order)
    first = np.zeros(n + 1, np.int64)
    count = np.zeros(nx * ny + 1, np.int64)
    for q in range(n):
        i = order[q]
        a0, a1 = max(0, int(p[i, 0] - p[i, 5])) // T, min(w - 1, int(p[i, 0] + p[i, 5])) // T
        b0, b1 = max(0, int(p[i, 1] - p[i, 6])) // T, min(h - 1, int(p[i, 1] + p[i, 6])) // T
        first[q + 1] = first[q] + max(0, a1 - a0 + 1) * max(0, b1 - b0 + 1)
        for b in range(b0, b1 + 1):
            for a in range(a0, a1 + 1):
                count[b * nx + a + 1] += 1
    start = np.cumsum(count)
    fill = start[:-1].copy()
    entry, splat = np.empty(start[-1], np.int64), np.empty(start[-1], np.int32)
    for q in range(n):
        i, e = order[q], first[q]
        a0, a1 = max(0, int(p[i, 0] - p[i, 5])) // T, min(w - 1, int(p[i, 0] + p[i, 5])) // T
        b0, b1 = max(0, int(p[i, 1] - p[i, 6])) // T, min(h - 1, int(p[i, 1] + p[i, 6])) // T
        for b in range(b0, b1 + 1):
            for a in range(a0, a1 + 1):
                c = b * nx + a
                entry[fill[c]], splat[fill[c]] = e, i
                fill[c] += 1
                e += 1
    return first, start, entry, splat


@nb.njit(cache=True, fastmath=True)
def _tile(x0, y0, x1, y1, entry, splat, p, op, rgb, photo, out, grad, alpha, mode, sharpness):
    """Draws one screen tile. mode 0: picture into out; 1: each splat's share in the difference to the photo;
    2: for each splat the mean difference and the mean fourth channel of photo (its local contrast) where it shows."""
    n, wd = len(splat), x1 - x0
    tr = np.ones((T, T), F)
    c0, c1, c2 = np.zeros((T, T), F), np.zeros((T, T), F), np.zeros((T, T), F)
    ex = np.empty(T, F)
    last = n
    for q in range(n):
        i = splat[q]
        u, v, a, b, c = p[i, 0] - x0 - F(0.5), p[i, 1] - y0 - F(0.5), p[i, 2], p[i, 3], p[i, 4]
        xa, xb = max(0, int(np.ceil(u - p[i, 5]))), min(wd, int(u + p[i, 5]) + 1)
        ya, yb = max(0, int(np.ceil(v - p[i, 6]))), min(y1 - y0, int(v + p[i, 6]) + 1)
        o, r0, r1, r2 = op[i], rgb[i, 0], rgb[i, 1], rgb[i, 2]
        for y in range(ya, yb):
            dy = y - v
            row, t, s0, s1, s2 = alpha[q, y], tr[y], c0[y], c1[y], c2[y]
            for x in range(xa, xb):
                dx = x - u
                e = F(1) - (a * dx * dx + 2 * b * dx * dy + c * dy * dy) * F(0.5 / 128)
                e = e if e > 0 else F(0)
                e *= e
                e *= e
                e *= e
                e *= e
                e *= e
                e *= e
                e *= e                                                 # (1 - z / 128)^128, close to exp(-z)
                e *= o
                row[x] = e
                g = t[x] * e
                s0[x] += g * r0
                s1[x] += g * r1
                s2[x] += g * r2
                t[x] -= g
        if q % 32 == 31:
            top = F(0)
            for y in range(y1 - y0):
                for x in range(wd):
                    top = max(top, tr[y, x])
            if top < F(0.004):
                last = q + 1
                break
    loss = 0.0
    if mode == 0:
        for y in range(y1 - y0):
            for x in range(wd):
                out[y0 + y, x0 + x, 0], out[y0 + y, x0 + x, 1], out[y0 + y, x0 + x, 2] = c0[y, x], c1[y, x], c2[y, x]
                out[y0 + y, x0 + x, 3] = 1 - tr[y, x]
        return loss
    g0, g1, g2 = np.zeros((T, T), F), np.zeros((T, T), F), np.zeros((T, T), F)
    ht = y1 - y0
    d = np.empty((T, T), F)
    for ch, (cc, gg) in enumerate(((c0, g0), (c1, g1), (c2, g2))):
        for y in range(ht):
            for x in range(wd):
                d[y, x] = cc[y, x] - photo[y0 + y, x0 + x, ch]
                s = np.sqrt(d[y, x] * d[y, x] + F(4e-4))                  # soft absolute difference
                loss += s
                gg[y, x] += s if mode == 2 else d[y, x] / s
        if mode == 1:                                                  # also the difference between neighbours: edges and texture
            for y in range(ht):
                for x in range(wd - 1):
                    f = d[y, x + 1] - d[y, x]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    gg[y, x + 1] += f
                    gg[y, x] -= f
            for y in range(ht - 1):
                for x in range(wd):
                    f = d[y + 1, x] - d[y, x]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    gg[y + 1, x] += f
                    gg[y, x] -= f
    if mode == 2:
        for y in range(ht):
            for x in range(wd):
                g0[y, x] = (g0[y, x] + g1[y, x] + g2[y, x]) / 3
                g1[y, x], g2[y, x] = photo[y0 + y, x0 + x, 3], 1
    b0, b1, b2 = np.zeros((T, T), F), np.zeros((T, T), F), np.zeros((T, T), F)
    for q in range(last - 1, -1, -1):
        i = splat[q]
        u, v = p[i, 0] - x0 - F(0.5), p[i, 1] - y0 - F(0.5)
        xa, xb = max(0, int(np.ceil(u - p[i, 5]))), min(wd, int(u + p[i, 5]) + 1)
        ya, yb = max(0, int(np.ceil(v - p[i, 6]))), min(y1 - y0, int(v + p[i, 6]) + 1)
        r0, r1, r2 = rgb[i, 0], rgb[i, 1], rgb[i, 2]
        k0 = k1 = k2 = ga = gx = gy = xx = xy = yy = F(0)
        for y in range(ya, yb):
            dy = y - v
            row, t = alpha[q, y], tr[y]
            h0, h1, h2, l0, l1, l2 = g0[y], g1[y], g2[y], b0[y], b1[y], b2[y]
            for x in range(xa, xb):
                dx, e = x - u, row[x]
                inv = 1 / (1 - e)
                was = t[x] * inv
                g = was * e
                k0 += g * h0[x]
                k1 += g * h1[x]
                k2 += g * h2[x]
                da = (was * (r0 * h0[x] + r1 * h1[x] + r2 * h2[x]) - (l0[x] * h0[x] + l1[x] * h1[x] + l2[x] * h2[x]) * inv) * e
                l0[x] += g * r0
                l1[x] += g * r1
                l2[x] += g * r2
                t[x] = was
                ga += da
                gx += da * dx
                gy += da * dy
                xx += da * dx * dx
                xy += da * dx * dy
                yy += da * dy * dy
        z = grad[entry[q]]
        z[0], z[1], z[2], z[3], z[4], z[5], z[6], z[7], z[8] = k0, k1, k2, ga, gx, gy, xx, xy, yy
    return loss


@nb.njit(parallel=True, cache=True, fastmath=True)
def _draw(w, h, start, entry, splat, p, op, rgb, photo, out, grad, mode, sharpness):
    nx, ny = (w + T - 1) // T, (h + T - 1) // T
    loss = 0.0
    for c in nb.prange(nx * ny):
        a, b = c % nx, c // nx
        s, e = start[c], start[c + 1]
        alpha = np.empty((max(1, e - s), T, T), F)
        loss += _tile(a * T, b * T, min(w, a * T + T), min(h, b * T + T), entry[s:e], splat[s:e], p, op, rgb, photo, out, grad,
                      alpha, mode, sharpness)
    return loss


@nb.njit(parallel=True, cache=True, fastmath=True)
def _learn(order, first, grad, p, m, w2c, k, xyz, logs, quat, logit, rgb, op, m1, m2, count, rate, beta1, beta2, start_up,
           top_size, frozen):
    """Adam step for the splats that were on the screen."""
    r = w2c[:, :3]
    for q in nb.prange(len(order)):
        i = order[q]
        if frozen[i]:
            continue
        s = np.zeros(9, F)
        for e in range(first[q], first[q + 1]):
            for j in range(9):
                s[j] += grad[e, j]
        g = np.zeros(13, F)                                            # colour 3, opacity 1, position 3, size 3, turn 3
        g[0], g[1], g[2] = s[0], s[1], s[2]
        g[3] = s[3] * (1 - op[i])
        a, b, c = p[i, 2], p[i, 3], p[i, 4]
        du, dv = a * s[4] + b * s[5], b * s[4] + c * s[5]
        d = r[2, 0] * xyz[i, 0] + r[2, 1] * xyz[i, 1] + r[2, 2] * xyz[i, 2] + w2c[2, 3]
        qx, qy = (p[i, 0] - k[2]) / k[0], (p[i, 1] - k[3]) / k[1]
        # covariance: G = 1/2 S^-1 X S^-1, with X the weighted spread of the differences
        x0, x1, x2, x3 = a * s[6] + b * s[7], a * s[7] + b * s[8], b * s[6] + c * s[7], b * s[7] + c * s[8]
        g00, g01, g11 = F(0.5) * (x0 * a + x1 * b), F(0.5) * (x0 * b + x1 * c), F(0.5) * (x2 * b + x3 * c)
        n0, n1 = np.zeros(3, F), np.zeros(3, F)
        for j in range(3):
            n0[j] = 2 * (g00 * m[i, j] + g01 * m[i, 3 + j])
            n1[j] = 2 * (g01 * m[i, j] + g11 * m[i, 3 + j])
            g[7 + j] = n0[j] * m[i, j] + n1[j] * m[i, 3 + j]
        cx, cy = du * k[0] / d, dv * k[1] / d
        cz = -(cx * qx + cy * qy) - (g[7] + g[8] + g[9]) / d           # further away also means smaller on the screen
        for j in range(3):
            g[4 + j] = r[0, j] * cx + r[1, j] * cy + r[2, j] * cz
        # turn about the splat's own axes: M = A S, dA = A [w]x
        for j in range(3):
            a1, a2 = (j + 1) % 3, (j + 2) % 3
            s1, s2 = np.exp(logs[i, a1]), np.exp(logs[i, a2])
            # rotating about axis j sends axis a1 to a2 and a2 to -a1
            g[10 + j] = (n0[a1] * m[i, a2] + n1[a1] * m[i, 3 + a2]) * s1 / s2 - (n0[a2] * m[i, a1] + n1[a2] * m[i, 3 + a1]) * s2 / s1
        count[i] += 1
        late = min(count[i], len(start_up) - 1)
        f1, f2 = start_up[late, 0], start_up[late, 1]
        step = np.zeros(13, F)
        for j in range(13):
            if not np.isfinite(g[j]):
                g[j] = 0
            m1[i, j] = beta1 * m1[i, j] + (1 - beta1) * g[j]
            m2[i, j] = beta2 * m2[i, j] + (1 - beta2) * g[j] * g[j]
            step[j] = rate[j] * (m1[i, j] / f1) / (np.sqrt(m2[i, j] / f2) + F(1e-12))
        for j in range(3):
            rgb[i, j] = min(F(1.05), max(F(-0.05), rgb[i, j] - step[j]))
            xyz[i, j] -= step[4 + j]
            logs[i, j] = min(top_size, max(F(-7.0), logs[i, j] - step[7 + j]))
        logit[i] = min(F(5.0), max(F(-6.0), logit[i] - step[3]))
        op[i] = 1 / (1 + np.exp(-logit[i]))
        # quaternion times small turn in the splat's own frame
        hx, hy, hz = -step[10] / 2, -step[11] / 2, -step[12] / 2
        x, y, z, w = quat[i, 0], quat[i, 1], quat[i, 2], quat[i, 3]
        nx_, ny_, nz_, nw = x + w * hx + y * hz - z * hy, y + w * hy + z * hx - x * hz, z + w * hz + x * hy - y * hx, w - x * hx - y * hy - z * hz
        size = np.sqrt(nx_ * nx_ + ny_ * ny_ + nz_ * nz_ + nw * nw)
        quat[i, 0], quat[i, 1], quat[i, 2], quat[i, 3] = nx_ / size, ny_ / size, nz_ / size, nw / size


def _matrices(q: np.ndarray) -> np.ndarray:
    from scipy.spatial.transform import Rotation
    return Rotation.from_quat(q).as_matrix().astype(F)


class Painter:
    """Splats that can be drawn and adjusted. rgb and photos from 0 to 1; camera frame x right, y down, z forward."""

    def __init__(self, splats: Dict[str, np.ndarray], frozen: Optional[np.ndarray] = None, soft: float = 0.1) -> None:
        a = lambda v: np.ascontiguousarray(v, F).copy()
        self.xyz, self.logs, self.quat, self.rgb = a(splats["xyz"]), a(np.log(splats["size"])), a(splats["quat"]), a(splats["rgb"])
        self.op = a(np.clip(splats["alpha"], 0.01, 0.99))
        self.logit = np.log(self.op / (1 - self.op)).astype(F)
        n = len(self.xyz)
        self.frozen = np.zeros(n, bool) if frozen is None else frozen.copy()
        self.soft = F(soft)                                            # least size of a splat on the screen (pixels squared)
        self.m1, self.m2, self.count = np.zeros((n, 13), F), np.zeros((n, 13), F), np.zeros(n, np.int32)
        self.start_up = np.stack([1 - b ** np.arange(4000.0) for b in (0.9, 0.99)], 1).clip(1e-3).astype(F)            # Adam

    def _view(self, w2c: np.ndarray, k: Sequence[float]):
        n, w, h = len(self.xyz), int(k[4]), int(k[5])
        p, m, key = np.empty((n, 7), F), np.empty((n, 6), F), np.empty(n, np.uint16)
        w2c, k4 = np.ascontiguousarray(w2c, F), np.array(k[:4], F)
        _project(self.xyz, self.logs, self.quat, w2c, k4, w, h, self.soft, p, m, key)
        order = _order(key)
        return (w, h, w2c, k4, p, m, order, *_bins(order, p, w, h))

    def draw(self, w2c: np.ndarray, k: Sequence[float]) -> np.ndarray:
        """Picture (h, w, 4): red, green, blue, coverage."""
        w, h, _, _, p, _, _, _, start, entry, splat = self._view(w2c, k)
        out = np.zeros((h, w, 4), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, out, out, np.zeros((1, 9), F), 0, F(0))
        return out

    def step(self, photo: np.ndarray, w2c: np.ndarray, k: Sequence[float], rate: np.ndarray, top_size: float = -2.3,
             sharpness: float = 0.5) -> float:
        """One adjustment towards one photo. Returns the mean difference."""
        w, h, w2c, k4, p, m, order, first, start, entry, splat = self._view(w2c, k)
        grad = np.zeros((len(entry), 9), F)
        loss = _draw(w, h, start, entry, splat, p, self.op, self.rgb, np.ascontiguousarray(photo, F), np.zeros((1, 1, 4), F),
                     grad, 1, F(sharpness))
        _learn(order, first, grad, p, m, w2c, k4, self.xyz, self.logs, self.quat, self.logit, self.rgb, self.op, self.m1, self.m2,
               self.count, rate, F(0.9), F(0.99), self.start_up, F(top_size), self.frozen)
        return loss / (3 * w * h)

    def measure(self, photo: np.ndarray, w2c: np.ndarray, k: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
        """Which splats show in a photo, and for each: sum of difference, contrast and share. photo has contrast as 4th channel."""
        w, h, _, _, p, _, order, first, start, entry, splat = self._view(w2c, k)
        grad = np.zeros((len(entry), 9), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, np.ascontiguousarray(photo, F), np.zeros((1, 1, 4), F), grad, 2, F(0))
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
        for name, new in (("xyz", np.concatenate(extra).astype(F)), ("logs", np.tile(logs, (3, 1))), ("quat", self.quat[three]),
                          ("rgb", self.rgb[three]), ("op", self.op[three]), ("logit", self.logit[three]), ("frozen", self.frozen[three]),
                          ("m1", np.zeros((n, 13), F)), ("m2", np.zeros((n, 13), F)), ("count", np.zeros(n, np.int32))):
            setattr(self, name, np.concatenate([getattr(self, name), new]))

    def drop(self, gone: np.ndarray) -> None:
        for name in ("xyz", "logs", "quat", "rgb", "op", "logit", "frozen", "m1", "m2", "count"):
            setattr(self, name, getattr(self, name)[~gone])

    def splats(self, least: float = 0.06) -> Tuple[Dict[str, np.ndarray], np.ndarray]:
        """The result, without splats that have become invisible; and which ones were kept."""
        keep = (self.op > least) | self.frozen
        rgb = np.clip(self.rgb[keep], 0, 1).astype(float)
        return dict(xyz=self.xyz[keep].astype(float), alpha=self.op[keep].astype(float), rgb=rgb, f0=(rgb - 0.5) / 0.28209479,
                    size=np.exp(self.logs[keep]).astype(float), quat=self.quat[keep].astype(float)), keep


def rates(position: float = 1.0, all_: float = 1.0) -> np.ndarray:
    """Step sizes: colour, opacity (logit), position (m), size (log), turn (radians)."""
    return np.array([0.008] * 3 + [0.05] + [0.0008 * position] * 3 + [0.012] * 3 + [0.01] * 3, F) * F(all_)
