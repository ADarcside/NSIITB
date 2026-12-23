"""
Namma Space: the live map. A room fills in on a 3D grid while a phone or a drone films it.

Every depth picture, with the camera's position, is added to a truncated signed distance field (TSDF): each small cube
(voxel) keeps the average distance to the nearest surface. That gives free space, surfaces and unknown space at once,
smooths out depth noise, and needs no size in advance, because cubes are stored in blocks that are added when seen.
pipeline/live/page/capture/livemap.js is the same map for the phone; tests/live checks that both give the same result.

World: metres, +Y up. Camera: looks along -Z, +Y up. Pose: camera to world, 4x4. Depth: metres along the camera axis.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np

B = 16                                    # voxels per block side
SPAN = (192, 48, 192)                     # blocks that can exist around the start (x, y, z)
MAX_WEIGHT = 40.0                         # keeps the map able to follow changes
MIN_WEIGHT = 0.6                          # below this a voxel counts as unknown


class Surface(NamedTuple):
    xyz: np.ndarray                       # points on surfaces (m)
    normal: np.ndarray                    # pointing into free space
    rgb: np.ndarray                       # 0 to 255
    views: np.ndarray                     # bit per direction it was seen from
    weight: np.ndarray
    axis: np.ndarray                      # 0 x, 1 y, 2 z: the axis the surface faces most

    def sides(self, voxel: float) -> Tuple[np.ndarray, np.ndarray]:
        """Every point stands for a small tile. Its two sides, so long that the tiles fit together without gaps."""
        n, a = self.normal.astype(float), self.axis.astype(int)
        rows = np.arange(len(n))
        b, c = (a + 1) % 3, (a + 2) % 3
        u, v = np.zeros_like(n), np.zeros_like(n)
        u[rows, b] = v[rows, c] = voxel
        u[rows, a] = np.clip(-voxel * n[rows, b] / n[rows, a], -1.1 * voxel, 1.1 * voxel)
        v[rows, a] = np.clip(-voxel * n[rows, c] / n[rows, a], -1.1 * voxel, 1.1 * voxel)
        return u, v

    def scattered(self, voxel: float) -> np.ndarray:
        """One point anywhere on each tile. The points themselves stand in rows, which look like walls along the axes of the map."""
        u, v = self.sides(voxel)
        r = np.random.default_rng(0).uniform(-0.5, 0.5, (2, len(u), 1))
        return self.xyz + r[0] * u + r[1] * v


@nb.njit(cache=True, fastmath=True)
def _judge(z: np.ndarray, fx: float, fy: float, cx: float, cy: float, near: float, far: float, exact: bool):
    """Per pixel: trust (0 = do not use) and how squarely the camera looks at the surface (cosine)."""
    h, w = z.shape
    trust = np.zeros((h, w), np.float32)
    square = np.ones((h, w), np.float32)
    s = 2
    for r in range(h):
        for c in range(w):
            d = z[r, c]
            if not (near < d < far):
                continue
            # phone depth gets worse with the square of the distance; while filming, far walls still have to count soon
            close = (0.037 / (0.01 + 0.012 * d * d)) ** 2 if exact else min(1.0, (1.5 / d) ** 2)
            r0, r1, c0, c1 = max(r - s, 0), min(r + s, h - 1), max(c - s, 0), min(c + s, w - 1)
            a, b, e, f = z[r, c0], z[r, c1], z[r0, c], z[r1, c]
            if a <= 0 or b <= 0 or e <= 0 or f <= 0:
                trust[r, c] = 0.3 * close
                square[r, c] = 0.5
                continue
            # two edge directions of the surface at this pixel, camera frame (x right, y down, z forward)
            ux, uy, uz = ((c1 + 0.5 - cx) * b - (c0 + 0.5 - cx) * a) / fx, (r + 0.5 - cy) * (b - a) / fy, b - a
            vx, vy, vz = (c + 0.5 - cx) * (f - e) / fx, ((r1 + 0.5 - cy) * f - (r0 + 0.5 - cy) * e) / fy, f - e
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            x, y = (c + 0.5 - cx) / fx, (r + 0.5 - cy) / fy
            cos = abs(nx * x + ny * y + nz) / (np.sqrt(nx * nx + ny * ny + nz * nz) * np.sqrt(x * x + y * y + 1) + 1e-12)
            if cos < 0.12:                                             # a depth step or a surface seen edge-on
                continue
            square[r, c] = cos
            trust[r, c] = min(1.0, 2.5 * cos) * close
    return trust, square


@nb.njit(cache=True, fastmath=True)
def _touch(z, trust, pose, fx, fy, cx, cy, voxel, trunc, table, stride):
    """Blocks that the seen rays pass through and that do not exist yet."""
    out = []
    side = B * voxel
    ox, oy, oz = pose[0, 3], pose[1, 3], pose[2, 3]
    nx, ny, nz = table.shape
    for r in range(stride // 2, z.shape[0], stride):
        for c in range(stride // 2, z.shape[1], stride):
            if trust[r, c] <= 0:
                continue
            x, y = (c + 0.5 - cx) / fx, -(r + 0.5 - cy) / fy
            dx = pose[0, 0] * x + pose[0, 1] * y - pose[0, 2]
            dy = pose[1, 0] * x + pose[1, 1] * y - pose[1, 2]
            dz = pose[2, 0] * x + pose[2, 1] * y - pose[2, 2]
            end = z[r, c] + trunc
            step = 0.35 * side / np.sqrt(dx * dx + dy * dy + dz * dz)
            t = 0.0
            while True:
                i = int(np.floor((ox + t * dx) / side)) + nx // 2
                j = int(np.floor((oy + t * dy) / side)) + ny // 2
                k = int(np.floor((oz + t * dz) / side)) + nz // 2
                if 0 <= i < nx and 0 <= j < ny and 0 <= k < nz and table[i, j, k] == -1:
                    table[i, j, k] = -2
                    out.append((i, j, k))
                if t >= end:
                    break
                t = min(t + step, end)
    return out


@nb.njit(parallel=True, cache=True, fastmath=True)
def _fuse(blocks, tsdf, weight, rgb, seen_w, views, z, trust, square, img, pose, kd, k, voxel, trunc, far, bins):
    """Adds one depth picture (and its photo) to every block in view."""
    fx, fy, cx, cy = kd[0], kd[1], kd[2], kd[3]
    gx, gy, hx, hy = k[0], k[1], k[2], k[3]
    h, w = z.shape
    ih, iw = img.shape[0], img.shape[1]
    r00, r10, r20 = pose[0, 0], pose[1, 0], pose[2, 0]
    r01, r11, r21 = pose[0, 1], pose[1, 1], pose[2, 1]
    r02, r12, r22 = pose[0, 2], pose[1, 2], pose[2, 2]
    ox, oy, oz = pose[0, 3], pose[1, 3], pose[2, 3]
    side, ball = B * voxel, 0.87 * B * voxel
    nx, ny, nz = SPAN
    slope = np.sqrt(1 + max((cx / fx), (w - cx) / fx) ** 2), np.sqrt(1 + max((cy / fy), (h - cy) / fy) ** 2)
    for b in nb.prange(len(blocks)):
        bx = (blocks[b, 0] - nx // 2) * side
        by = (blocks[b, 1] - ny // 2) * side
        bz = (blocks[b, 2] - nz // 2) * side
        # skip blocks outside the picture
        mx, my, mz = bx + side / 2 - ox, by + side / 2 - oy, bz + side / 2 - oz
        px, py, pz = r00 * mx + r10 * my + r20 * mz, r01 * mx + r11 * my + r21 * mz, -(r02 * mx + r12 * my + r22 * mz)
        if pz < -ball or pz > far + trunc + ball:
            continue
        if (px * fx > (w - cx) * pz + ball * fx * slope[0] or -px * fx > cx * pz + ball * fx * slope[0]
                or -py * fy > (h - cy) * pz + ball * fy * slope[1] or py * fy > cy * pz + ball * fy * slope[1]):
            continue
        for iy in range(B):
            wy = by + (iy + 0.5) * voxel - oy
            for iz in range(B):
                wz = bz + (iz + 0.5) * voxel - oz
                for ix in range(B):
                    wx = bx + (ix + 0.5) * voxel - ox
                    d = -(r02 * wx + r12 * wy + r22 * wz)
                    if d < 0.05:
                        continue
                    x = (r00 * wx + r10 * wy + r20 * wz) / d
                    y = -(r01 * wx + r11 * wy + r21 * wz) / d
                    c, r = int(np.floor(x * fx + cx)), int(np.floor(y * fy + cy))
                    if c < 0 or r < 0 or c >= w or r >= h:
                        continue
                    t = trust[r, c]
                    if t <= 0:
                        continue
                    sdf = (z[r, c] - d) * square[r, c]
                    if sdf < -trunc:
                        continue
                    v = min(1.0, sdf / trunc)
                    n = (iy * B + iz) * B + ix
                    old = weight[b, n]
                    tsdf[b, n] = (tsdf[b, n] * old + v * t) / (old + t)
                    weight[b, n] = min(MAX_WEIGHT, old + t)
                    if ih == 0 or abs(sdf) > trunc * 0.6:
                        continue
                    if d < 3.5:
                        turn = np.arctan2(-wz, -wx) / (2 * np.pi) + 0.5
                        views[b, n] |= np.uint16(1) << np.uint16(min(bins - 1, int(turn * bins)))
                    if ih > 1:
                        c, r = int(np.floor(x * gx + hx)), int(np.floor(y * gy + hy))
                        if 0 <= c < iw and 0 <= r < ih:
                            t *= t
                            old = seen_w[b, n]
                            for q in range(3):
                                rgb[b, n, q] = np.uint8((rgb[b, n, q] * old + img[r, c, q] * t) / (old + t) + 0.5)
                            seen_w[b, n] = min(8.0, old + t)


@nb.njit(cache=True, inline="always")
def _at(table, i, j, k):
    """Block number and place inside it for a voxel index, or -1."""
    nx, ny, nz = table.shape
    bi, bj, bk = (i >> 4) + nx // 2, (j >> 4) + ny // 2, (k >> 4) + nz // 2
    if not (0 <= bi < nx and 0 <= bj < ny and 0 <= bk < nz):
        return -1, 0
    return table[bi, bj, bk], (((j & 15) << 4) + (k & 15)) * 16 + (i & 15)


@nb.njit(cache=True, fastmath=True)
def _slope(table, tsdf, weight, i, j, k, v, least, g):
    """Direction in which the distance grows, from the six neighbours. False if a side is unknown."""
    for a in range(3):
        di, dj, dk = int(a == 0), int(a == 1), int(a == 2)
        p, pn = _at(table, i + di, j + dj, k + dk)
        m, mn = _at(table, i - di, j - dj, k - dk)
        hp, hm = p >= 0 and weight[p, pn] >= least, m >= 0 and weight[m, mn] >= least
        if hp and hm:
            g[a] = (tsdf[p, pn] - tsdf[m, mn]) / 2
        elif hp:
            g[a] = tsdf[p, pn] - v
        elif hm:
            g[a] = v - tsdf[m, mn]
        else:
            return False
    return True


@nb.njit(cache=True, fastmath=True)
def _surface(blocks, table, tsdf, weight, voxel, least):
    """Where the distance changes sign between two neighbours lies a surface. One point per column of voxels, taken
    along the axis that the surface faces most, so that neighbouring points make a gap-free sheet of square tiles."""
    pts, at, count = np.empty((1 << 16, 6), np.float32), np.empty((1 << 16, 3), np.int64), 0
    nx, ny, nz = SPAN
    g, q = np.zeros(3), np.zeros(3)
    for b in range(len(blocks)):
        i0, j0, k0 = (blocks[b, 0] - nx // 2) * B, (blocks[b, 1] - ny // 2) * B, (blocks[b, 2] - nz // 2) * B
        for n in range(B * B * B):
            v = tsdf[b, n]
            if weight[b, n] < least or abs(v) > 0.98:
                continue
            i, k, j = i0 + n % B, k0 + (n // B) % B, j0 + n // (B * B)
            for a in range(3):
                di, dj, dk = int(a == 0), int(a == 1), int(a == 2)
                p, pn = _at(table, i + di, j + dj, k + dk)
                if p < 0 or weight[p, pn] < least:
                    continue
                u = tsdf[p, pn]
                if (v >= 0) == (u >= 0) or abs(u) > 0.98:
                    continue
                if not (_slope(table, tsdf, weight, i, j, k, v, least * 0.5, g)
                        and _slope(table, tsdf, weight, i + di, j + dj, k + dk, u, least * 0.5, q)):
                    continue
                t = v / (v - u)
                s0, s1, s2 = g[0] * (1 - t) + q[0] * t, g[1] * (1 - t) + q[1] * t, g[2] * (1 - t) + q[2] * t
                size = np.sqrt(s0 * s0 + s1 * s1 + s2 * s2)
                if size < 0.05 or abs(s0 if a == 0 else s1 if a == 1 else s2) < 0.92 * max(abs(s0), abs(s1), abs(s2)):
                    continue
                if count == len(pts):
                    more, more_at = np.empty((2 * count, 6), np.float32), np.empty((2 * count, 3), np.int64)
                    more[:count], more_at[:count] = pts, at
                    pts, at = more, more_at
                pts[count, 0], pts[count, 1] = (i + 0.5 + t * di) * voxel, (j + 0.5 + t * dj) * voxel
                pts[count, 2], pts[count, 3] = (k + 0.5 + t * dk) * voxel, s0 / size
                pts[count, 4], pts[count, 5] = s1 / size, s2 / size
                at[count, 0], at[count, 1], at[count, 2] = (b if t < 0.5 else p), (n if t < 0.5 else pn), a
                count += 1
    return pts[:count], at[:count]


class LiveMap:
    """Grows with every picture. voxel 0.05 m while filming, finer when the scene is made."""

    def __init__(self, voxel: float = 0.05, trunc: Optional[float] = None, near: float = 0.25, far: float = 5.0,
                 view_bins: int = 12, colour: bool = True, exact: bool = False) -> None:
        self.voxel, self.trunc, self.near, self.far = voxel, trunc or 3 * voxel, near, far
        self.bins, self.colour, self.exact = view_bins, colour, exact         # the scene builder: no colour, exact
        self.table = np.full(SPAN, -1, np.int32)
        self.n = 0
        self._grow(64)

    def _grow(self, room: int) -> None:
        colour = self.colour

        def bigger(name: str, shape: Tuple[int, ...], dtype: type) -> None:
            new = np.zeros((room if colour or name in ("blocks", "tsdf", "weight") else 1, *shape), dtype)
            if self.n and len(new) > 1:
                new[:self.n] = getattr(self, name)[:self.n]
            setattr(self, name, new)
        cells = B ** 3
        bigger("blocks", (3,), np.int32)
        bigger("tsdf", (cells,), np.float32)
        bigger("weight", (cells,), np.float32)
        bigger("rgb", (cells, 3), np.uint8)
        bigger("seen_w", (cells,), np.float32)
        bigger("views", (cells,), np.uint16)

    def add(self, depth: Optional[np.ndarray], pose: np.ndarray, kd: Sequence[float], rgb: Optional[np.ndarray] = None,
            k: Optional[Sequence[float]] = None) -> None:
        """depth (h, w) metres, 0 unknown; pose 4x4 camera to world; kd and k: fx, fy, cx, cy of depth and photo."""
        if depth is None:                                              # a file that cannot be read
            return
        z = cv2.medianBlur(depth.astype(np.float32), 3)
        z[depth <= 0] = 0
        pose = np.ascontiguousarray(pose, np.float64)
        kd4 = np.array(kd[:4], np.float64)
        trust, square = _judge(z, *kd4, self.near, self.far, self.exact)
        stride = max(1, min(z.shape) // 40)
        new = _touch(z, trust, pose, *kd4, self.voxel, self.trunc, self.table, stride)
        if new:
            while self.n + len(new) > len(self.blocks):
                self._grow(2 * len(self.blocks))
            for i, block in enumerate(new):
                self.table[block] = self.n + i
            self.blocks[self.n:self.n + len(new)] = new
            self.n += len(new)
        img = np.zeros((0 if not self.colour else 1, 1, 3), np.uint8) if rgb is None or not self.colour else rgb
        k4 = np.array(k[:4] if k is not None else (1, 1, 0, 0), np.float64)
        n = self.n
        _fuse(self.blocks[:n], self.tsdf[:n], self.weight[:n], self.rgb[:n], self.seen_w[:n], self.views[:n], z, trust,
              square, img, pose, kd4, k4, self.voxel, self.trunc, self.far, self.bins)

    def surface(self, least: float = MIN_WEIGHT) -> Surface:
        n = self.n
        pts, at = _surface(self.blocks[:n], self.table, self.tsdf[:n], self.weight[:n], self.voxel, least)
        i, j = at[:, 0], at[:, 1]
        if not self.colour:
            i, j = i * 0, j * 0
        return Surface(pts[:, :3], pts[:, 3:], self.rgb[i, j], self.views[i, j], self.weight[at[:, 0], at[:, 1]],
                       at[:, 2].astype(np.int8))
