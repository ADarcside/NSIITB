"""
Namma Space: makes the picture clean and sharp. The splats of a measured scene are rendered into the photos and adjusted,
step by step, until both look the same: colour, opacity, position, size and direction of every splat (Gaussian splatting,
Kerbl et al. 2023). Usually this needs a graphics card. Here the start is already close, because surface, camera positions
and colours are known, so a few hundred steps on a normal processor are enough.

A hand that films turns, and that smears the photos. If the smear of a photo is known, the drawing is smeared in the same way
before the two are compared. So the splats learn what the room looks like, not what the smear looks like.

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
    2: for each splat the mean of the first two channels of photo where it shows; 3: as 1, but photo already holds the
    derivative of the difference by the drawn colours; 4: as 0, but the fourth channel says that the tile was drawn.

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
    if mode == 0 or mode == 4:
        for y in range(ht):
            for x in range(wd):
                j = y * T + x
                out[y0 + y, x0 + x, 0], out[y0 + y, x0 + x, 1], out[y0 + y, x0 + x, 2] = w[j + N], w[j + 2 * N], w[j + 3 * N]
                out[y0 + y, x0 + x, 3] = F(1) if mode == 4 else 1 - w[j]
        return loss
    d = np.zeros(N, F)
    for ch in range(3):
        gg = w[(4 + ch) * N:(5 + ch) * N]
        if mode > 1:
            for y in range(ht):
                for x in range(wd):
                    gg[y * T + x] = photo[y0 + y, x0 + x, ch] if mode == 3 or ch < 2 else F(1)
            continue
        for y in range(ht):
            for x in range(wd):
                j = y * T + x
                d[j] = w[j + (1 + ch) * N] - photo[y0 + y, x0 + x, ch]
                s = np.sqrt(d[j] * d[j] + F(4e-4))                       # soft absolute difference
                loss += s
                gg[j] += d[j] / s
        for y in range(ht):                                            # also the difference between neighbours: edges and texture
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
def _along(img, move, active, out):
    """Smear: every pixel of the tiles that are worked on becomes the mean of img along its line of motion. move: x and y in
    pixels for every screen tile. Beyond the drawn tiles img is 0. The same again leads differences back to where they came from."""
    h, w = img.shape[0], img.shape[1]
    nx, far = (w + T - 1) // T, 40
    a, b = img.reshape(-1), out.reshape(-1)
    for c in nb.prange(len(active)):
        if not active[c]:
            continue
        x0, y0 = c % nx * T, c // nx * T
        x1, y1 = min(w, x0 + T), min(h, y0 + T)
        out[y0:y1, x0:x1] = 0
        vx, vy = min(F(2 * far - 4), max(F(4 - 2 * far), move[c, 0])), min(F(2 * far - 4), max(F(4 - 2 * far), move[c, 1]))
        q = vx * vx + vy * vy                                          # reading between pixels blurs a little already: that much less
        q = np.sqrt(max(F(0), F(1) - F(2) / q)) if q > 0 else F(0)
        vx, vy = q * vx, q * vy
        n = 2 * int(np.ceil(max(abs(vx), abs(vy)))) + 1
        rx, ry = int(abs(vx) / 2) + 2, int(abs(vy) / 2) + 2
        part = np.zeros((2 * ry + 1, 2 * rx + 1), F)                   # how much each pixel around counts
        for s in range(n):
            t = (s + F(0.5)) / n - F(0.5)
            dx, dy = t * vx + rx, t * vy + ry
            q, r = int(dx), int(dy)
            e, f = dx - q, dy - r
            part[r, q] += (1 - e) * (1 - f) / n
            part[r, q + 1] += e * (1 - f) / n
            part[r + 1, q] += (1 - e) * f / n
            part[r + 1, q + 1] += e * f / n
        for r in range(2 * ry + 1):
            for q in range(2 * rx + 1):
                g, dx, dy = part[r, q], q - rx, r - ry
                if g < F(1e-3):
                    continue
                xa, xb = max(x0, -dx), min(x1, w - dx)
                for y in range(max(y0, -dy), min(y1, h - dy)):
                    i, j = 4 * (y * w + xa), 4 * ((y + dy) * w + xa + dx)
                    for z in range(4 * (xb - xa)):
                        b[i + z] += g * a[j + z]


@nb.njit(parallel=True, cache=True, fastmath=True, error_model="numpy")
def _blame(drawn, photo, active, sharpness, wish, loss):
    """The smeared drawing against the photo, as in _tile mode 1: the derivative for every pixel into wish, the mean difference
    of every tile into loss. The fourth channel of drawn: how much of a pixel's line of motion was drawn at all."""
    h, w = drawn.shape[0], drawn.shape[1]
    nx = (w + T - 1) // T
    for c in nb.prange(len(active)):
        if not active[c]:
            continue
        x0, y0 = c % nx * T, c // nx * T
        wd, ht = min(w, x0 + T) - x0, min(h, y0 + T) - y0
        d, total = np.zeros((T, T), F), 0.0
        wish[y0:y0 + ht, x0:x0 + wd] = 0
        for ch in range(3):
            for y in range(ht):
                for x in range(wd):
                    m = drawn[y0 + y, x0 + x, 3]
                    d[y, x] = drawn[y0 + y, x0 + x, ch] / m - photo[y0 + y, x0 + x, ch] if m > F(0.3) else F(0)
                    s = np.sqrt(d[y, x] * d[y, x] + F(4e-4))
                    total += s
                    wish[y0 + y, x0 + x, ch] += d[y, x] / s
            for y in range(ht):
                for x in range(wd - 1):
                    f = d[y, x + 1] - d[y, x]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    wish[y0 + y, x0 + x + 1, ch] += f
                    wish[y0 + y, x0 + x, ch] -= f
            for y in range(ht - 1):
                for x in range(wd):
                    f = d[y + 1, x] - d[y, x]
                    f = sharpness * f / np.sqrt(f * f + F(4e-4))
                    wish[y0 + y + 1, x0 + x, ch] += f
                    wish[y0 + y, x0 + x, ch] -= f
        loss[c] = total / (3 * wd * ht)


@nb.njit(parallel=True, cache=True)
def _touch(order, p, w, h, active):
    """Which of these splats reach a screen tile that is worked on."""
    nx, out = (w + T - 1) // T, np.zeros(len(order), np.bool_)
    for q in nb.prange(len(order)):
        i = order[q]
        a0, a1 = max(0, int(p[i, 0] - p[i, 5])) // T, min(w - 1, int(p[i, 0] + p[i, 5])) // T
        for b in range(max(0, int(p[i, 1] - p[i, 6])) // T, min(h - 1, int(p[i, 1] + p[i, 6])) // T + 1):
            for a in range(a0, a1 + 1):
                out[q] |= active[b * nx + a]
    return out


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
            if free[i] < 0 or first[q] == first[q + 1]:                # not on a tile that was worked on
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


class Painter:
    """Splats that can be drawn and adjusted. rgb and photos from 0 to 1; camera frame x right, y down, z forward."""

    PARTS = ("xyz", "logs", "quat", "rgb", "op", "logit", "free", "tag", "busy", "m1", "m2", "count")

    def __init__(self, splats: Dict[str, np.ndarray], free: Optional[np.ndarray] = None, soft: float = 0.1) -> None:
        """free: how much a splat may move, turn and grow: 1 fully, 0.1 on flat walls, -1 not at all, colour included."""
        a = lambda v: np.ascontiguousarray(v, F).copy()
        self.xyz, self.logs, self.quat, self.rgb = a(splats["xyz"]), a(np.log(splats["size"])), a(splats["quat"]), a(splats["rgb"])
        self.op = a(np.clip(splats["alpha"], 0.01, 0.99))
        self.logit = np.log(self.op / (1 - self.op)).astype(F)
        n = len(self.xyz)
        self.free = np.ones(n, F) if free is None else a(free)
        self.tag = np.zeros(n, np.int32)                               # number of the detail group it belongs to, 0 = none
        self.busy = np.ones(n, F)                                      # how much happens in the photos where it shows, 0 = plain
        self.soft = F(soft)                                            # least size of a splat on the screen (pixels squared)
        self.m1, self.m2, self.count = np.zeros((n, 13), F), np.zeros((n, 13), F), np.zeros(n, np.int32)
        self._p, self._m, self._seen, self._all = np.empty((0, 7), F), np.empty((0, 6), F), {}, np.empty(0, np.int32)
        self.start_up = np.stack([1 - b ** np.arange(4000.0) for b in (0.9, 0.99)], 1).clip(1e-3).astype(F)            # Adam

    def _view(self, w2c: np.ndarray, k: Sequence[float], name: Optional[int] = None, active: Optional[np.ndarray] = None,
              among: Optional[np.ndarray] = None):
        """name: a photo that comes back again and again; the splats that show in it, on the screen tiles in among, are remembered.
        active: the tiles that are worked on this time, some of those in among."""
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
                there = order if among is None else order[_touch(order, self._p, w, h, among)]
                self._seen[name] = (np.sort(there), 1)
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
             sharpness: float = 0.5, name: Optional[int] = None, active: Optional[np.ndarray] = None,
             among: Optional[np.ndarray] = None, smear: Optional[np.ndarray] = None) -> np.ndarray:
        """One adjustment towards one photo. active: only these screen tiles. smear: how far everything moved during the exposure,
        x and y in pixels for every screen tile. Returns the mean difference on each tile."""
        w, h, w2c, k4, p, m, order, first, start, entry, splat, active = self._view(w2c, k, name, active, among)
        grad, loss, photo = np.zeros((len(entry), 9), F), np.zeros(len(active), F), np.ascontiguousarray(photo, F)
        if smear is not None:
            photo, loss = self._wish(photo, w, h, start, entry, splat, p, active, smear, sharpness)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, photo, np.zeros((1, 1, 4), F), grad, 1 if smear is None else 3,
              F(sharpness), active, loss if smear is None else np.zeros(len(active), F))
        _learn(order, first, grad, p, m, w2c, k4, self.xyz, self.logs, self.quat, self.logit, self.rgb, self.op, self.m1, self.m2,
               self.count, rate, F(0.9), F(0.99), self.start_up, F(top_size), self.free)
        return loss

    def _wish(self, photo, w, h, start, entry, splat, p, active, smear, sharpness):
        """What a smeared photo asks for: draw, smear the drawing in the same way, compare, lead the differences back along the smear."""
        move, one = np.ascontiguousarray(smear, F), np.zeros((1, 9), F)
        drawn, seen, wish, loss = np.zeros((h, w, 4), F), np.zeros((h, w, 4), F), np.zeros((h, w, 4), F), np.zeros(len(active), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, drawn, drawn, one, 4, F(0), active, loss)
        _along(drawn, move, active, seen)
        _blame(seen, photo, active, F(sharpness), wish, loss)
        _along(wish, move, active, seen)
        return seen, loss

    def seen_as(self, w2c: np.ndarray, k: Sequence[float], smear: Optional[np.ndarray] = None,
                active: Optional[np.ndarray] = None) -> np.ndarray:
        """The picture (h, w, 4) as a photo with this smear would show it; tiles that are not drawn stay 0."""
        w, h, _, _, p, _, _, _, start, entry, splat, active = self._view(w2c, k, None, active)
        out = np.zeros((h, w, 4), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, out, out, np.zeros((1, 9), F), 4, F(0), active, np.zeros(len(active), F))
        return out if smear is None else self.smeared(out, smear, active)

    @staticmethod
    def smeared(drawn: np.ndarray, smear: Optional[np.ndarray], active: np.ndarray) -> np.ndarray:
        """A picture made by seen_as, as if everything had moved during the exposure."""
        if smear is None:
            return drawn
        out = np.zeros_like(drawn)
        _along(drawn, np.ascontiguousarray(smear, F), active, out)
        return out / np.maximum(out[..., 3:], F(1e-3))

    def measure(self, values: np.ndarray, w2c: np.ndarray, k: Sequence[float], active: Optional[np.ndarray] = None
                ) -> Tuple[np.ndarray, np.ndarray]:
        """Which splats show in a photo, and for each: the sum of both values (h, w, 2) over the pixels where it shows, and its share."""
        w, h, _, _, p, _, order, first, start, entry, splat, active = self._view(w2c, k, None, active)
        grad = np.zeros((len(entry), 9), F)
        _draw(w, h, start, entry, splat, p, self.op, self.rgb, np.ascontiguousarray(values, F), np.zeros((1, 1, 4), F), grad, 2, F(0),
              active, np.zeros(len(active), F))
        return order, np.add.reduceat(grad[:, :3], np.minimum(first[:-1], max(0, len(grad) - 1))) * (np.diff(first) > 0)[:, None]

    def add(self, xyz: np.ndarray, rgb: np.ndarray, size: np.ndarray, tag: np.ndarray, op: float = 0.6) -> None:
        """New round splats, free to become what the photos need."""
        n = len(xyz)
        self._append(dict(xyz=xyz, logs=np.repeat(np.log(size)[:, None], 3, 1), quat=np.tile([0.0, 0, 0, 1], (n, 1)), rgb=rgb,
                          op=np.full(n, op), logit=np.full(n, np.log(op / (1 - op))), free=np.ones(n), tag=tag), n)

    def _append(self, new: Dict[str, np.ndarray], n: int) -> None:
        new.update(m1=np.zeros((n, 13)), m2=np.zeros((n, 13)), count=np.zeros(n), busy=np.ones(n))
        for name in self.PARTS:
            old = getattr(self, name)
            setattr(self, name, np.concatenate([old, new[name].astype(old.dtype)]))

    def halve(self, rows: np.ndarray) -> None:
        """Cuts these splats in two across their longest side. The halves come at the end, first all of one side, then the other."""
        i, long_ = np.arange(len(rows)), self.logs[rows].argmax(1)
        q = self.quat[rows]
        side = np.stack(_matrix.py_func(q[:, 0], q[:, 1], q[:, 2], q[:, 3]), 1).reshape(-1, 3, 3)[i, :, long_] * np.exp(self.logs[rows, long_])[:, None]
        part = {name: np.concatenate([getattr(self, name)[rows]] * 2) for name in self.PARTS}
        part["xyz"] = np.concatenate([part["xyz"][:len(rows)] - 0.4 * side, part["xyz"][:len(rows)] + 0.4 * side]).astype(F)
        part["logs"][np.arange(2 * len(rows)), np.tile(long_, 2)] += np.log(F(0.6))
        part["m1"][:], part["m2"][:], part["count"][:] = 0, 0, 0
        self.drop(np.isin(np.arange(len(self.xyz)), rows))
        for name in self.PARTS:
            setattr(self, name, np.concatenate([getattr(self, name), part[name]]))

    def drop(self, gone: np.ndarray) -> None:
        for name in self.PARTS:
            setattr(self, name, getattr(self, name)[~gone])

    def splats(self, least: float = 0.06) -> Tuple[Dict[str, np.ndarray], np.ndarray]:
        """The result, without splats that have become invisible; and which ones were kept."""
        keep = (self.op > least) | (self.free < 0)
        rgb = np.clip(self.rgb[keep], 0, 1).astype(float)
        return dict(xyz=self.xyz[keep].astype(float), alpha=self.op[keep].astype(float), rgb=rgb, f0=(rgb - 0.5) / 0.28209479,
                    size=np.exp(self.logs[keep]).astype(float), quat=self.quat[keep].astype(float)), keep


def rates(position: float = 1.0, all_: float = 1.0) -> np.ndarray:
    """Step sizes: colour, opacity (logit), position (m), size (log), turn (radians)."""
    return np.array([0.008] * 3 + [0.05] + [0.0008 * position] * 3 + [0.012] * 3 + [0.01] * 3, F) * F(all_)
