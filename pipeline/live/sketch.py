"""
Namma Space: a room that can be entered within a minute after a film was chosen, before anything is measured.

A plain room of the size from the tape. The sharpest pictures of the film hang on its walls in the order they were filmed, so
people can already talk about the place. It says SKETCH and NOT MEASURED on the floor and on every wall, and it has no places,
so the viewer offers no routes and no distances. The measured room takes its place later, under the same address.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from pipeline import scan as sc
from pipeline.live.session import read_picture

FINE, COARSE = 0.012, 0.04                # size of a splat on the pictures and on plain walls (m)
PAPER, INK, STRIPE = (206, 208, 212), (70, 72, 78), (232, 140, 40)
USUAL = (5.0, 4.0, 2.8)                   # when nobody gave a size


def choose(files: Sequence[Path], count: int) -> List[np.ndarray]:
    """The sharpest picture from each stretch of the film."""
    out = []
    for group in np.array_split(np.arange(len(files)), min(count, len(files))):
        best: Tuple[float, Optional[np.ndarray]] = (-1.0, None)
        for i in group[:: max(1, len(group) // 5)]:
            img = read_picture(files[i])
            if img is None:
                continue
            small = cv2.resize(img, None, fx=480 / max(img.shape[:2]), fy=480 / max(img.shape[:2]), interpolation=cv2.INTER_AREA)
            sharp = float(cv2.Laplacian(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), cv2.CV_32F).var())
            if sharp > best[0]:
                best = (sharp, img)
        if best[1] is not None:
            out.append(cv2.cvtColor(best[1], cv2.COLOR_BGR2RGB))
    return out


def _text(sheet: np.ndarray, words: str, at: Tuple[float, float], height: float, px: float, colour: Tuple[int, int, int] = INK) -> None:
    scale = height / px / 21
    (w, h), _ = cv2.getTextSize(words, cv2.FONT_HERSHEY_SIMPLEX, scale, max(1, round(scale * 2.4)))
    cv2.putText(sheet, words, (round(at[0] / px - w / 2), round(at[1] / px + h / 2)), cv2.FONT_HERSHEY_SIMPLEX, scale, colour,
                max(1, round(scale * 2.4)), cv2.LINE_AA)


def wall(width: float, height: float, photos: Sequence[np.ndarray], px: float) -> np.ndarray:
    sheet = np.full((round(height / px), round(width / px), 3), PAPER, np.uint8)
    space = width / max(1, len(photos))
    for i, img in enumerate(photos):
        s = min(0.9 * space / img.shape[1], (height - 0.75) / img.shape[0], 2.4 / max(img.shape[:2]))
        w, h = max(1, round(img.shape[1] * s / px)), max(1, round(img.shape[0] * s / px))
        x, y = round((i + 0.5) * space / px - w / 2), round((height - 0.62) / 2 / px - h / 2 + 0.12 / px)
        y = max(round(0.2 / px), y)
        cv2.rectangle(sheet, (x - 3, y - 3), (x + w + 2, y + h + 2), INK, -1)
        sheet[y:y + h, x:x + w] = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)[: sheet.shape[0] - y, : sheet.shape[1] - x]
    y = round((height - 0.36) / px)
    cv2.rectangle(sheet, (0, y), (sheet.shape[1], round((height - 0.12) / px)), STRIPE, -1)
    _text(sheet, "SKETCH - NOT MEASURED", (width / 2, height - 0.24), 0.13, px, (20, 20, 22))
    return sheet


def tiles(sheet: np.ndarray, corner: Sequence[float], right: Sequence[float], down: Sequence[float], px: float) -> sc.Splats:
    """A picture as flat splats. corner: top left; right and down: directions of its sides."""
    h, w = sheet.shape[:2]
    v, u = np.mgrid[0:h, 0:w]
    r, d = np.array(right, float), np.array(down, float)
    xyz = np.array(corner, float) + (u.reshape(-1, 1) + 0.5) * px * r + (v.reshape(-1, 1) + 0.5) * px * d
    from scipy.spatial.transform import Rotation
    q = Rotation.from_matrix(np.stack([r, d, np.cross(r, d)], 1)).as_quat()
    rgb = sheet.reshape(-1, 3) / 255.0
    return dict(xyz=xyz, alpha=np.full(len(xyz), 0.97), f0=(rgb - 0.5) / sc.C0, rgb=rgb,
                size=np.tile([0.62 * px, 0.62 * px, 0.003], (len(xyz), 1)), quat=np.tile(q, (len(xyz), 1)))


def room(photos: Sequence[np.ndarray], size: Sequence[float], fine: float = FINE) -> sc.Splats:
    l, w, h = size
    share = np.array([l, w, l, w]) / (2 * (l + w))
    cut = np.round(np.r_[0, np.cumsum(share)] * len(photos)).astype(int)
    sides = [((-l / 2, h, -w / 2), (1, 0, 0), l), ((l / 2, h, -w / 2), (0, 0, 1), w), ((l / 2, h, w / 2), (-1, 0, 0), l), ((-l / 2, h, w / 2), (0, 0, -1), w)]
    parts = [tiles(wall(long, h, photos[cut[i]:cut[i + 1]], fine), corner, right, (0, -1, 0), fine) for i, (corner, right, long) in enumerate(sides)]
    floor = np.full((round(w / COARSE), round(l / COARSE), 3), (176, 178, 182), np.uint8)
    for m in range(1, int(max(l, w))):                                 # a line every metre
        floor[:, min(floor.shape[1] - 1, round(m / COARSE))] = (158, 160, 164)
        floor[min(floor.shape[0] - 1, round(m / COARSE))] = (158, 160, 164)
    _text(floor, "SKETCH", (l / 2, w / 2 - 0.3), 0.5, COARSE)
    _text(floor, "NOT MEASURED", (l / 2, w / 2 + 0.4), 0.3, COARSE)
    parts.append(tiles(floor, (-l / 2, 0, -w / 2), (1, 0, 0), (0, 0, 1), COARSE))
    parts.append(tiles(np.full_like(floor, 232), (-l / 2, h, w / 2), (1, 0, 0), (0, 0, -1), COARSE))
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}


def write(files: Sequence[Path], site: Union[str, Path], key: str, name: str, size: Optional[Sequence[float]], kind: str = "Room") -> Path:
    """Puts the sketch into the site. Returns the scene folder."""
    size = [float(v) for v in size or USUAL]
    photos = choose(files, int(np.clip(round((size[0] + size[1]) * 2 / 1.7), 8, 18)))
    full = room(photos, size)
    y, x = np.mgrid[0:int(size[1] / 0.1), 0:int(size[0] / 0.1)]        # nothing stands in it: the whole floor is free
    flat = np.stack([(x.ravel() + 0.5) * 0.1 - size[0] / 2, np.zeros(x.size), (y.ravel() + 0.5) * 0.1 - size[1] / 2], 1)
    world, alpha = sc.fill_in(full, np.eye(4), 1.0, size)
    fmap = sc.floor_map(np.concatenate([world, flat]), np.concatenate([alpha, np.ones(len(flat))]), size)
    out = sc.write_scene(site, key, name, kind, full, sc.Fit(np.eye(4), 1.0, np.array(size), 0.0, None, ""), fmap, lite=room(photos, size, 0.03), pois=[])
    (out / "build.json").write_text(json.dumps(dict(
        name=name, option="video", sketch=True, size_m=size, things=[],
        note="A sketch: pictures from the film on the walls of a plain room. Nothing is measured yet."), indent=1), encoding="utf-8")
    return out
