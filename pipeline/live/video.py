"""
Namma Space: an ordinary video becomes a capture folder, so the same builder makes the room (pipeline/live/scene.py).

    film -> sharp pictures, more of them where the camera turned fast
         -> where the camera was, from the pictures alone (pipeline/live/track.py)
         -> upright and in metres, with the size of the room from the tape
         -> depth pictures (pipeline/live/stereo.py)

Runs on the processor only. A film that cannot be measured still gives a sketch of the room (pipeline/live/sketch.py).
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from pipeline import scan as sc
from pipeline.live import stereo
from pipeline.live.film import normal, open_film
from pipeline.live.livemap import LiveMap
from pipeline.live.session import CaptureError, Session, Writer, read_picture, unbend
from pipeline.live.track import Track, follow

Log = Callable[[str], None]
FILMS = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".3gp")
SIZE = 1280                               # pictures are kept at this size (long side)
MOST, MOST_LONG = 360, 900                # pictures at most, from a short and from a long film
LONG_FILM = 200.0                         # seconds
MOST_DEPTH, MORE_DEPTH = 150, 400         # depth pictures: always, and as long as there is time
SPARE = 300.0                             # seconds that depth may take before no more pictures are started
SOURCES = 6                               # photos that each depth picture is made with
FOOT = 0.3048
HELD_AT = 1.45                            # usual height of a phone while filming, when nobody measured the room


class Picture(NamedTuple):
    t: float
    file: Path


# ---------- pictures ----------

def pictures(film: Union[str, Path], into: Path, log: Log = lambda text: None) -> List[Picture]:
    """Takes sharp pictures out of a film: from a short one a new picture whenever the view has moved, from a long one (filmed
    slowly, as the capture rules say) at even distances, without reading all of it."""
    film, copy = Path(film), None
    if not _opens(film):                                               # a folder with letters that OpenCV cannot read
        copy = Path(tempfile.mkdtemp()) / ("film" + film.suffix.lower())
        shutil.copyfile(film, copy)
        film = copy
    into.mkdir(parents=True, exist_ok=True)
    try:
        cap, _ = open_film(film)
        if not cap.isOpened():
            raise CaptureError("This film cannot be opened. Save it as .mp4 (H.264) and try again")
        rate, frames = cap.get(cv2.CAP_PROP_FPS) or 30.0, cap.get(cv2.CAP_PROP_FRAME_COUNT)
        del cap
        rate = rate if 1 < rate < 250 else 30.0
        seconds = frames / rate if frames > 0 else 0.0
        out = _long(film, into, seconds) if seconds > LONG_FILM else _short(film, into, rate)
    finally:
        if copy:
            shutil.rmtree(copy.parent, ignore_errors=True)
    log(f"{len(out)} pictures from {out[-1].t if out else 0:.0f} s of film")
    return out


def _opens(film: Path) -> bool:
    cap = cv2.VideoCapture(str(film))
    ok = cap.isOpened()
    cap.release()
    return ok


def _sharp(img: np.ndarray) -> float:
    s = 640 / max(img.shape[:2])
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), cv2.CV_32F).var())


def _keep(img: np.ndarray, file: Path, how: int) -> None:
    s = SIZE / max(img.shape[:2])
    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    file.write_bytes(cv2.imencode(".jpg", normal(img, how), [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes())


def _long(film: Path, into: Path, seconds: float) -> List[Picture]:
    """One picture for each of many places in the film: the sharpest of three that follow each other. Several readers at once."""
    count = int(min(MOST_LONG, 2.0 * seconds))
    times = (np.arange(count) + 0.5) * seconds / count
    readers = max(1, min(6, os.cpu_count() or 1))

    def read(part: np.ndarray) -> List[Picture]:
        out, (cap, how) = [], open_film(film)
        try:
            for i in part:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(times[i]) * 1000)
                best: Tuple[float, Optional[np.ndarray]] = (-1.0, None)
                for _ in range(3):
                    ok, img = cap.read()
                    if not ok:
                        break
                    sharp = _sharp(img)
                    if sharp > best[0]:
                        best = (sharp, img)
                if best[1] is not None:
                    file = into / f"{i + 1:06d}.jpg"
                    _keep(best[1], file, how)
                    out.append(Picture(float(times[i]), file))
        finally:
            del cap
        return out
    with ThreadPoolExecutor(readers) as pool:
        return [p for part in pool.map(read, np.array_split(np.arange(count), readers)) for p in part]


def _short(film: Path, into: Path, rate: float, share: float = 0.07) -> List[Picture]:
    """A new picture whenever the view has moved by a part of the picture, or after 0.6 s."""
    cap, how = open_film(film)
    skip = max(1, round(rate / 12))
    out: List[Tuple[Picture, float]] = []
    before: Optional[np.ndarray] = None
    since, waiting, i, last = 0.0, [], -1, -1e9                        # way since the last picture; candidates: sharpness, time, picture
    try:
        while cap.grab():
            i += 1
            if i % skip:
                continue
            ok, img = cap.retrieve()
            if not ok:
                continue
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 or i / rate
            t = t if t > (out[-1][0].t if out else -1) else i / rate
            s = 160 / max(img.shape[:2])
            small = cv2.cvtColor(cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.float32)
            if before is not None and before.shape == small.shape:
                (dx, dy), sure = cv2.phaseCorrelate(before, small, _window(small.shape))
                since += min(0.3, float(np.hypot(dx, dy)) / 160) if sure > 0.05 else 0.04
            before = small
            waiting = [*waiting, (_sharp(img), t, since, img)][-6:]
            if not out or since >= share or t - last >= 0.6:
                late = [w for w in waiting if w[2] >= 0.6 * since] or waiting[-1:]
                _, at, way, img = max(late, key=lambda w: w[0])
                file = into / f"{len(out) + 1:06d}.jpg"
                _keep(img, file, how)
                out.append((Picture(at, file), way))
                since, last = since - way, at
                waiting = [(a, b, c - way, d) for a, b, c, d in waiting if b > at]
    finally:
        del cap
    if len(out) > MOST:                                                # leave out those that moved least
        way = np.cumsum([w + 0.01 for _, w in out])
        keep = np.unique(np.searchsorted(way, np.linspace(way[0], way[-1], MOST)).clip(0, len(out) - 1))
        for q in set(range(len(out))) - set(keep.tolist()):
            out[q][0].file.unlink()
        out = [out[q] for q in keep]
    return [p for p, _ in out]


_windows: Dict[Tuple[int, int], np.ndarray] = {}


def _window(shape: Tuple[int, int]) -> np.ndarray:
    if shape not in _windows:
        _windows[shape] = cv2.createHanningWindow(shape[::-1], cv2.CV_32F)
    return _windows[shape]


# ---------- upright and in metres ----------

def upright(track: Track) -> np.ndarray:
    """Turns the world so that +Y is up. People hold a camera level: its sideways axis lies flat, whichever way it looks."""
    r = track.r[track.placed]
    side, up = r[:, 0], -r[:, 1]
    mean = up.mean(0) / np.linalg.norm(up.mean(0))
    y = np.linalg.solve(side.T @ side + 0.02 * len(r) * np.eye(3), 0.02 * len(r) * mean)
    return _with_up(y / np.linalg.norm(y))


def _with_up(y: np.ndarray) -> np.ndarray:
    x = np.cross(y, [0, 0, 1.0] if abs(y[2]) < 0.9 else [1.0, 0, 0])
    x /= np.linalg.norm(x)
    return np.stack([x, y, np.cross(x, y)])


def as_scan(points: np.ndarray) -> sc.Splats:
    return dict(xyz=points.astype(float), alpha=np.ones(len(points)), rgb=np.full((len(points), 3), 0.5))


def stand(points: np.ndarray, eyes: np.ndarray, size: Optional[Sequence[float]]) -> sc.Fit:
    """Room frame for points of unknown scale with +Y up. eyes: the camera positions."""
    y = np.array([0.0, 1, 0])
    if size:
        return sc.solve(as_scan(points), size, up=y)
    fit = sc.solve(as_scan(points), up=y)
    s = HELD_AT / max(0.05, float(np.median(eyes @ fit.matrix[1, :3] + fit.matrix[1, 3])))
    m = fit.matrix.copy()
    m[:3] *= s
    return fit._replace(matrix=m, scale=s * fit.scale, found=s * np.array(fit.found))


def to_scale(found: Sequence[float], seen: Sequence[bool], size: Sequence[float], eye: float) -> float:
    """A film has no scale of its own. found: length, width and height as measured in a scale that is only about right. The factor
    that makes most of the given sizes fit; if they contradict each other, the one that puts the camera at a normal height."""
    given = [max(size[:2]), min(size[:2]), size[2]]
    r = np.array([g / f for g, f, ok in zip(given, found, seen) if ok])
    if not len(r):
        return 1.0
    groups = [r[np.abs(np.log(r / q)) < 0.05] for q in r]
    best = max(groups, key=lambda g: (len(g), -abs(np.log(g.mean() * eye / HELD_AT))))
    return float(best.mean())


def moved(track: Track, m: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Turns and positions of the cameras after a change of the world (turn, scale and shift in one matrix)."""
    s = float(np.cbrt(np.linalg.det(m[:3, :3])))
    return track.r @ (m[:3, :3] / s).T, track.c @ m[:3, :3].T + m[:3, 3]


# ---------- depth ----------

def measure(photos: Sequence[Path], track: Track, m: np.ndarray, room: Sequence[float], log: Log
            ) -> Tuple[Dict[int, np.ndarray], Dict[int, stereo.View]]:
    """Depth pictures in metres, checked against each other: first of MOST_DEPTH photos from all over the film, then of those
    between them. More of them find more of the thin and the plain things."""
    start = time.time()
    r, c = moved(track, m)
    placed = np.nonzero(track.placed)[0]
    spread = lambda n: placed[np.unique(np.linspace(0, len(placed) - 1, min(n, len(placed))).round().astype(int))]
    use = spread(MOST_DEPTH)
    use = np.concatenate([use, np.setdiff1d(spread(MORE_DEPTH), use)])
    compare = {i: track.partners.get(i, [])[:SOURCES] for i in use.tolist()}
    use = np.array([i for i in use if len(compare[i]) >= 2], int)

    def look(i: int) -> stereo.View:
        img = cv2.cvtColor(read_picture(photos[i]), cv2.COLOR_BGR2RGB)
        h, w = img.shape[:2]
        k = [track.focal, track.focal, w / 2, h / 2]
        return stereo.view(unbend(img, k, track.bend) if abs(track.bend) > 0.0015 else img, r[i], c[i], k)
    views: Dict[int, stereo.View] = {}
    found: List[np.ndarray] = []
    with ThreadPoolExecutor() as pool:
        for a in range(0, len(use), 16):                               # a few at a time: a long film has more pictures than fit in memory
            if a >= MOST_DEPTH and time.time() - start > SPARE:
                use = use[:a]
                break
            now = use[a:a + 16].tolist()
            need = sorted(set(now).union(*(compare[i] for i in now)))
            fresh = [i for i in need if i not in views]
            views.update(zip(fresh, pool.map(look, fresh)))
            found += pool.map(lambda i: stereo.depth(views[i], [views[j] for j in compare[i]], room)[0], now)
            views = {i: v for i, v in views.items() if i in compare or i in need}
        views = {i: views[i] for i in use.tolist()}
    at = {int(i): q for q, i in enumerate(use)}
    near = {i: sorted((q for q in at if q != i), key=lambda q: _apart(r, c, i, q))[:10] for i in at}
    rig = stereo.Together(found, [views[i] for i in use], [[at[j] for j in near[int(i)]] for i in use])
    rig.check(room)
    kept = rig.z
    share = float((kept > 0).mean())
    log(f"depth for {len(use)} pictures, {100 * share:.0f} percent of it confirmed")
    return {int(i): z for i, z in zip(use, kept)}, views


def _apart(r: np.ndarray, c: np.ndarray, i: int, j: int) -> float:
    """How different two photos are: half a metre counts as much as 17 degrees."""
    return float(np.linalg.norm(c[i] - c[j]) + 0.03 * np.degrees(np.arccos(np.clip(r[i, 2] @ r[j, 2], -1, 1))))


def straighten(normal: np.ndarray) -> np.ndarray:
    """Small turn that makes floors and ceilings exactly level."""
    turn = np.eye(3)
    for limit in (12, 7, 4):
        q = normal @ turn.T
        q = q[np.abs(q[:, 1]) > np.cos(np.radians(limit))]
        if len(q) < 200:
            break
        y = (q * np.sign(q[:, 1:2])).mean(0)
        y /= np.linalg.norm(y)
        axis = np.cross(y, [0, 1.0, 0])                                # turns y onto the vertical
        turn = cv2.Rodrigues(axis / max(1e-12, np.linalg.norm(axis)) * np.arcsin(min(1.0, np.linalg.norm(axis))))[0] @ turn
    return turn


# ---------- all together ----------

def convert(film: Union[str, Path], folder: Path, name: str, size: Optional[Sequence[float]] = None, log: Log = lambda text: None,
            ready: Callable[[List[Picture]], None] = lambda pics: None, capture_id: Optional[str] = None) -> Session:
    """Makes a capture folder from a film. ready is called with the pictures, before the long work starts."""
    work = folder / "film"
    pics = pictures(film, work, log)
    if not pics:
        raise CaptureError("There are no pictures in this film")
    ready(pics)
    out = to_capture(pics, follow([p.file for p in pics], log=log), folder, name, size, "film " + Path(film).name, log, capture_id)
    shutil.rmtree(work, ignore_errors=True)
    return out


def to_capture(pics: Sequence[Picture], track: Track, folder: Path, name: str, size: Optional[Sequence[float]], source: str, log: Log,
               capture_id: Optional[str] = None) -> Session:
    if track.placed.sum() < 12 or len(track.points) < 300:
        raise CaptureError("The film is too short, too dark or too shaken to measure the room")
    photos = [p.file for p in pics]
    # first from the details, then again from the depth pictures
    up = np.eye(4)
    up[:3, :3] = upright(track)
    points, eyes, remark = track.points @ up[:3, :3].T, track.c[track.placed] @ up[:3, :3].T, ""
    fit = stand(points, eyes, size)
    eye = float(np.median(eyes @ fit.matrix[1, :3] + fit.matrix[1, 3]))
    if size and eye > 2.9 and 0.9 < FOOT * eye < 2.2:                  # nobody films from the ceiling
        size, remark = [round(FOOT * v, 3) for v in size], "The sizes you gave look like feet, so they were taken as feet."
        log(remark)
        fit = stand(points, eyes, size)
    m, room = fit.matrix @ up, [float(v) for v in fit.found]
    log("rough size {:.2f} x {:.2f} x {:.2f} m".format(*room))
    depth, views = measure(photos, track, m, room, log)
    r, c = moved(track, m)
    fused = LiveMap(0.05, colour=False, far=stereo.FAR)
    for i, z in depth.items():
        k = views[i].k
        fused.add(z, _pose(r[i], c[i]), [k[0, 0], k[1, 1], k[0, 2], k[1, 2], z.shape[1], z.shape[0]])
    s = fused.surface(0.6)
    if len(s.xyz) < 3000:
        raise CaptureError("Too little of the room could be measured from this film")
    level = np.eye(4)
    level[:3, :3] = straighten(s.normal)
    fit = stand(s.scattered(0.05) @ level[:3, :3].T, c[track.placed] @ level[:3, :3].T, size)
    change = fit.matrix @ level
    if size:                                                           # now measure it: a wrong size must not spoil the scale
        xyz, turn = s.scattered(0.05) @ change[:3, :3].T + change[:3, 3], change[:3, :3] / np.cbrt(np.linalg.det(change[:3, :3]))
        fit = sc.solve(dict(as_scan(xyz), normal=s.normal @ turn.T), up=np.array([0.0, 1, 0]), metres=True)
        eye = float(np.median(c[track.placed] @ (fit.matrix @ change)[1, :3] + (fit.matrix @ change)[1, 3]))
        change = np.diag([*[to_scale(fit.found, fit.seen, size, eye)] * 3, 1.0]) @ fit.matrix @ change
    grow = float(np.cbrt(np.linalg.det(change[:3, :3])))
    r, c = moved(track, change @ m)
    log("scale changed by {:+.1f} percent, turned by {:.1f} degrees".format(
        100 * (grow - 1), np.degrees(np.arccos(np.clip(level[1, 1], -1, 1)))))

    writer = Writer(folder, "video", name, size, source, capture_id, solved=True, bend=round(track.bend, 5), remark=remark,
                    film_seconds=round(pics[-1].t, 1), placed_share=round(float(track.placed.mean()), 3))
    h, w = read_picture(photos[0]).shape[:2]
    for i in np.nonzero(track.placed)[0].tolist():
        z = depth.get(i)
        k = views[i].k if z is not None else None
        writer.add(pics[i].t, _pose(r[i], c[i]), photos[i].read_bytes(), [track.focal, track.focal, w / 2, h / 2, w, h],
                   None if z is None else z * grow, None if z is None else [k[0, 0], k[1, 1], k[0, 2], k[1, 2], z.shape[1], z.shape[0]])
    writer.close()
    return Session(folder)


def _pose(r: np.ndarray, c: np.ndarray) -> np.ndarray:
    """World to camera (x right, y down, z ahead) to the camera pose of a capture folder."""
    m = np.eye(4)
    m[:3, :3], m[:3, 3] = r.T * [1, -1, -1], c
    return m
