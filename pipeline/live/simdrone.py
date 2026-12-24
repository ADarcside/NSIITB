"""
Namma Space: a drone that exists only in this program.

It flies through a finished room of the site. Four cameras and depth sensors look all round; what they see is drawn from the
splats of that room, so the flight can be tried, watched and tested without any hardware. It behaves like a small real one where
it matters: it needs time to speed up and stop, its idea of where it is drifts, its depth gets worse with distance, its battery
gets empty. It keeps count of touching things, which a mission must never do.

    drone = SimDrone(Path("../namma-space/round2/scn_..."), door=(-2.4, 0.0))
    Flight(drone, Path("recording"), "Room 1", drone.size, limit=90, pace=0).run()          (pipeline/live/flight.py)
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numba as nb
import numpy as np
from scipy import ndimage
from scipy.spatial.transform import Rotation

from pipeline import scan as sc
from pipeline.live.mission import DroneState, Point
from pipeline.live.plan import in_room
from pipeline.live.polish import Painter

FAST, PUSH, RISE = 0.6, 1.0, 0.5          # metres in a second, metres in a second squared, up and down
BODY = 0.12                               # half of its width
MINUTES = 8.0                             # one battery
PHOTO = (480.0, 480.0, 480.0, 360.0, 960, 720)         # 90 x 74 degrees
DEPTH = (80.0, 80.0, 80.0, 60.0, 160, 120)
REACH = 8.0                               # the depth sensors see this far, although badly


class Look(NamedTuple):
    pose: np.ndarray                      # where the camera believes it is, camera to room
    depth: np.ndarray                     # for the recording
    photo: Optional[bytes]
    guard: np.ndarray                     # for the flight: also stops at things that are see-through in the scan, but not in life


def solid_cubes(scene: Path) -> Tuple[np.ndarray, np.ndarray]:
    """The real room in 10 cm cubes, index x, y, z, with floor and ceiling; and the corner of the first cube."""
    grid = json.loads((scene / "grid.json").read_text(encoding="utf-8"))
    lay, w, h = grid["layers"], grid["width"], grid["height"]
    bits = np.unpackbits(np.frombuffer(base64.b64decode(lay["occupied_bits_b64"]), np.uint8))
    occ = bits[:w * h * lay["count"]].astype(bool).reshape(lay["count"], h, w)
    w2, h2 = w // 2 * 2, h // 2 * 2
    occ = occ[:, :h2, :w2].reshape(-1, h2 // 2, 2, w2 // 2, 2).any((2, 4))
    slab = np.ones((1, *occ.shape[1:]), bool)
    solid = np.concatenate([slab, occ, slab]).transpose(2, 0, 1)
    part, _ = ndimage.label(solid, np.ones((3, 3, 3)))                 # crumbs in the air are faults of the scan
    solid &= np.bincount(part.ravel())[part] >= 30
    return solid, np.array([grid["origin"][0], 0.0, grid["origin"][1]])


def dense(p: Painter, shape: Tuple[int, int, int], low: np.ndarray) -> np.ndarray:
    """Cubes with as many splats as one of their faces is large. Fine specks hanging in the air are a fault of the scan. Floor and
    ceiling always count."""
    cube = np.floor((p.xyz - low) / 0.1).astype(int)
    ok = ((cube >= 0) & (cube < shape)).all(1)
    side = np.sort(np.exp(p.logs[ok]), 1)
    cover = np.bincount(np.ravel_multi_index(tuple(cube[ok].T), shape), p.op[ok] * 2 * np.pi * side[:, 1] * side[:, 2], int(np.prod(shape))).reshape(shape)
    full = cover > 0.01
    full[:, [0, -1]] = True
    return full


@nb.njit(parallel=True, cache=True)
def first_cube(solid, low, turn, eye, k, far):
    """How far away the first solid cube is, for every pixel of a depth camera (not floor and ceiling); far where there is none."""
    w, h = int(k[4]), int(k[5])
    out = np.full((h, w), far, np.float32)
    for v in nb.prange(h):
        for u in range(w):
            a, b = (u + 0.5 - k[2]) / k[0], -(v + 0.5 - k[3]) / k[1]
            dx = turn[0, 0] * a + turn[0, 1] * b - turn[0, 2]
            dy = turn[1, 0] * a + turn[1, 1] * b - turn[1, 2]
            dz = turn[2, 0] * a + turn[2, 1] * b - turn[2, 2]
            z = 0.1
            while z < far:
                x = int(np.floor((eye[0] + dx * z - low[0]) / 0.1))
                y = int(np.floor((eye[1] + dy * z - low[1]) / 0.1))
                q = int(np.floor((eye[2] + dz * z - low[2]) / 0.1))
                if x < 0 or q < 0 or x >= solid.shape[0] or q >= solid.shape[2] or y < 1 or y >= solid.shape[1] - 1:
                    break
                if solid[x, y, q]:
                    out[v, u] = z
                    break
                z += 0.04
    return out


def outline(scene: Path) -> Tuple[List[float], np.ndarray]:
    """Length, width and height of a room of the site, and where its middle lies: all that a drone is told."""
    try:
        size = [float(v) for v in json.loads((scene / "build.json").read_text(encoding="utf-8"))["size_m"]]
        if len(size) == 3:
            return size, np.zeros(3)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    solid, low = solid_cubes(scene)
    wall = solid[:, 3:20].sum(1) >= 3
    ends = [np.nonzero(wall.sum(a) >= 3)[0][[0, -1]] * 0.1 + [0, 0.1] for a in (1, 0)]
    (x0, x1), (z0, z1) = ends[0] + low[0], ends[1] + low[2]
    return [x1 - x0, z1 - z0, (solid.shape[1] - 2) * 0.1], np.array([(x0 + x1) / 2, 0.0, (z0 + z1) / 2])


class SimDrone:
    """All positions in metres from the middle of the room, floor 0. door: where it starts, in the coordinates of the scene."""

    def __init__(self, scene: Path, door: Optional[Tuple[float, float]] = None, seed: int = 0, pictures: bool = True) -> None:
        self.rng = np.random.default_rng(seed)
        self.size, middle = outline(scene)
        self.solid, self.low = solid_cubes(scene)
        self.low = self.low - middle
        self.painter: Optional[Painter] = None
        if pictures:
            self.painter = _painter(scene, "full.spz", middle)
            self.rough = _painter(scene, "lite.spz", middle) if (scene / "lite.spz").is_file() else self.painter       # for the depth
            self.colours = self.rough.rgb
            self.solid &= dense(self.painter, self.solid.shape, self.low)
        self.gap = ndimage.distance_transform_edt(np.pad(~self.solid, 1))[1:-1, 1:-1, 1:-1] * 0.1
        x, z = self.place((door[0] - middle[0], door[1] - middle[2]) if door else (0.0, 0.0))
        self.true = np.array([x, 0.1, z])                              # where it is
        self.off, self.yaw_off = np.zeros(3), 0.0                      # how wrong its own idea of that is
        self.way: List[np.ndarray] = []
        self.speed, self.flying, self.height = 0.0, False, 0.0
        self.mode = "ground"                                           # ground, up, fly, down
        self.battery, self.t = 1.0, 0.0
        self.linked, self.lost = True, False                           # switches for tests
        self.near = 9.0
        self.touched, self.flown = 0, 0.0

    def place(self, door: Tuple[float, float]) -> Tuple[float, float]:
        """The nearest spot to the door where it can rise."""
        above = ~self.solid[:, 1:int(1.7 / 0.1)].any(1)                # nothing in the way from the floor up
        column = ndimage.distance_transform_edt(np.pad(above, 1))[1:-1, 1:-1] * 0.1
        for free in (0.4, 0.3, 0.2):
            room = (column >= min(free, 0.25)) & (self.gap[:, 15] >= free)
            if room.any():
                break
        else:
            raise ValueError("There is no place in this room where a drone could take off")
        x, z = np.nonzero(room)
        px, pz = self.low[0] + (x + 0.5) * 0.1, self.low[2] + (z + 0.5) * 0.1
        i = np.argmin((px - door[0]) ** 2 + (pz - door[1]) ** 2)
        return float(px[i]), float(pz[i])

    # ---------- what a mission uses (mission.Vehicle) ----------

    def state(self) -> DroneState:
        p = self.true + self.off
        return DroneState((float(p[0]), float(p[1]), float(p[2])), self.flying, self.speed > 0.02 or bool(self.way), self.battery,
                          not self.lost, self.near, self.linked)

    def takeoff(self, height: float) -> None:
        if not self.flying:
            self.flying, self.mode, self.height = True, "up", height

    def go(self, way: Sequence[Point]) -> None:
        if self.mode == "fly":
            self.way = [np.array(p, float) for p in way]

    def hold(self) -> None:
        self.way = []

    def land(self) -> None:
        if self.flying:
            self.way, self.mode = [], "down"

    # ---------- the world ----------

    def tick(self, dt: float) -> None:
        """Lets some time pass."""
        self.t += dt
        if not self.flying:
            return
        self.battery = max(0.0, self.battery - dt / (60 * MINUTES))
        before = self.true.copy()
        if self.mode == "up":
            self.true[1] = min(self.height, self.true[1] + RISE * dt)
            self.speed = RISE
            if self.true[1] >= self.height:
                self.mode, self.speed = "fly", 0.0
        elif self.mode == "down":
            self.speed = RISE
            self.true[1] -= RISE * dt
            if self._gap(self.true - [0, 0.1, 0]) <= 0.1 or self.true[1] <= 0.1:
                self.flying, self.mode, self.speed = False, "ground", 0.0
        else:
            self._along(dt)
        step = float(np.linalg.norm(self.true - before))
        self.flown += step
        shake = 0.015 * np.sqrt(step) if not self.lost else 0.05
        self.off += self.rng.normal(0, 1, 3) * shake * [1, 0.5, 1]
        self.yaw_off += self.rng.normal() * np.radians(0.12) * np.sqrt(step)
        if self.mode == "fly" and self._gap(self.true) < BODY:
            self.touched += 1

    def _along(self, dt: float) -> None:
        here = self.true + self.off                                    # it steers by what it believes
        left = 0.0
        a = here
        for p in self.way:
            left += float(np.linalg.norm(p - a))
            a = p
        top = min(FAST, np.sqrt(2 * PUSH * max(0.0, left))) if self.way else 0.0
        self.speed = float(np.clip(top, self.speed - 1.6 * PUSH * dt, self.speed + PUSH * dt))
        move = self.speed * dt
        while self.way and move > 0:
            d = self.way[0] - here
            n = float(np.linalg.norm(d))
            if n <= move + 0.02:
                self.true += d
                here, move = self.way.pop(0), move - n
            else:
                self.true += d / n * move
                break
        if not self.way and left < 0.03:
            self.speed = 0.0

    def _gap(self, p: np.ndarray) -> float:
        c = np.floor((p - self.low) / 0.1).astype(int)
        return float(self.gap[tuple(c)]) if ((c >= 0) & (c < self.gap.shape)).all() else 0.0

    # ---------- what its cameras see ----------

    def close(self) -> None:
        """After the landing: the room it flew in takes more than a gigabyte of memory."""
        self.painter = self.rough = None

    def look(self, photo: bool = True) -> List[Look]:
        """Depth (and a photo) from the four cameras."""
        assert self.painter is not None, "made without pictures"
        out, close = [], []
        tilt = self.rng.normal(0, np.radians(0.6), 2)
        for q in range(4):
            yaw = q * np.pi / 2
            real = _pose(self.true, yaw, tilt)
            w2c = np.linalg.inv(real)
            w2c[1:3] *= -1                                             # x right, y down, z ahead
            z = self.rough.xyz @ w2c[2, :3].astype(np.float32) + np.float32(w2c[2, 3])
            self.rough.rgb = np.repeat(np.clip(z, 0, 9)[:, None], 3, 1).astype(np.float32)
            got = self.rough.draw(w2c, DEPTH)
            self.rough.rgb = self.colours
            d = np.where(got[..., 3] > 0.6, got[..., 0] / np.maximum(got[..., 3], 1e-3), 0)
            d = d * (1 + self.rng.normal(0, 0.004)) + self.rng.normal(0, 1, d.shape) * (0.004 + 0.006 * d * d) * (d > 0)
            d[(d < 0.25) | (d > REACH)] = 0
            jpg = None
            if photo:
                img = self.painter.draw(w2c, PHOTO)[..., :3]
                img = np.clip(img * 255 * (1 + self.rng.normal(0, 0.02)) + self.rng.normal(0, 1.5, img.shape), 0, 255).astype(np.uint8)
                jpg = cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
            cube = first_cube(self.solid, self.low, real[:3, :3], real[:3, 3], np.array(DEPTH), REACH)
            guard = np.where((cube < REACH) & ((d == 0) | (d > cube + 0.3)), cube, d).astype(np.float32)
            seen = guard[guard > 0]
            if len(seen) > 50:
                close.append(float(np.partition(seen, 20)[20]))
            out.append(Look(_pose(self.true + self.off, yaw + self.yaw_off, tilt), d.astype(np.float32), jpg, guard))
        self.near = min(close, default=9.0)
        return out


def _painter(scene: Path, file: str, middle: np.ndarray) -> Painter:
    s, m, scale = in_room(scene, file)
    turn, keep = Rotation.from_matrix(m[:3, :3] / scale), s["alpha"] > 0.05
    return Painter(dict(xyz=s["world"][keep] - middle, size=s["size"][keep] * scale, alpha=s["alpha"][keep], rgb=s["rgb"][keep],
                        quat=(turn * Rotation.from_quat(s["quat"][keep])).as_quat()))


def _pose(p: np.ndarray, yaw: float, tilt: Sequence[float]) -> np.ndarray:
    """Camera to room: it looks along -z of its own axes, x to the right, y up. yaw 0 looks along the room."""
    m = np.eye(4)
    m[:3, :3] = Rotation.from_euler("yxz", [-yaw - np.pi / 2, tilt[0], tilt[1]]).as_matrix()
    m[:3, 3] = p
    return m
