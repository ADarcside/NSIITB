"""Namma Space: a room seen from above, for the list of rooms and the Fix page."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

import cv2
import numba as nb
import numpy as np

from pipeline import scan as sc


@nb.njit(cache=True)
def _paint(order, u, v, r, rgb, out):
    h, w = out.shape[0], out.shape[1]
    for q in range(len(order)):                                        # low things first, so that high ones cover them
        i = order[q]
        for y in range(max(0, int(v[i] - r[i] + 0.5)), min(h, int(v[i] + r[i] + 0.5) + 1)):
            for x in range(max(0, int(u[i] - r[i] + 0.5)), min(w, int(u[i] + r[i] + 0.5) + 1)):
                out[y, x, 0], out[y, x, 1], out[y, x, 2] = rgb[i, 0], rgb[i, 1], rgb[i, 2]


def in_room(scene: Path, file: str = "full.spz") -> Tuple[sc.Splats, np.ndarray, float]:
    """The splats of a scene with their places in the room, the matrix from the file to the room, and its scale."""
    manifest = json.loads((scene / "manifest.json").read_text(encoding="utf-8"))
    m = np.array(manifest["transform"]["world_from_splat"], float).reshape(4, 4).T
    s = sc.unpack(sc.load_packed(scene / file))
    s["world"] = s["xyz"] @ m[:3, :3].T + m[:3, 3]
    return s, m, float(np.cbrt(np.linalg.det(m[:3, :3])))


def from_above(scene: Path, ppm: int = 100, below: float = 2.0) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Picture (red, green, blue) and where it lies: pixel = (x - x0) * ppm, (z - z0) * ppm."""
    b = json.loads((scene / "manifest.json").read_text(encoding="utf-8"))["bounds"]
    big = sc.count_splats(scene / "full.spz") > 2_000_000 and (scene / "lite.spz").is_file()
    s, _, scale = in_room(scene, "lite.spz" if big else "full.spz")
    x0, z0 = b["minX"] - 0.45, b["minZ"] - 0.45
    w, h = int((b["maxX"] - x0 + 0.45) * ppm), int((b["maxZ"] - z0 + 0.45) * ppm)
    p = s["world"]
    keep = (s["alpha"] > 0.3) & (p[:, 1] < below) & (p[:, 1] > -0.15)
    p, rgb = p[keep], (s["rgb"][keep] * 255).astype(np.uint8)
    size = np.sort(s["size"][keep], axis=1)[:, 1] * scale * ppm
    out = np.full((h, w, 3), 24, np.uint8)
    _paint(np.argsort(p[:, 1]).astype(np.int64), (p[:, 0] - x0) * ppm, (p[:, 2] - z0) * ppm, np.clip(size * 1.2, 0.5, 6), rgb, out)
    return out, dict(x0=x0, z0=z0, ppm=ppm, w=w, h=h)


def picture(scene: Path) -> Path:
    """The same as a file next to the scene, made again when the scene has changed."""
    out = scene / "plan.jpg"
    if not out.is_file() or out.stat().st_mtime < (scene / "manifest.json").stat().st_mtime:
        img, where = from_above(scene)
        (scene / "plan.json").write_text(json.dumps(where), encoding="utf-8")
        ok, data = cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 85])
        out.write_bytes(data.tobytes())
    return out
