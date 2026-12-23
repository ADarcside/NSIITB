"""The live map (pipeline/live/livemap.py), and that the phone's JavaScript copy gives the same map and sensible hints."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from pipeline.live.livemap import LiveMap
from tests.pipeline.rooms import BOXES, KD, SIZE, camera, picture, room_points, walk

NODE = shutil.which("node")
RUN = Path(__file__).parents[1] / "live" / "run_map.mjs"


def frames(poses, noise=0.02, seed=0):
    rng = np.random.default_rng(seed)
    for p in poses:
        rgb, d = picture(p, KD)
        d = (d * (1 + rng.normal(0, noise, d.shape))).astype(np.float32)
        d[rng.random(d.shape) < 0.05] = 0
        yield p, rgb, d


def run_js(tmp_path, poses, size, voxel=0.05, turn=np.eye(4)):
    with open(tmp_path / "f.bin", "wb") as f:
        for p, rgb, d in frames(poses):
            f.write(d.tobytes() + np.dstack([rgb, np.full(d.shape, 255, np.uint8)]).tobytes())
    (tmp_path / "f.json").write_text(json.dumps(dict(w=KD[4], h=KD[5], kd=KD[:4], voxel=voxel, size=size,
                                                     poses=[(turn @ p).T.ravel().tolist() for p in poses])))
    return json.loads(subprocess.run([NODE, str(RUN), str(tmp_path / "f")], capture_output=True, check=True, text=True).stdout)


def test_surface_is_where_the_room_is():
    from scipy.spatial import cKDTree
    m = LiveMap(0.05)
    for p, rgb, d in frames(walk(80)):
        m.add(d, p, KD, rgb, KD)
    s = m.surface()
    true = room_points(0.02)[0]
    off = cKDTree(true).query(s.xyz)[0]
    assert np.percentile(off, 95) < 0.03                  # the test points themselves are 2 cm apart
    top = (s.normal[:, 1] > 0.9) & (np.abs(s.xyz[:, 1] - 0.55) < 0.05)                    # top of the bed: red
    assert top.sum() > 200 and np.abs(s.rgb[top].mean(0) - BOXES["bed"][6]).max() < 25
    area = len(s.xyz) * 0.05 ** 2
    assert 45 < area < 95                                 # one point per 5 cm tile, no double layers


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_phone_map_equals_python_map(tmp_path):
    poses = walk(25)
    m = LiveMap(0.05)
    for p, rgb, d in frames(poses):
        m.add(d, p, KD, rgb, KD)
    s, js = m.surface(), run_js(tmp_path, poses, None)
    assert js["blocks"] == m.n
    assert abs(js["n"] - len(s.xyz)) <= 3
    assert np.allclose(js["sum"], s.xyz.sum(0, dtype=float), rtol=1e-3, atol=2)
    assert np.allclose(js["rgb"], s.rgb.mean(0), atol=0.3)
    assert abs(js["views"] - int(np.bitwise_count(s.views).sum())) <= 10


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_outline_and_hints(tmp_path):
    turn = camera(1.0, -2.0, 33, 0, 0.04)                 # the phone starts somewhere, heading anywhere
    inv = np.linalg.inv(turn)
    full = run_js(tmp_path, walk(80), SIZE, turn=turn)
    o = full["outline"]
    got = sorted([o["x1"] - o["x0"], o["z1"] - o["z0"]])
    assert np.allclose(got, sorted(SIZE[:2]), atol=0.12)
    assert abs(o["floor"] - 0.04) < 0.05 and full["coverage"] > 0.75

    # only looked along the room towards the bed: the wall behind the back must be named as missing
    front = [camera(1.5, 0.4, 90 + a, b) for a in range(-35, 36, 7) for b in (-20, 5, 20)]
    part = run_js(tmp_path, front, SIZE, turn=turn)
    assert part["coverage"] < 0.8 and part["gaps"]
    best = part["gaps"][0]
    where = inv @ [*best["target"], 1]
    assert where[0] > 0.8                                 # the unfilmed end of the room
    o = part["outline"]
    assert np.allclose(sorted([o["x1"] - o["x0"], o["z1"] - o["z0"]]), sorted(SIZE[:2]), atol=0.15)       # known before it was seen
    assert part["hint"]["text"] in ("Turn left", "Turn right", "Turn around", "Tilt down", "Tilt up")
