"""
Namma Space: names for the large things in a room, found by shape and size alone. No model, no internet.

A level surface of the right height and size is a bed or a table; a tall flat front that stands off the wall is a cupboard. Names carry a question mark until somebody confirms them (Fix page) or puts them there (MARK button on the phone).
Things that fit no rule are given with their size only, because one wrong name does more harm than ten missing ones.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

CELL = 0.05
DEEP = 0.40                               # a table is at least this deep
# name, height of the top (m), long side, short side, share of the rectangle that must be there, other words for the search
LEVEL = (
    ("Bed", (0.30, 0.68), (1.55, 2.30), (0.60, 1.35), 0.55, ["sleep", "cot", "bunk", "mattress"]),
    ("Upper bunk", (1.25, 1.90), (1.55, 2.30), (0.60, 1.35), 0.50, ["bed", "bunk bed", "sleep"]),
    ("Table", (0.64, 0.92), (0.45, 2.20), (0.32, 1.10), 0.60, ["desk", "study"]),
)


def find(xyz: np.ndarray, normal: np.ndarray, room: Sequence[float], voxel: float) -> List[Dict[str, Any]]:
    """Things in a room whose surface is given as evenly spread points (room frame: floor y = 0, centre x = z = 0).
    Each: name, x, z, length, width, turn (degrees), y0, y1, sure (0 to 1), aliases."""
    l, w, h = room
    out: List[Dict[str, Any]] = []
    if l * w > 70 or min(l, w) < 2.0:                                  # in halls and corridors the same shapes are seats, steps and rails
        return out
    n = (int(np.ceil(l / CELL)) + 2, int(np.ceil(w / CELL)) + 2)
    cell = lambda p: tuple(np.floor((p[:, [0, 2]] + [l / 2, w / 2]) / CELL).astype(int).clip(0, [n[0] - 1, n[1] - 1]).T)
    full = max(1.0, (CELL / voxel) ** 2)                               # points on one cell of a solid level surface

    level = (normal[:, 1] > 0.8) & (xyz[:, 1] > 0.25) & (xyz[:, 1] < min(2.0, h - 0.4))
    p = xyz[level]
    taken = np.zeros(n, bool)
    for name, (lo, hi), long, short, solid, words in LEVEL:
        best: List[Tuple[float, Dict[str, Any], np.ndarray]] = []
        for y in np.arange(lo, hi + 0.001, 0.05):
            q = p[np.abs(p[:, 1] - y) < 0.075]
            if len(q) < 30:
                continue
            count = np.zeros(n, np.float32)
            np.add.at(count, cell(q), 1)
            mask = (count > 0.35 * full).astype(np.uint8)
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            k, part, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
            for g in range(1, k):
                if stats[g, cv2.CC_STAT_AREA] * CELL ** 2 < 0.5 * long[0] * short[0]:
                    continue
                i = np.stack(np.nonzero(part == g), 1).astype(np.float32)
                (cx, cz), (a, b), turn = cv2.minAreaRect(i)
                a, b = (a + 1) * CELL, (b + 1) * CELL
                if a < b:
                    a, b, turn = b, a, turn + 90
                fill = len(i) * CELL ** 2 / (a * b)
                if not (long[0] <= a <= long[1] and short[0] <= b <= short[1] and fill >= solid):
                    continue
                top = float(np.median(q[part[cell(q)] == g, 1]))
                if name == "Bed" and top > 0.6 and b < 0.75:           # as high as a desk and no wider: two desks side by side
                    continue
                item = dict(name=name, x=float((cx + 0.5) * CELL - l / 2), z=float((cz + 0.5) * CELL - w / 2), length=float(a),
                            width=float(b), turn=float(turn % 180), y0=0.0 if name != "Upper bunk" else top - 0.3, y1=top,
                            sure=float(min(1, fill)), aliases=words)
                best.append((len(i) * fill, item, part == g))
        for _, item, where in sorted(best, key=lambda t: -t[0]):
            if name != "Upper bunk" and ((taken & where).sum() > 0.3 * where.sum() or any(
                    o["name"] == "Bed" and inside(o, item["x"], item["z"], 0.1) for o in out)):
                continue                                               # it lies on a bed, or something else stands there already
            if any(o["name"] == name and np.hypot(o["x"] - item["x"], o["z"] - item["z"]) < 0.5 * min(o["length"], item["length"]) for o in out):
                continue
            out.append(item)
            if name != "Upper bunk":
                taken |= cv2.dilate(where.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    tall = [c for c in cupboards(xyz, normal, room, voxel)
            if not any(inside(o, c["x"], c["z"], -0.1) for o in out if o["name"] == "Bed")]
    out = [o for o in join(out) if o["name"] != "Table" or (o["width"] >= DEEP and not any(inside(c, o["x"], o["z"]) for c in tall))]
    out += tall                                                        # a shelf, a window sill and a board in a cupboard are no tables
    # a lower bed under an upper one is one bunk bed
    for up in [o for o in out if o["name"] == "Upper bunk"]:
        low = [o for o in out if o["name"] == "Bed" and np.hypot(o["x"] - up["x"], o["z"] - up["z"]) < 0.5]
        if low:
            low[0].update(name="Bunk bed", y1=up["y1"], aliases=LEVEL[1][5] + ["bed"])
            out.remove(up)
    return number(out)


def inside(o: Dict[str, Any], x: float, z: float, more: float = 0.0) -> bool:
    a = np.radians(o["turn"])
    dx, dz = x - o["x"], z - o["z"]
    return bool(abs(dx * np.cos(a) + dz * np.sin(a)) < o["length"] / 2 + more and abs(-dx * np.sin(a) + dz * np.cos(a)) < o["width"] / 2 + more)


def join(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A table with a pile on one half looks like two: put neighbours of almost the same height together."""
    out: List[Dict[str, Any]] = []
    for item in sorted(items, key=lambda o: -o["length"] * o["width"]):
        near = [o for o in out if o["name"] == item["name"] == "Table" and abs(o["y1"] - item["y1"]) < 0.16
                and inside(o, item["x"], item["z"], 0.2 + item["width"] / 2)]
        if not near:
            out.append(item)
            continue
        o = near[0]
        box = np.concatenate([corners(o), corners(item)]).astype(np.float32)
        (cx, cz), (a, b), turn = cv2.minAreaRect(box)
        if max(a, b) > 2.2:
            out.append(item)
            continue
        if a < b:
            a, b, turn = b, a, turn + 90
        o.update(x=float(cx), z=float(cz), length=float(a), width=float(b), turn=float(turn % 180), y1=min(o["y1"], item["y1"]))
    return out


def corners(o: Dict[str, Any]) -> np.ndarray:
    a = np.radians(o["turn"])
    u, v = np.array([np.cos(a), np.sin(a)]) * o["length"] / 2, np.array([-np.sin(a), np.cos(a)]) * o["width"] / 2
    return np.array([o["x"], o["z"]]) + np.array([u + v, u - v, -u - v, v - u])


def cupboards(xyz: np.ndarray, normal: np.ndarray, room: Sequence[float], voxel: float) -> List[Dict[str, Any]]:
    """Tall flat fronts, at least 25 cm and at most a metre in front of the wall behind them."""
    out = []
    for axis, side in ((0, 1), (0, -1), (2, 1), (2, -1)):              # front faces +x, -x, +z, -z
        half, along = room[0 if axis == 0 else 1] / 2, 2 - axis
        reach = room[1 if axis == 0 else 0] / 2
        off = half + side * xyz[:, axis]                               # distance from the wall behind
        on = (normal[:, axis] * side > 0.8) & (off > 0.25) & (off < 1.0) & (xyz[:, 1] > 0.2) & (xyz[:, 1] < 2.0)
        if on.sum() < 200:
            continue
        hist = np.histogram(off[on], bins=np.arange(0.25, 1.04, 0.04))[0]
        for b in np.argsort(-hist)[:3]:
            d = 0.27 + 0.04 * b
            q = xyz[on & (np.abs(off - d) < 0.06)]
            u, v = ((q[:, along] + reach) / 0.1).astype(int), (q[:, 1] / 0.1).astype(int)
            grid = np.zeros((int(2 * reach / 0.1) + 2, 21), np.float32)
            ok = (u >= 0) & (u < len(grid)) & (v < 21)
            np.add.at(grid, (u[ok], v[ok]), 1)
            tall = ((grid[:, 3:18] > 0.3 * (0.1 / voxel) ** 2).mean(1) > 0.6).astype(np.uint8)
            tall = cv2.morphologyEx(tall[None], cv2.MORPH_CLOSE, np.ones((1, 4), np.uint8))[0]
            k, part, stats, _ = cv2.connectedComponentsWithStats(tall[None], connectivity=4)
            for g in range(1, k):
                a, width = stats[g, cv2.CC_STAT_LEFT] * 0.1 - reach, stats[g, cv2.CC_STAT_WIDTH] * 0.1
                if not 0.45 <= width <= 3.2:
                    continue
                c = [0.0, 0.0]
                c[0 if axis == 0 else 1] = side * (d / 2 - half)
                c[1 if axis == 0 else 0] = a + width / 2
                if any(np.hypot(o["x"] - c[0], o["z"] - c[1]) < 0.5 for o in out):
                    continue
                out.append(dict(name="Cupboard", x=float(c[0]), z=float(c[1]), length=float(width), width=float(d),
                                turn=0.0 if axis == 2 else 90.0, y0=0.0, y1=2.0, sure=0.7,
                                aliases=["almirah", "wardrobe", "closet", "locker"]))
    return out


def number(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Bed, Bed -> Bed 1, Bed 2, along the room."""
    out = sorted(items, key=lambda o: (o["name"], round(o["x"], 1), o["z"]))
    for name in {o["name"] for o in out}:
        same = [o for o in out if o["name"] == name]
        if len(same) > 1:
            for i, o in enumerate(same, 1):
                o["name"] = f"{name} {i}"
    return out


def as_places(items: Sequence[Dict[str, Any]], marks: Sequence[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
    """For pois.json: found things with a question mark, marks set by a person without one."""
    out = []
    for o in items:
        out.append(dict(name=o["name"] + ("" if o.get("confirmed") else "?"), category="furniture", aliases=list(o.get("aliases", [])),
                        position=dict(x=round(o["x"], 3), y=round(min(1.9, o["y1"] + 0.25), 3), z=round(o["z"], 3)), yaw_deg=0))
    for m in marks:
        x, y, z = m["position"]
        out.append(dict(name=str(m["name"])[:60], category="exit" if "door" in str(m["name"]).lower() else "place",
                        aliases=["way out", "exit"] if "door" in str(m["name"]).lower() else [],
                        position=dict(x=round(float(x), 3), y=round(min(1.9, max(0.8, float(y))), 3), z=round(float(z), 3)), yaw_deg=0))
    return out
