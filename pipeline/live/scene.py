"""
Namma Space: from a finished recording to a walkable scene, without a GPU: first version in about a minute, then a better picture.

    python -m pipeline.live.scene <capture folder> --site ../namma-space [--name "K-720"] [--size 6.21 3.93 2.82]

  1. all depth pictures are fused into one clean surface (pipeline/live/livemap.py)
  2. floor and walls are found; the room is levelled and, if its size is known, scaled to it (pipeline/scan.py)
  3. walls, floor and ceiling that are nearly flat are made flat
  4. what no picture shows is closed with grey tiles that carry orange stripes and the words NOT SEEN
  5. everything else gets its colours from the best photos (pipeline/live/paint.py)
  6. floor map, height layers, names and manifest are written; parts of the floor that were never seen are not walkable
  7. the picture is made clean and sharp, small things last (pipeline/live/polish.py and details.py)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from pipeline import scan as sc
from pipeline.live import details, names, paint
from pipeline.live.align import align, join_parts
from pipeline.live.livemap import B, SPAN, LiveMap
from pipeline.live.polish import Painter
from pipeline.live.session import CaptureError, Frame, Session

DARK = 100.0                              # a room whose bright parts are darker than this (0 to 255) is made brighter
PLAIN = np.array([176, 180, 184])         # colour of made-up walls
STRIPE = np.array([232, 140, 40])
Log = Callable[[str], None]


class Shape(NamedTuple):
    """Tiles of the surface in the room frame."""
    xyz: np.ndarray
    normal: np.ndarray
    ua: np.ndarray                        # edge vectors of the tile
    va: np.ndarray


def fuse(session: Session, voxel: float, far: float = 5.0) -> LiveMap:
    m = LiveMap(voxel, far=far, colour=False, exact=True)
    for f in session.with_depth():
        d = f.read_depth()
        if d is not None:
            m.add(d, f.pose, f.kd)
    if m.n == 0:
        raise CaptureError("No depth pictures could be used, so nothing was measured")
    return m


def tiles(m: LiveMap, fit: sc.Fit, least: float) -> Shape:
    """Surface points of the map as tiles that fit together without gaps, moved into the room frame."""
    s = m.surface(least)
    ua, va = s.sides(m.voxel)
    r = fit.matrix[:3, :3]
    return Shape(s.xyz @ r.T + fit.matrix[:3, 3], s.normal @ (r / fit.scale).T, ua @ r.T, va @ r.T)


def without_crumbs(shape: Shape, voxel: float, least: float = 0.07) -> Shape:
    """Small pieces of surface that hang in the air and touch nothing are faults of the depth pictures. least: square metres."""
    from scipy.ndimage import label
    cell = max(0.05, 1.5 * voxel)
    at = np.floor(shape.xyz / cell).astype(int)
    at -= at.min(0)
    grid = np.zeros(at.max(0) + 1, bool)
    grid[tuple(at.T)] = True
    part = label(grid, np.ones((3, 3, 3)))[0][tuple(at.T)]
    keep = np.bincount(part)[part] * voxel ** 2 >= least
    return Shape(*(v[keep] for v in shape))


def room_view(pose: np.ndarray, fit: sc.Fit) -> np.ndarray:
    """World to camera of a picture, in the frame of the room."""
    p = np.eye(4)
    p[:3, :3], p[:3, 3] = fit.matrix[:3, :3] / fit.scale @ pose[:3, :3], fit.matrix[:3, :3] @ pose[:3, 3] + fit.matrix[:3, 3]
    return paint.to_view(p)


def ghosts(points: np.ndarray, session: Session, fit: sc.Fit, most: int = 200, share: float = 0.2) -> np.ndarray:
    """True for points where no surface can be: the depth pictures see one at the outline of a thing, but others look right past it."""
    frames = list(session.with_depth())
    got = [(f, f.read_depth()) for f in frames[::-(-len(frames) // most) or 1]]
    got = [(f, d) for f, d in got if d is not None and d.shape == got[0][1].shape]
    past, there = paint.look_past(points, np.array([room_view(f.pose, fit) for f, _ in got]), np.array([f.kd for f, _ in got], float),
                                  np.stack([d for _, d in got]) * np.float32(fit.scale))
    return past > share * (past + there)


def flatten(shape: Shape, room: Sequence[float], reach: float = 0.10, wide: float = 0.03, cell: float = 0.025) -> Tuple[Shape, np.ndarray]:
    """Tiles close to a wall, the floor or the ceiling become one calm surface. It follows what was measured there: real walls are
    seldom exactly straight, and a poster that hangs a few centimetres off its place looks double as soon as one walks.
    wide: over how many metres it is smoothed. Also returns which plane each tile is on."""
    from scipy.ndimage import gaussian_filter, map_coordinates
    xyz, normal, ua, va = (np.array(v) for v in shape)
    on = np.full(len(xyz), -1)
    for p, (axis, at, side) in enumerate(planes(room)):
        near = (np.abs(xyz[:, axis] - at) < (1.5 * reach if p == 1 else reach)) & (normal[:, axis] * side > 0.75) & (on < 0)
        if not near.any():
            continue
        on[near] = p
        b, c = [k for k in range(3) if k != axis]
        q = xyz[near][:, [b, c]] / cell
        q -= q.min(0) - 3
        i, dims, off, trust = tuple(np.rint(q).astype(int).T), np.ceil(q.max(0)).astype(int) + 4, xyz[near, axis] - at, 1.0
        for _ in range(3):                                             # single tiles that stand out count little
            full, high = np.zeros(dims), np.zeros(dims)
            np.add.at(full, i, trust)
            np.add.at(high, i, trust * off)
            full, high = (gaussian_filter(v, wide / cell, mode="constant") for v in (full, high))
            high /= np.maximum(full, 1e-9)
            here = map_coordinates(high, q.T, order=1)
            trust = 1 / (1 + ((off - here) / 0.02) ** 2)
        slope = [map_coordinates(v, q.T, order=1) for v in np.gradient(high, cell)]
        xyz[near, axis] = at + here
        for v in (ua, va):
            v[near, axis] = v[near, b] * slope[0] + v[near, c] * slope[1]
        n = np.zeros((near.sum(), 3))
        n[:, axis], n[:, b], n[:, c] = side, -side * slope[0], -side * slope[1]
        normal[near] = n / np.linalg.norm(n, axis=1, keepdims=True)
    return Shape(xyz, normal, ua, va), on


def lean(made: Shape, plane: np.ndarray, shape: Shape, on: np.ndarray, room: Sequence[float], reach: float = 0.15) -> None:
    """Tiles that were added on the planes (plane: which one) join the measured surface next to them, and lie on the plane further away."""
    from scipy.spatial import cKDTree
    for p, (axis, at, _) in enumerate(planes(room)):
        mine, there = np.nonzero(plane == p)[0], on == p
        if len(mine) and there.any():
            others = [k for k in range(3) if k != axis]
            d, j = cKDTree(shape.xyz[there][:, others]).query(made.xyz[mine][:, others], 4, workers=-1)
            j = np.minimum(j, there.sum() - 1)
            made.xyz[mine, axis] = at + (shape.xyz[there][j, axis] - at).mean(1) * np.exp(-(d[:, 0] / reach) ** 2)


def fill_gaps(shape: Shape, on: np.ndarray, room: Sequence[float], voxel: float) -> Tuple[Shape, np.ndarray]:
    """Small holes in walls, floor and ceiling get tiles too, if the wall is there on all sides of them."""
    parts, tags = [shape], [on]
    for p, (axis, at, side) in enumerate(planes(room)):
        b, c = [k for k in range(3) if k != axis]
        q = shape.xyz[on == p]
        if len(q) < 50:
            continue
        low = q[:, [b, c]].min(0)
        i = np.floor((q[:, [b, c]] - low) / voxel + 0.5).astype(int)
        pad = 4
        have = np.zeros(i.max(0) + 2 * pad + 1, np.uint8)
        have[i[:, 0] + pad, i[:, 1] + pad] = 1
        closed = cv2.morphologyEx(have, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        i, j = np.nonzero((closed > 0) & (have == 0))
        if len(i):
            xyz, n, ua, va = (np.zeros((len(i), 3)) for _ in range(4))
            xyz[:, axis], xyz[:, b], xyz[:, c] = at, low[0] + (i - pad) * voxel, low[1] + (j - pad) * voxel
            n[:, axis], ua[:, b], va[:, c] = side, voxel, voxel
            parts.append(Shape(xyz, n, ua, va))
            tags.append(np.full(len(i), p))
            lean(parts[-1], tags[-1], shape, on, room)
    return Shape(*(np.concatenate(v) for v in zip(*parts))), np.concatenate(tags)


def planes(room: Sequence[float]) -> List[Tuple[int, float, int]]:
    """Floor, ceiling and four walls: axis, position, side that faces into the room."""
    l, w, h = room
    return [(1, 0.0, 1), (1, h, -1), (0, -l / 2, 1), (0, l / 2, -1), (2, -w / 2, 1), (2, w / 2, -1)]


def known(m: LiveMap, fit: sc.Fit, points: np.ndarray, least: float) -> Tuple[np.ndarray, np.ndarray]:
    """For points in the room: is this place known at all, and is it free?"""
    inv = np.linalg.inv(fit.matrix)
    v = np.floor((points @ inv[:3, :3].T + inv[:3, 3]) / m.voxel).astype(np.int64)
    block = (v >> 4) + np.array(SPAN) // 2
    ok = ((block >= 0) & (block < SPAN)).all(1)
    b = np.full(len(v), -1)
    b[ok] = m.table[tuple(block[ok].T)]
    i = ((v[:, 1] & 15) * B + (v[:, 2] & 15)) * B + (v[:, 0] & 15)
    seen = np.zeros(len(v), bool)
    free = np.zeros(len(v), bool)
    got = b >= 0
    seen[got] = m.weight[b[got], i[got]] >= least
    free[got] = seen[got] & (m.tsdf[b[got], i[got]] > 0.3)
    return seen, free


def room_state(m: LiveMap, fit: sc.Fit, shape: Shape, room: Sequence[float], least: float, cell: float = 0.1
               ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The room in 10 cm cubes: known, free, solid; index order x, y, z."""
    l, w, h = room
    n = [max(1, int(np.ceil(v / cell))) for v in (l, h, w)]
    axes = [(np.arange(c) + 0.5) * v / c for c, v in zip(n, (l, h, w))]
    x, y, z = np.meshgrid(axes[0] - l / 2, axes[1], axes[2] - w / 2, indexing="ij")
    seen, free = known(m, fit, np.stack([x.ravel(), y.ravel(), z.ravel()], 1), least)
    solid = np.zeros(n, bool)
    at = np.floor((shape.xyz + [l / 2, 0, w / 2]) / [l, h, w] * n).astype(int)
    at = np.clip(at, 0, np.array(n) - 1)
    solid[tuple(at.T)] = True
    return seen.reshape(n), free.reshape(n) & ~solid, solid


def open_side(free: np.ndarray, solid: np.ndarray) -> np.ndarray:
    """Every cube that is free, or unknown but not shut off by something solid: the room as far as it can go."""
    from scipy.ndimage import binary_dilation, label
    part, count = label(~binary_dilation(solid) | free)
    keep = np.zeros(count + 1, bool)
    keep[np.unique(part[free])] = True
    keep[0] = False
    return keep[part]


def close_walls(shape: Shape, on: np.ndarray, room: Sequence[float], m: LiveMap, fit: sc.Fit, least: float,
                state: Tuple[np.ndarray, np.ndarray, np.ndarray], voxel: float) -> Tuple[Shape, np.ndarray]:
    """Tiles for the parts of walls, floor and ceiling where nothing was measured: large ones, and small ones along the edges of
    what was measured, so that no gap stays between them. Also returns which plane each is on."""
    seen, free, solid = state
    reach = open_side(free, solid)
    dims = np.array(free.shape)
    size = np.array([room[0], room[2], room[1]])                       # x, y, z
    low = np.array([-room[0] / 2, 0.0, -room[1] / 2])
    out: List[Tuple[np.ndarray, ...]] = []
    for p, (axis, at, side) in enumerate(planes(room)):
        b, c = [k for k in range(3) if k != axis]
        nb_, nc = (2 * max(1, int(round(size[k] / (2 * voxel)))) for k in (b, c))
        sb, sc_ = size[b] / nb_, size[c] / nc
        have = np.zeros((nb_, nc), np.uint8)
        near = np.abs(shape.xyz[:, axis] - at) < 0.12
        q = shape.xyz[near]
        i, j = ((q[:, b] - low[b]) / sb).astype(int), ((q[:, c] - low[c]) / sc_).astype(int)
        ok = (i >= 0) & (j >= 0) & (i < nb_) & (j < nc)
        have[i[ok], j[ok]] = 1
        have = cv2.morphologyEx(have, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        whole = have.reshape(nb_ // 2, 2, nc // 2, 2).max((1, 3)) == 0                     # four empty cells: one large tile
        have[np.repeat(np.repeat(whole, 2, 0), 2, 1)] = 1
        (i, j), (i2, j2) = np.nonzero(have == 0), np.nonzero(whole)
        if not len(i) + len(i2):
            continue
        large = np.r_[np.ones(len(i)), np.full(len(i2), 2.0)]
        i, j = np.r_[i + 0.5, 2 * i2 + 1.0], np.r_[j + 0.5, 2 * j2 + 1.0]
        xyz = np.zeros((len(i), 3))
        xyz[:, axis], xyz[:, b], xyz[:, c] = at, low[b] + i * sb, low[c] + j * sc_

        def cube(depth: float) -> Tuple[np.ndarray, ...]:
            r = np.array(xyz)
            r[:, axis] += side * depth
            return tuple(np.clip(np.floor((r - low) / size * dims).astype(int), 0, dims - 1).T)
        inside = np.zeros(len(i), bool)
        for d in (0.05, 0.15, 0.25, 0.4, 0.6, 0.8):                    # room, or furniture that stands against it
            inside |= reach[cube(d)] | (solid[cube(d)] if d < 0.7 else False)
        # an open doorway: free space goes on behind it and something was measured there
        outward = np.zeros(len(i))
        for d in (0.15, 0.3, 0.45, 0.6, 0.75):
            r = np.array(xyz)
            r[:, axis] -= side * d
            outward += known(m, fit, r, least)[1]
        use = inside & (outward < 4)
        k = int(use.sum())
        n, ua, va = np.zeros((k, 3)), np.zeros((k, 3)), np.zeros((k, 3))
        n[:, axis], ua[:, b], va[:, c] = side, sb * large[use], sc_ * large[use]
        out.append((xyz[use], n, ua, va, np.full(k, p)))
    if not out:
        return Shape(*(np.zeros((0, 3)) for _ in range(4))), np.zeros(0, int)
    *made, plane = (np.concatenate(v) for v in zip(*out))
    lean(Shape(*made), plane, shape, on, room)
    return Shape(*made), plane


def drop_specks(shape: Shape, on: np.ndarray, voxel: float, least: int = 60) -> np.ndarray:
    """False for small loose pieces that hang in the air."""
    from scipy.ndimage import label
    v = np.floor(shape.xyz / voxel).astype(int)
    v -= v.min(0)
    grid = np.zeros(v.max(0) + 1, bool)
    grid[tuple(v.T)] = True
    part = label(grid, np.ones((3, 3, 3)))[0][tuple(v.T)]
    return (np.bincount(part)[part] >= least) | (on >= 0)


# ---------- colours ----------

def motion(frames: Sequence[Frame]) -> np.ndarray:
    """How fast the camera turned (radians per second) and moved (metres per second) at every picture, along its own axes: x right,
    y down, z ahead. From the phone if it says so, else from its places a moment before and after."""
    from scipy.spatial.transform import Rotation
    out, n, t = np.zeros((len(frames), 6)), len(frames), np.array([f.t for f in frames])
    r, c = np.array([f.pose[:3, :3] * [1, -1, -1] for f in frames]), np.array([f.pose[:3, 3] for f in frames])
    for i, f in enumerate(frames):
        if f.move is not None:
            out[i] = f.move
            continue
        near = [j for j in range(max(0, i - 2), min(n, i + 3)) if frames[j].part == f.part and 0.01 < abs(t[j] - t[i]) < 0.7]
        if near:                                                       # a smooth curve through them; its slope here
            off = np.c_[Rotation.from_matrix(r[i].T @ r[near]).as_rotvec(), (c[near] - c[i]) @ r[i]]
            out[i] = np.linalg.lstsq((t[near] - t[i])[:, None] ** np.arange(1, len(near) + 1), off, rcond=None)[0][0]
    return out


def views_in_room(session: Session, fit: sc.Fit, most: int = 400) -> Tuple[List[Frame], paint.Views, List[np.ndarray]]:
    """The photos, their place in the room, and small copies of them. If there are too many, the sharpest stay."""
    frames, small, grey = [], [], []
    for f in session.with_image():
        img = f.read_image()
        if img is None:
            continue
        s = cv2.resize(img, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
        frames.append(f)
        small.append(s)
        grey.append(cv2.Laplacian(g, cv2.CV_32F).var() / (g.astype(np.float32).var() + 20.0))
    if not frames:
        raise CaptureError("The recording has no photos")
    placed = session.placed()
    move = dict(zip((f.i for f in placed), motion(placed)))
    v = np.array(grey)
    around = np.array([np.median(v[max(0, i - 6):i + 7]) for i in range(len(v))])
    sharp = np.clip(v / np.maximum(around, 1e-9), 0.05, 1.0)
    if len(frames) > most:                                             # the sharpest one of every few
        groups = np.array_split(np.arange(len(frames)), most)
        pick = [int(g[np.argmax(sharp[g])]) for g in groups]
        frames, small, sharp = [frames[i] for i in pick], [small[i] for i in pick], sharp[pick]
    return frames, paint.Views(np.array([room_view(f.pose, fit) for f in frames]), np.array([f.k for f in frames], float), sharp.astype(np.float32),
                               np.array([move[f.i] * [1, 1, 1, fit.scale, fit.scale, fit.scale] for f in frames])), small


def in_front(shape: Shape, views: paint.Views) -> Tuple[np.ndarray, float]:
    """For a small copy of every photo: how far away the surface is. And how much smaller the copy is."""
    shrink = max(1.0, float(views.k[:, 4:].max()) / 256)
    wide, tall = (int(np.ceil(v / shrink)) for v in views.k[:, 4:].max(0))
    return paint.nearest(shape.xyz, 0.5 * float(np.median(np.linalg.norm(shape.ua, axis=1))), views.w2c, views.k, shrink, tall, wide), shrink


def colour_tiles(shape: Shape, frames: List[Frame], views: paint.Views, small: List[np.ndarray], front: np.ndarray, shrink: float
                 ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """SUB x SUB colours for every tile, which tiles a photo shows at all, the brightness factor of every photo, and for which tiles
    several photos from different sides show the same colour (then the surface is really where the tile is)."""
    n = len(shape.xyz)
    # even out the brightness, on a share of the tiles and the small photos, smeared ones too
    rows, links = np.random.default_rng(0).permutation(n)[:25000], 6
    best, _ = paint.choose(shape.xyz[rows], shape.normal[rows], views.w2c, views.k, views.sharp, 0 * views.move, front, shrink, links)
    look = np.zeros((len(rows), links, 3))
    for f, img in enumerate(small):
        q, j = np.nonzero(best == f)
        if len(q):
            p = np.c_[shape.xyz[rows[q]], np.ones(len(q))] @ views.w2c[f].T
            u = (p[:, 0] / p[:, 2] * views.k[f, 0] + views.k[f, 2]) / views.k[f, 4] * img.shape[1] - 0.5
            v = (p[:, 1] / p[:, 2] * views.k[f, 1] + views.k[f, 3]) / views.k[f, 5] * img.shape[0] - 0.5
            look[q, j] = cv2.remap(img, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_REPLICATE).reshape(-1, 3)
    gain = paint.even_out(best, look, len(frames))
    block, sizes = paint.stack(small)
    usual, count, same, apart = paint.common(shape.xyz, shape.normal, views.w2c, views.k, front, shrink, block, sizes, gain, 30.0)
    usual[(count < 4) | (same < 0.4 * count)] = -1                     # too few, or no common colour: no opinion
    best, score = paint.choose(shape.xyz, shape.normal, views.w2c, views.k, views.sharp, views.move * paint.EXPOSURE, front, shrink,
                               paint.KEEP, block, sizes, gain, usual, 45.0)

    colour, total = np.zeros((n, paint.SUB, paint.SUB, 3), np.float32), np.zeros(n, np.float32)
    weight = (score / np.maximum(score[:, :1], 1e-9)) ** 12            # almost only the best photo: blending blurs
    for f, frame in enumerate(frames):
        q, j = np.nonzero(best == f)
        if len(q):
            paint.sample(frame.read_image(), gain[f], views.w2c[f], views.k[f], shape.xyz, shape.ua, shape.va, q,
                         weight[q, j].astype(np.float32), colour, total)
    seen = total > 0
    colour[seen] /= total[seen, None, None, None]
    return colour, seen, gain, seen & (same >= 3) & (same >= 0.5 * count) & (apart > 4)


def to_splats(shape: Shape, colour: np.ndarray, limit: float, spread: float = 0.62, thin: float = 0.003,
              backing: bool = True) -> sc.Splats:
    """Flat splats: small where a tile has detail, one per tile where it is plain."""
    cut = paint.split(colour, limit)
    i = cut[:, 0].astype(int)
    centre = shape.xyz[i] + shape.ua[i] * cut[:, 1:2] + shape.va[i] * cut[:, 2:3]
    part, rgb = cut[:, 3], cut[:, 4:7]
    if backing:                                                        # one whole splat just behind a tile that was cut
        j = np.unique(i[part < 1])
        centre = np.concatenate([centre, shape.xyz[j] - 0.004 * shape.normal[j]])
        rgb = np.concatenate([rgb, colour[j].mean((1, 2))])
        part, i = np.concatenate([part, np.ones(len(j))]), np.concatenate([i, j])
    ua, va, n = shape.ua[i], shape.va[i], shape.normal[i]
    lu = np.linalg.norm(ua, axis=1)
    x = ua / lu[:, None]
    z = n - (n * x).sum(1, keepdims=True) * x
    z /= np.linalg.norm(z, axis=1, keepdims=True)
    y = np.cross(z, x)
    lv = np.abs((va * y).sum(1))
    f0 = (rgb / 255.0 - 0.5) / sc.C0
    wide = part * np.where(part < 1, spread, 0.78)                     # plain tiles reach further over each other, or a faint grid shows
    size = np.stack([lu * wide, lv * wide, np.full(len(i), thin)], 1)
    return dict(xyz=centre, alpha=np.full(len(i), 0.97), f0=f0, rgb=np.clip(rgb / 255.0, 0, 1), size=size,
                quat=quaternions(np.stack([x, y, z], 2)), tile=i)


def quaternions(r: np.ndarray) -> np.ndarray:
    """(n, 3, 3) turns to (n, 4) x, y, z, w."""
    from scipy.spatial.transform import Rotation
    return Rotation.from_matrix(r).as_quat()


def mark(shape: Shape) -> np.ndarray:
    """Colours for places that nobody filmed: grey with orange stripes and the words NOT SEEN, upright on walls."""
    px, (tall, wide) = 0.0125, (64, 128)                               # one print is 0.8 x 1.6 m
    v, u = np.mgrid[0:tall, 0:wide]
    print_ = np.where((((u + v) % 32) < 5)[..., None], STRIPE, PLAIN).astype(np.uint8)
    cv2.rectangle(print_, (14, 22), (113, 43), PLAIN.tolist(), -1)
    cv2.putText(print_, "NOT SEEN", (18, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (60, 62, 66), 2, cv2.LINE_AA)
    f = (np.arange(paint.SUB) + 0.5) / paint.SUB - 0.5
    p = (shape.xyz[:, None, None] + shape.ua[:, None, None] * f[None, :, None, None] + shape.va[:, None, None] * f[None, None, :, None])
    n = shape.normal
    level = np.stack([np.sign(n[:, 1]), 0 * n[:, 1], 0 * n[:, 1]], 1)          # on the ceiling the text is read from below
    right = np.where((np.abs(n[:, 1]) > 0.5)[:, None], level, np.stack([n[:, 2], 0 * n[:, 1], -n[:, 0]], 1))
    down = np.where((np.abs(n[:, 1]) > 0.5)[:, None], [0, 0, 1.0], [0, -1.0, 0])
    along = np.einsum("nabk,nk->nab", p, right), np.einsum("nabk,nk->nab", p, down)
    i = [np.floor(a / px).astype(int) for a in along]
    return print_[i[1] % tall, i[0] % wide].astype(np.float32)


# ---------- the whole way ----------

def unknown_floor(m: LiveMap, fit: sc.Fit, room: Sequence[float], least: float, cell: float = 0.05) -> np.ndarray:
    """Floor places (x, z) where nothing is known at body height."""
    x = np.arange(-room[0] / 2 + cell / 2, room[0] / 2, cell)
    z = np.arange(-room[1] / 2 + cell / 2, room[1] / 2, cell)
    gx, gz = np.meshgrid(x, z, indexing="ij")
    heights = (0.35, 0.6, 0.85, 1.1, 1.35)
    share = sum(known(m, fit, np.stack([gx.ravel(), np.full(gx.size, y), gz.ravel()], 1), least)[0] for y in heights)
    blind = (share < 2).reshape(gx.shape).astype(np.uint8)
    blind = cv2.morphologyEx(blind, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    return np.stack([gx[blind], gz[blind]], 1)


def behind(whole: Shape, made_up: np.ndarray, room: Sequence[float], cell: float = 0.1, reach: float = 0.75) -> np.ndarray:
    """Made-up tiles with something measured close in front of them."""
    out = np.zeros(len(made_up), bool)
    for axis, at, side in planes(room):
        off, others = (whole.xyz[:, axis] - at) * side, [k for k in range(3) if k != axis]
        cells = np.floor(whole.xyz[:, others] / cell).astype(int) + 5000
        key = cells[:, 0] * 10000 + cells[:, 1]
        mine = made_up & (np.abs(off) < 0.03) & (whole.normal[:, axis] * side > 0.5)
        out[mine] = np.isin(key[mine], np.unique(key[~made_up & (off > 0.1) & (off < reach)]))
    return out


def tidy(xyz: np.ndarray, unseen: np.ndarray, seen: np.ndarray) -> np.ndarray:
    """Single tiles that differ from most of their neighbours only make the wall look dirty."""
    from scipy.spatial import cKDTree
    if len(xyz) < 30:
        return unseen
    off, near = cKDTree(xyz).query(xyz, 25, distance_upper_bound=0.16, workers=-1)
    there = np.isfinite(off)
    share = (np.r_[unseen, False][np.where(there, near, len(xyz))] & there).sum(1) / there.sum(1)
    return np.where(share > 0.5, True, unseen & ~seen)


def splats_in_room(p: sc.Splats, stretch: np.ndarray) -> sc.Splats:
    return dict(p, xyz=p["xyz"] * stretch, size=p["size"] * float(np.prod(stretch) ** (1 / 3)))


def build(session: Session, site: Union[str, Path], name: Optional[str] = None, size: Optional[Sequence[float]] = None,
          kind: str = "Room", budget: int = 1_200_000, exact: bool = True, polish: float = 6, seconds: float = 600,
          log: Log = print, ready: Callable[[Path], None] = lambda out: None, keep_state: Optional[Dict[str, Any]] = None) -> Path:
    """Writes the scene as soon as it can be walked in (ready is called), then makes the picture better and writes it again.

    exact    put the photos exactly in place first; polish  how often to go through all photos afterwards (0: not at all)
    """
    t0 = time.time()
    name, size = name or session.name, size or session.size

    def say(text: str) -> None:
        log(f"[{time.time() - t0:5.1f} s] {text}")

    placed, details_, lost = join_parts(session.placed(), session.info.get("joins"), say)
    session.frames = placed
    if exact and not session.info.get("solved"):
        fixed = align(placed, say, details_)
        if fixed.ok:
            zoom = np.array([fixed.zoom, fixed.zoom, 1, 1, 1, 1])
            session.frames = [f._replace(pose=p, stretch=c, bend=fixed.bend, k=None if f.k is None else f.k * zoom,
                                         kd=None if f.kd is None else f.kd * zoom)
                              for f, p, c in zip(placed, fixed.poses, fixed.stretch)]

    # surface
    m = fuse(session, 0.05)
    s, least = m.surface(0.6), 0.6
    fit = sc.solve(dict(xyz=s.scattered(0.05), normal=s.normal.astype(float), alpha=np.ones(len(s.xyz)), rgb=np.full((len(s.xyz), 3), 0.5)),
                   size if in_metres(s.xyz, size) else None, up=np.array([0.0, 1, 0]), metres=True)
    room = [float(v) for v in fit.found]
    say("measured {:.2f} x {:.2f} x {:.2f} m".format(*room))
    stretch, note = to_tape(room, size)
    note = " ".join(filter(None, [session.info.get("remark"), note, fit.note]))
    if lost > 1:
        note = f"{note} {lost:.0f} seconds of the recording show nothing that the rest shows, so they were left out.".strip()
    if note:
        say(note)
    stretch = stretch[[0, 2, 1]]                                       # length, width, height to x, y, z
    voxel = next((v for v in (0.025, 0.035, 0.05, 0.07) if len(s.xyz) * (0.05 / v) ** 2 < 4.5e5), 0.07)
    if voxel != 0.05:
        m = fuse(session, voxel)
    shape, on = flatten(without_crumbs(tiles(m, fit, least), voxel), room)
    keep = drop_specks(shape, on, voxel)
    inside = (np.abs(shape.xyz[:, 0]) < room[0] / 2 + 1.5) & (np.abs(shape.xyz[:, 2]) < room[1] / 2 + 1.5)
    keep &= inside & (shape.xyz[:, 1] > -0.3) & (shape.xyz[:, 1] < room[2] + 0.3)
    keep[on < 0] &= ~ghosts(shape.xyz[on < 0], session, fit)
    shape, on = fill_gaps(Shape(*(v[keep] for v in shape)), on[keep], room, voxel)
    extra, plane = close_walls(shape, on, room, m, fit, least, room_state(m, fit, shape, room, least), voxel)
    blind = unknown_floor(m, fit, room, least)
    if session.option != "drone" and len(blind):                       # where the person walked there is room to walk
        from scipy.spatial import cKDTree
        path = np.array([f.pose[:3, 3] for f in session.frames]) @ fit.matrix[:3, :3].T + fit.matrix[:3, 3]
        blind = blind[cKDTree(path[:, [0, 2]]).query(blind)[0] > 0.3]
    say(f"surface ready: {len(shape.xyz):,} tiles, {len(extra.xyz):,} more to close walls")

    # colours
    whole = Shape(*(np.concatenate([a, b]) for a, b in zip(shape, extra)))
    made_up = np.arange(len(whole.xyz)) >= len(shape.xyz)
    frames, views, small = views_in_room(session, fit)
    front, shrink = in_front(whole, views)
    colour, seen, gain, agreed = colour_tiles(whole, frames, views, small, front, shrink)
    bright = float(np.percentile(colour[seen].mean((1, 2, 3)), 95)) if seen.any() else 255.0
    if bright < DARK:                                                  # the same factor for everything, so nothing new appears
        lift = min(4.0, 180 / max(bright, 1))
        colour, gain = np.clip(colour * lift, 0, 255).astype(colour.dtype), gain * lift
        note = f"{note} The recording was dark, so the picture was made brighter.".strip()
    unseen = made_up & ~agreed                                         # nobody measured these, but photos show the rest of them
    unseen[made_up] = tidy(whole.xyz[made_up], unseen[made_up], seen[made_up])
    colour[unseen] = mark(Shape(*(v[unseen] for v in whole)))
    open_ = ~behind(whole, made_up, room)                              # what stands behind furniture is not missing
    area = np.linalg.norm(whole.ua, axis=1) * np.linalg.norm(whole.va, axis=1)
    bare, on = ~seen & ~made_up, np.r_[on, plane]                      # measured, but no photo shows it: colour of the nearest
    if bare.any() and seen.any():
        from scipy.spatial import cKDTree
        far, near = cKDTree(whole.xyz[seen]).query(whole.xyz[bare], workers=-1)
        colour[bare] = colour[seen].mean((1, 2))[near][:, None, None]
        keep = np.ones(len(bare), bool)                                # nobody knows how things look there, so only a rim of it stays
        keep[bare] = (far < 1.5 * voxel) | (on[bare] >= 0)
        whole, colour, seen, made_up, unseen, open_, area, on = (
            Shape(*(q[keep] for q in v)) if isinstance(v, Shape) else v[keep] for v in (whole, colour, seen, made_up, unseen, open_, area, on))
    say(f"colours taken from {len(frames)} photos")
    # first version
    real, limit = Shape(*(v[~unseen] for v in whole)), 7.0
    full = to_splats(real, colour[~unseen], limit)
    while len(full["xyz"]) > budget and limit < 60:
        limit *= 1.25
        full = to_splats(real, colour[~unseen], limit)
    signs, rough = to_splats(Shape(*(v[unseen] for v in whole)), colour[unseen], limit), limit
    while len(signs["xyz"]) > 0.22 * budget and rough < 200:           # the signs do not have to be pretty
        rough *= 1.4
        signs = to_splats(Shape(*(v[unseen] for v in whole)), colour[unseen], rough)
    if keep_state is not None:
        keep_state.update(whole=whole, colour=colour, plain=unseen, made_up=made_up, frames=frames, views=views, gain=gain, room=room,
                          fit=fit, front=front, shrink=shrink, full=full, on=on[~unseen])
    lite = splats_in_room(to_splats(whole, colour, 1e9), stretch)
    final = [float(a * b) for a, b in zip(room, stretch[[0, 2, 1]])]
    first = splats_in_room(together(full, signs), stretch)
    world, alpha = sc.fill_in(first, np.eye(4), 1.0, final)
    fmap = sc.floor_map(world, alpha, final, blind * stretch[[0, 2]])
    things = names.find(shape.xyz, shape.normal, room, voxel)
    to_room = np.diag([*stretch, 1.0]) @ fit.matrix
    marks = [dict(m_, position=(to_room @ [*m_["position"], 1.0])[:3].tolist()) for m_ in session.marks()]
    for t in things:
        t.update(x=t["x"] * stretch[0], z=t["z"] * stretch[2], y0=t["y0"] * stretch[1], y1=t["y1"] * stretch[1])
    off = [100 * (f / r - 1) for f, r in zip(fit.found, final)]
    if session.option == "video":
        share = float(session.info.get("placed_share") or 1)
        note = " ".join(filter(None, [
            note, "" if size else "No size was given, so the scale is only a guess: set one true length on the Fix page.",
            f"Only {100 * share:.0f} percent of the film could be used." if share < 0.7 else "",
            f"The sides differ by up to {max(map(abs, off)):.0f} percent from the sizes you gave, so distances may too." if size and max(map(abs, off)) > 3 and not note else ""]))
    out = sc.write_scene(site, sc.make_id(name, str(session.info.get("capture_id", session.folder.name))), name, kind, first,
                         fit._replace(matrix=np.eye(4), scale=1.0), fmap, lite=lite,
                         pois=names.as_places(things, marks), size_error_pct=max(map(abs, off)))
    report = dict(name=name, option=session.option, size_m=[round(v, 3) for v in final], measured_m=[round(v, 3) for v in room], note=note,
                  not_seen_m2=round(float(area[unseen & open_].sum()), 1),
                  taken_as_flat_m2=round(float(area[made_up & ~unseen].sum()), 1), walkable_m2=fmap.meta["grid_free_m2"], things=things,
                  capture_to_room=np.round(to_room, 7).tolist(), first_after_s=round(time.time() - t0, 1))
    save = lambda: (out / "build.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    save()
    if fmap.meta["grid_free_m2"] < 0.5:
        report["note"] = " ".join(filter(None, [note, "Hardly any floor was filmed, so there is nowhere to walk."]))
        save()
    say(f"{name}: ready to {'walk' if fmap.meta['grid_free_m2'] >= 0.5 else 'look at'}, {len(first['xyz']):,} splats, walkable {fmap.meta['grid_free_m2']} m2, "
        + (", ".join(t["name"] for t in things) or "nothing named") + f" ({out.name})")
    ready(out)

    # better picture
    if polish > 0 and len(frames) >= 12:
        photos = details.Photos([f.read_image() for f in frames], gain, views, real, *in_front(whole, views))
        painter = Painter(full, np.where(on[~unseen][full["tile"]] < 0, 1, 0.15))          # walls stay calm

        def depth(i: int) -> Optional[np.ndarray]:
            d = frames[i].read_depth()
            return None if d is None else d * fit.scale
        groups = details.improve(painter, photos, depth, polish, seconds, log=say)
        better = splats_in_room(together(painter.splats()[0], signs), stretch)
        sc.replace_splats(out, better)
        report.update(details=[dict(kind=g.kind, low=np.round(g.low * stretch, 3).tolist(), high=np.round(g.high * stretch, 3).tolist(),
                                    wrong=round(g.wrong, 4)) for g in groups], done_after_s=round(time.time() - t0, 1))
        save()
        say(f"{name}: picture finished, {len(better['xyz']):,} splats")
    return out


def together(a: sc.Splats, b: sc.Splats) -> sc.Splats:
    return {k: np.concatenate([a[k], b[k]]) for k in ("xyz", "alpha", "f0", "rgb", "size", "quat")}


def in_metres(points: np.ndarray, size: Optional[Sequence[float]]) -> bool:
    """Can these sizes belong to this recording at all? Sizes in feet cannot."""
    if not size:
        return False
    high = np.ptp(np.percentile(points[:, 1], [1, 99]))
    return bool(high < 1.2 * size[2] and size[2] < 2.5 * high)


def to_tape(room: Sequence[float], size: Optional[Sequence[float]]) -> Tuple[np.ndarray, str]:
    """How much to stretch each side (length, width, height) so that the room has the size from the tape. The recording is only
    corrected where both agree within 5 percent, or where all sides are off by the same small share."""
    if not size:
        return np.ones(3), ""
    given = np.array(size, float)
    if (given[0] < given[1]) != (room[0] < room[1]) and abs(room[0] / room[1] - 1) > 0.05:
        given = given[[1, 0, 2]]                                       # length and width swapped
    ratio = given / np.array(room, float)
    if np.ptp(np.log(ratio)) < 0.04:
        share = float(np.mean(ratio))
        if abs(np.log(share)) < 0.12:                                  # no phone measures worse than that
            return ratio, ""
        hint = " Were they in feet?" if 2.9 < share < 3.7 else ""
        return np.ones(3), f"The sizes you gave are {share:.2f} times what was measured.{hint} The measured sizes are used."
    fits = np.abs(ratio - 1) < 0.05
    if fits.all():
        return ratio, ""
    names = [n for n, ok in zip(("length", "width", "height"), fits) if not ok]
    note = "Check the " + " and the ".join(names) + ": measured " + ", ".join(
        f"{r:.2f} m, given {g:.2f} m" for r, g, ok in zip(room, given, fits) if not ok) + ". The measured value is used."
    return np.where(fits, ratio, float(np.mean(ratio[fits])) if fits.any() else 1.0), note


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture", type=Path)
    ap.add_argument("--site", required=True, type=Path, help="folder of the namma-space site")
    ap.add_argument("--name")
    ap.add_argument("--kind", default="Room")
    ap.add_argument("--size", type=float, nargs=3, metavar=("L", "W", "H"))
    ap.add_argument("--quick", action="store_true", help="only the first version: skip exact placing and the better picture")
    a = ap.parse_args(argv)
    sc.plain_output()
    try:
        build(Session(a.capture), a.site, a.name, a.size, a.kind, exact=not a.quick, polish=0 if a.quick else 6)
    except (CaptureError, sc.ScanError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
