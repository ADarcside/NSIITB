"""
Namma Space: the capture folder. Phone, drone and old video all write the same thing, so one builder serves all three.

    session.json    option (phone, drone, video), name, size_m [length, width, height] or null, started_at, device;
                    solved: positions are exact already; bend: of the lens, see unbend
    poses.jsonl     one line per saved picture, in time order:
                    {"i", "t" (s), "part", "pose" (16 numbers, camera to world, column by column; null if the
                     camera did not know where it was),
                     "k" and "kd" ([fx, fy, cx, cy, w, h] of the photo and of the depth picture),
                     "move" (optional: how the camera turned, radians per second, and moved, metres per second, just then, along
                     its own axes: x right, y down, z ahead),
                     "image" and "depth" (file names, either may be null)}
    frames/*.jpg    photos, upright
    depth/*.png     16 bit, millimetres along the camera axis, 0 = unknown, same view as the photo
    marks.json      names put on places while filming (optional)

World: metres, +Y up, starting point and heading as they came. Camera: looks along -Z, +Y up, +X right.
A phone that loses its position or is locked starts again from a new origin: that is a new part (0, 1, 2 ...).
A line is written only after its files, so a recording that is cut off in the middle stays usable.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

OPTIONS = ("phone", "drone", "video")
MAX_UNPACKED = 8 * 1024 ** 3


class CaptureError(Exception):
    """The recording cannot be used; the message says why."""


def read_picture(path: Union[str, Path], how: int = cv2.IMREAD_COLOR) -> Optional[np.ndarray]:
    """As cv2.imread, which on Windows cannot open files in folders with other than English letters. None if it is no picture."""
    try:
        raw = np.fromfile(str(path), np.uint8)
        return cv2.imdecode(raw, how) if len(raw) else None
    except (OSError, cv2.error):
        return None


class Frame(NamedTuple):
    i: int
    t: float
    part: int
    pose: Optional[np.ndarray]            # 4x4, camera to world; None if unknown
    k: Optional[np.ndarray]               # fx, fy, cx, cy, w, h of the photo
    kd: Optional[np.ndarray]              # the same for the depth picture
    image: Optional[Path]
    depth: Optional[Path]
    stretch: Optional[np.ndarray] = None  # smooth correction of the depth picture, see pipeline/live/align.py
    bend: float = 0.0                     # how much the lens bends straight lines, see unbend
    move: Optional[np.ndarray] = None     # turn and way per second at that moment, if the phone said so

    def read_depth(self) -> Optional[np.ndarray]:
        """Metres, 0 = unknown."""
        d = read_picture(self.depth, cv2.IMREAD_UNCHANGED) if self.depth else None
        if d is None or d.ndim != 2:
            return None
        d = d.astype(np.float32) / 1000.0
        return d if self.stretch is None else d * depth_factor(self.stretch, *d.shape)

    def read_image(self) -> Optional[np.ndarray]:
        """Colours in the order red, green, blue."""
        b = read_picture(self.image) if self.image else None
        if b is None:
            return None
        b = cv2.cvtColor(b, cv2.COLOR_BGR2RGB)
        return b if abs(self.bend) < 0.0015 or self.k is None else unbend(b, self.k, self.bend)


@lru_cache(maxsize=4)
def _lens_maps(w: int, h: int, fx: float, fy: float, cx: float, cy: float, bend: float) -> Tuple[np.ndarray, np.ndarray]:
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    x, y = (x + 0.5 - cx) / fx, (y + 0.5 - cy) / fy
    want = np.sqrt(x * x + y * y)
    r = want.copy()
    for _ in range(6):                                                 # r (1 + bend r r) = want
        r -= (r * (1 + bend * r * r) - want) / (1 + 3 * bend * r * r)
    share = np.where(want > 1e-6, r / np.maximum(want, 1e-6), 1)
    return cv2.convertMaps((x * share * fx + cx - 0.5).astype(np.float32), (y * share * fy + cy - 0.5).astype(np.float32), cv2.CV_16SC2)


def unbend(img: np.ndarray, k: Sequence[float], bend: float) -> np.ndarray:
    """The photo as a lens without distortion shows it. A detail at distance r from the middle (in focal lengths) belongs at
    r (1 + bend r r)."""
    a, b = _lens_maps(img.shape[1], img.shape[0], *(round(float(v), 3) for v in k[:4]), round(float(bend), 5))
    return cv2.remap(img, a, b, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def depth_factor(row: np.ndarray, h: int, w: int) -> np.ndarray:
    """What to multiply a depth picture with: c0 + c1 x + c2 y + c3 xx + c4 xy + c5 yy, x and y from -1 to 1."""
    y, x = np.mgrid[0:h, 0:w]
    x, y = (x + 0.5) / w * 2 - 1, (y + 0.5) / h * 2 - 1
    return (row[0] + row[1] * x + row[2] * y + row[3] * x * x + row[4] * x * y + row[5] * y * y).astype(np.float32)


def new_id(kind: str = "cap") -> str:
    return kind + "_" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(12))


class Writer:
    """Makes a capture folder, one picture at a time. An existing folder is continued, never overwritten."""

    def __init__(self, folder: Union[str, Path], option: str, name: str, size: Optional[Sequence[float]] = None,
                 device: str = "", capture_id: Optional[str] = None, **more: Any) -> None:
        if option not in OPTIONS:
            raise CaptureError(f"unknown option {option}")
        self.folder = Path(folder)
        for sub in ("frames", "depth"):
            (self.folder / sub).mkdir(parents=True, exist_ok=True)
        self.info = dict(schema_version=1, capture_id=capture_id or new_id(), option=option, name=name,
                         size_m=[float(v) for v in size] if size else None,
                         started_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), device=device, **more)
        old, self.count, self.known = self.folder / "poses.jsonl", 0, set()
        if old.exists():
            before = Session(self.folder, strict=False)
            self.info.update({k: before.info[k] for k in ("capture_id", "started_at") if k in before.info})
            self.count, self.known = before.last, {f.i for f in before.frames}
            if old.stat().st_size and not old.read_bytes().endswith(b"\n"):
                with open(old, "a", encoding="utf-8") as f:            # a line cut off by a crash
                    f.write("\n")
        self.save_info()
        self._lines = open(old, "a", encoding="utf-8")
        self._lock = threading.Lock()                                  # pictures may arrive on several connections at once

    def save_info(self, **more: Any) -> None:
        self.info.update(more)
        write_whole(self.folder / "session.json", json.dumps(self.info, indent=2, ensure_ascii=False))

    def add(self, t: float, pose: Optional[np.ndarray], image: Union[bytes, np.ndarray, None] = None, k: Optional[Sequence[float]] = None,
            depth: Union[bytes, np.ndarray, None] = None, kd: Optional[Sequence[float]] = None, part: int = 0,
            i: Optional[int] = None, move: Optional[Sequence[float]] = None) -> int:
        """image: JPEG bytes or an RGB array; depth: PNG bytes or metres. i: the sender's own number of the picture; the same
        number again (sent twice over a bad connection) changes nothing."""
        if image is not None and not isinstance(image, bytes):
            image = cv2.imencode(".jpg", cv2.cvtColor(image, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()
        if depth is not None and not isinstance(depth, bytes):
            mm = np.clip(np.round(np.nan_to_num(depth) * 1000), 0, 65535).astype(np.uint16)
            depth = cv2.imencode(".png", mm, [cv2.IMWRITE_PNG_COMPRESSION, 1])[1].tobytes()
        with self._lock:
            if i is None:
                i = self.count + 1
            elif i in self.known:
                return i
            self.known.add(i)
            self.count = max(self.count, i)
        img, dep = f"frames/{i:06d}.jpg" if image else None, f"depth/{i:06d}.png" if depth else None
        if image:
            (self.folder / img).write_bytes(image)
        if depth:
            (self.folder / dep).write_bytes(depth)
        line = dict(i=i, t=round(float(t), 3), part=int(part),
                    pose=None if pose is None else [round(float(v), 6) for v in np.asarray(pose).T.ravel()],
                    k=_short(k), kd=_short(kd), image=img, depth=dep)
        if move is not None:
            line["move"] = [round(float(v), 4) for v in move]
        with self._lock:
            self._lines.write(json.dumps(line) + "\n")
            self._lines.flush()
        return i

    def close(self, **more: Any) -> None:
        if not self._lines.closed:
            self._lines.close()
            self.save_info(frames=len(self.known), done=True, **more)


class Session:
    """Reads a capture folder. Lines that are cut off or whose files are missing are left out."""

    def __init__(self, folder: Union[str, Path], strict: bool = True) -> None:
        self.folder = Path(folder)
        try:
            self.info: Dict[str, Any] = json.loads((self.folder / "session.json").read_text(encoding="utf-8"))
            if not isinstance(self.info, dict):
                raise ValueError
        except (OSError, ValueError):
            self.info = dict(option="phone", name=self.folder.name, size_m=None)
        self.name = str(self.info.get("name") or self.folder.name)
        self.size = self.info.get("size_m") or None
        self.option = self.info.get("option", "phone")
        self.frames: List[Frame] = []
        self.last = 0                                                  # highest picture number used so far
        path = self.folder / "poses.jsonl"
        if not path.is_file():
            raise CaptureError(f"{self.folder.name}: no poses.jsonl, so nothing was recorded here")
        for text in path.read_text(encoding="utf-8", errors="replace").splitlines():
            f = self._line(text)
            if f:
                self.frames.append(f)
        self.frames.sort(key=lambda f: f.i)                            # several connections may finish out of order
        if strict and not self.frames:
            raise CaptureError(f"{self.folder.name}: the recording is empty")

    def _line(self, text: str) -> Optional[Frame]:
        try:
            v = json.loads(text)
            self.last = max(self.last, int(v["i"]))
            pose = None
            if v.get("pose") is not None:
                pose = np.array(v["pose"], float).reshape(4, 4).T
                if not np.isfinite(pose).all() or abs(np.linalg.det(pose[:3, :3]) - 1) > 0.02:
                    return None
            files = {}
            for key, cam in (("image", "k"), ("depth", "kd")):
                path = self.folder / v[key] if v.get(key) and v.get(cam) else None
                if path and (self.folder.resolve() not in path.resolve().parents or not path.is_file() or not path.stat().st_size):
                    path = None
                files[key] = (path, np.array(v[cam], float) if path else None)
            (image, k), (depth, kd) = files["image"], files["depth"]
            if image is None and depth is None:
                return None
            move = np.array(v["move"], float) if v.get("move") is not None else None
            if move is not None and (move.shape != (6,) or not np.isfinite(move).all()):
                move = None
            return Frame(int(v["i"]), float(v["t"]), int(v.get("part", 0)), pose, k, kd, image, depth, None, float(self.info.get("bend") or 0), move)
        except (ValueError, KeyError, TypeError):
            return None

    def placed(self) -> List[Frame]:
        return [f for f in self.frames if f.pose is not None]

    def with_depth(self) -> Iterator[Frame]:
        return (f for f in self.frames if f.depth and f.pose is not None)

    def with_image(self) -> Iterator[Frame]:
        return (f for f in self.frames if f.image and f.pose is not None)

    def marks(self) -> List[Dict[str, Any]]:
        try:
            rows = json.loads((self.folder / "marks.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        good = []
        for r in rows if isinstance(rows, list) else []:
            try:
                p = np.array(r["position"], float)
                if p.shape == (3,) and np.isfinite(p).all() and str(r["name"]).strip():
                    good.append(dict(r, name=str(r["name"]).strip(), position=p.tolist()))
            except (KeyError, TypeError, ValueError):
                continue
        return good


def unpack(zip_path: Union[str, Path], into: Union[str, Path]) -> Path:
    """A recording saved on the phone as one .zip. Only the files of a capture folder are taken out."""
    into = Path(into)
    wanted = re.compile(r"(?:^|/)(session\.json|poses\.jsonl|marks\.json|frames/[\w-]+\.jpg|depth/[\w-]+\.png)$")
    with zipfile.ZipFile(zip_path) as z:
        items = [(e, m.group(1)) for e in z.infolist() for m in [wanted.search(e.filename)] if m]
        if not any(name == "poses.jsonl" for _, name in items):
            raise CaptureError("This .zip is not a Namma Space recording")
        if sum(e.file_size for e, _ in items) > MAX_UNPACKED:
            raise CaptureError("This .zip is too large")
        for e, name in items:
            out = into / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(e))
    return into


def write_whole(path: Path, text: str) -> None:
    """Never leaves half a file behind."""
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    for left in range(40, -1, -1):
        try:
            tmp.replace(path)
            return
        except PermissionError:                                        # Windows, while somebody reads it
            if not left:
                raise
            time.sleep(0.05)


def _short(k: Optional[Sequence[float]]) -> Optional[List[float]]:
    return None if k is None else [round(float(v), 3) for v in k]
