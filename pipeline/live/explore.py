"""
Namma Space: where should a small drone fly next to capture a room it does not know?

It knows the outline of the room and what its own depth sensors have seen: a grid of 10 cm cubes, each unknown, free or solid.
From every place it could reach it counts how much surface it would add there that is not yet seen from three places, and how
much of the unknown it could look into. The place with the most gain for each second of flight wins. It only ever flies through
cubes it has seen to be free, and keeps away from everything else, known or unknown.

Nothing in here talks to a drone; pipeline/live/mission.py does that.
"""

from __future__ import annotations

import heapq
from typing import List, NamedTuple, Optional, Sequence, Tuple

import numba as nb
import numpy as np
from scipy import ndimage

CELL = 0.10                               # size of the cubes (m)
SPEED, EXTRA = 0.5, 1.4                   # metres in a second; seconds more for each flight: speed up, stop, look, think
NEAR, FAR = 0.4, 5.0                      # what the cameras see well
NEED = 3                                  # a surface is captured when it was seen from this many places
KEEP_AWAY = (0.4, 0.3)                    # from the middle of the drone to anything solid; the second one in narrow rooms
UNSEEN_AWAY = 0.2                         # and to anything it has not seen yet
HEIGHTS, APART = (0.9, 1.5, 2.1), 0.5     # places it may choose
UNKNOWN, FREE, SOLID = 0, 1, 2


class Cubes(NamedTuple):
    """What is known. state[x, y, z] (y up); the corner of the first cube is at low."""
    state: np.ndarray
    low: np.ndarray
    size: np.ndarray                      # of one cube, in each direction

    def cell(self, p: Sequence[float]) -> Tuple[int, int, int]:
        c = np.floor((np.asarray(p, float) - self.low) / self.size).astype(int)
        return tuple(int(v) for v in np.clip(c, 0, np.array(self.state.shape) - 1))


class Plan(NamedTuple):
    way: List[Tuple[float, float, float]]              # points to fly through; empty: stay
    seconds: float                                     # to get there, with the pause
    home: float                                        # seconds from there back to the start
    captured: float                                    # share of the surface found so far that is captured
    why: str


@nb.njit(cache=True, fastmath=True, inline="always")
def _clear(block, x, y, z, tx, ty, tz):
    """Nothing in the way from a point to a cube? Units: cubes."""
    dx, dy, dz = tx - x, ty - y, tz - z
    d = np.sqrt(dx * dx + dy * dy + dz * dz)
    n = int(d * 2) + 1
    for k in range(1, n):
        if d - d * k / n < 1.2:
            break
        if block[int(x + dx * k / n), int(y + dy * k / n), int(z + dz * k / n)]:
            return False
    return True


@nb.njit(parallel=True, cache=True, fastmath=True)
def _counts(block, stops, points, most):
    """From how many of the stops each point was seen."""
    out = np.zeros(len(points), np.int32)
    lo, hi = (NEAR / CELL) ** 2, (FAR / CELL) ** 2
    for j in nb.prange(len(points)):
        for i in range(len(stops)):
            d = (points[j, 0] - stops[i, 0]) ** 2 + (points[j, 1] - stops[i, 1]) ** 2 + (points[j, 2] - stops[i, 2]) ** 2
            if lo <= d <= hi and _clear(block, stops[i, 0], stops[i, 1], stops[i, 2], points[j, 0], points[j, 1], points[j, 2]):
                out[j] += 1
                if out[j] >= most:
                    break
    return out


@nb.njit(parallel=True, cache=True, fastmath=True)
def _gains(block, spots, points, weight):
    """What a picture all round from each spot would add."""
    out = np.zeros(len(spots), np.float32)
    lo, hi = (NEAR / CELL) ** 2, (FAR / CELL) ** 2
    for i in nb.prange(len(spots)):
        for j in range(len(points)):
            d = (points[j, 0] - spots[i, 0]) ** 2 + (points[j, 1] - spots[i, 1]) ** 2 + (points[j, 2] - spots[i, 2]) ** 2
            if lo <= d <= hi and _clear(block, spots[i, 0], spots[i, 1], spots[i, 2], points[j, 0], points[j, 1], points[j, 2]):
                out[i] += weight[j]
    return out


@nb.njit(cache=True)
def _travel(go, start):
    """Shortest way from start to every cube it may be in: length in cubes, and the cube before."""
    nx, ny, nz = go.shape
    dist = np.full(nx * ny * nz, np.inf)
    prev = np.full(nx * ny * nz, -1)
    s = (start[0] * ny + start[1]) * nz + start[2]
    dist[s] = 0.0
    heap = [(0.0, s)]
    while heap:
        d, i = heapq.heappop(heap)
        if d > dist[i]:
            continue
        a, b, c = i // (ny * nz), (i // nz) % ny, i % nz
        for da in (-1, 0, 1):
            for db in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    u, v, w = a + da, b + db, c + dc
                    if 0 <= u < nx and 0 <= v < ny and 0 <= w < nz and go[u, v, w]:
                        e = d + np.sqrt(da * da + db * db + dc * dc)
                        j = (u * ny + v) * nz + w
                        if e < dist[j] - 1e-9:
                            dist[j] = e
                            prev[j] = i
                            heapq.heappush(heap, (e, j))
    return dist, prev


@nb.njit(cache=True)
def _straight(go, a, b):
    """May it fly straight from cube a to cube b?"""
    d = b - a
    n = int(np.ceil(np.sqrt((d * d).sum()) * 2)) + 1
    for k in range(n + 1):
        p = a + d * k / n + 0.5
        if not go[int(p[0]), int(p[1]), int(p[2])]:
            return False
    return True


def clear_around(cubes: Cubes, been: Sequence[Sequence[float]], reach: float) -> None:
    """Unknown cubes close to where the drone was are free."""
    x, y, z = (cubes.low[i] + (np.arange(n) + 0.5) * cubes.size[i] for i, n in enumerate(cubes.state.shape))
    for p in been:
        i, j, k = (np.nonzero(np.abs(v - q) < reach)[0] for v, q in zip((x, y, z), p))
        if len(i) and len(j) and len(k):
            part = cubes.state[i[0]:i[-1] + 1, j[0]:j[-1] + 1, k[0]:k[-1] + 1]
            near = (x[i][:, None, None] - p[0]) ** 2 + (y[j][None, :, None] - p[1]) ** 2 + (z[k][None, None, :] - p[2]) ** 2 < reach ** 2
            part[near & (part == UNKNOWN)] = FREE


def may_be(cubes: Cubes, here: Sequence[int], away: float) -> np.ndarray:
    """Cubes where the middle of the drone may be."""
    size = tuple(cubes.size)
    far = lambda ok: ndimage.distance_transform_edt(np.pad(ok, 1), sampling=size)[1:-1, 1:-1, 1:-1]       # outside of the outline is solid
    solid, seen = far(cubes.state != SOLID), far(cubes.state == FREE)
    go = (solid >= away) & (seen >= UNSEEN_AWAY)
    if not go[tuple(here)]:                                            # it may always move out of where it is
        x, y, z = np.ogrid[tuple(slice(0, n) for n in go.shape)]
        near = (x - here[0]) ** 2 + (y - here[1]) ** 2 + (z - here[2]) ** 2 <= (away / CELL + 1) ** 2
        go |= near & (solid >= UNSEEN_AWAY) & (seen >= UNSEEN_AWAY)
        go[tuple(here)] = True
    return go


def _way(cubes: Cubes, go: np.ndarray, prev: np.ndarray, end: int) -> List[Tuple[float, float, float]]:
    """The cubes on the way as few straight pieces."""
    _, ny, nz = go.shape
    cells = []
    while end >= 0:
        cells.append((end // (ny * nz), (end // nz) % ny, end % nz))
        end = int(prev[end])
    cells = np.array(cells[::-1], np.int64)
    out, i = [], 0
    while i < len(cells) - 1:
        j = len(cells) - 1
        while j > i + 1 and not _straight(go, cells[i].astype(float), cells[j].astype(float)):
            j -= max(1, (j - i) // 8)
        i = max(j, i + 1)
        out.append(tuple(float(v) for v in cubes.low + (cells[i] + 0.5) * cubes.size))
    return out


def plan_home(cubes: Cubes, here: Sequence[float], home: Sequence[float]) -> Optional[Plan]:
    """The way back through known free space, or None."""
    a, b = cubes.cell(here), cubes.cell(home)
    for away in KEEP_AWAY:
        go = may_be(cubes, a, away) | may_be(cubes, b, away)
        dist, prev = _travel(go, np.array(a))
        end = (b[0] * go.shape[1] + b[1]) * go.shape[2] + b[2]
        if np.isfinite(dist[end]):
            return Plan(_way(cubes, go, prev, end), dist[end] * CELL / SPEED, 0.0, 0.0, "Coming back")
    return None


def plan_next(cubes: Cubes, here: Sequence[float], home: Sequence[float], stops: np.ndarray, left: Optional[float], seed: int = 0) -> Plan:
    """The best next place. stops: where it has paused so far (m); left: seconds until it must stand at the start again."""
    plan = Plan([], 0.0, 0.0, 0.0, "Nothing left to see")
    for away in KEEP_AWAY:
        plan = _plan(cubes, here, home, stops, left, seed, away)
        if plan.way:
            break
    return plan


def _plan(cubes: Cubes, here: Sequence[float], home: Sequence[float], stops: np.ndarray, left: Optional[float], seed: int, away: float) -> Plan:
    state = cubes.state
    a, b = cubes.cell(here), cubes.cell(home)
    go = may_be(cubes, a, away)
    _, ny, nz = go.shape
    number = lambda c: (c[:, 0] * ny + c[:, 1]) * nz + c[:, 2]
    dist, prev = _travel(go, np.array(a))
    rng = np.random.default_rng(seed)
    free = state == FREE
    touching = ndimage.binary_dilation(free)
    walls = np.argwhere((state == SOLID) & touching)
    edge = np.argwhere((state == UNKNOWN) & touching)
    block = np.ascontiguousarray(state != FREE)
    at = (np.asarray(stops, float).reshape(-1, 3) - cubes.low) / cubes.size
    count = _counts(block, at, walls + 0.5, NEED) if len(walls) else np.zeros(0, int)
    captured = float((count >= NEED).sum() / max(1, len(walls) + len(edge)))
    todo = walls[count < NEED]
    share = [1.0, 1.0]
    for q, (rows, most) in enumerate(((todo, 5000), (edge, 3000))):
        if len(rows) > most:
            share[q] = len(rows) / most
    todo, edge = (rows[rng.choice(len(rows), most, False)] if len(rows) > most else rows for rows, most in ((todo, 5000), (edge, 3000)))
    target = np.concatenate([todo, edge]) + 0.5
    weight = np.r_[np.full(len(todo), share[0]), np.full(len(edge), 0.3 * share[1])].astype(np.float32)

    step = [max(1, round((APART if max(state.shape) < 160 else 2 * APART) / v)) for v in cubes.size]
    high = [c for c in {int((h - cubes.low[1]) / cubes.size[1]) for h in HEIGHTS} if 0 < c < ny]
    spots = np.array([(x, y, z) for y in high for x in range(step[0] // 2, go.shape[0], step[0]) for z in range(step[2] // 2, nz, step[2])])
    if len(spots):                                                     # where it has paused it has seen all there is to see
        off = np.linalg.norm((spots[:, None] + 0.5 - at[None]) * cubes.size, axis=2) if len(at) else np.full((len(spots), 1), 9.0)
        way = dist[number(spots)]
        spots = spots[np.isfinite(way) & (way > 0) & (off.min(1) > 0.3)]          # 0: it is there already
    if not len(spots) or not len(target):
        return Plan([], 0.0, 0.0, captured, "Nothing left to see")
    spots = spots[np.lexsort((spots[:, 2], spots[:, 0], spots[:, 1]))]
    seconds = dist[number(spots)] * CELL / SPEED + EXTRA
    back_dist = _travel(go | may_be(cubes, b, away), np.array(b))[0]   # around the start it may be narrow
    back = back_dist[number(spots)] * CELL / SPEED + EXTRA
    gain = _gains(block, spots + 0.5, target, weight)
    if left is not None:
        gain[~(seconds + back <= left)] = 0
    best = int(np.argmax(gain / seconds))
    if gain[best] < max(3.0, 0.002 * len(walls)):
        return Plan([], 0.0, float(back_dist[number(np.array([a]))[0]] * CELL / SPEED), captured, "Nothing left to see" if left is None or left > 15 else "The time is up")
    end = int(number(spots[best:best + 1])[0])
    return Plan(_way(cubes, go, prev, end), float(seconds[best]), float(back[best]), captured, "Exploring")
