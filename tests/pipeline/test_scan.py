"""Scan importer (pipeline/scan.py): any splat or point cloud becomes a level, scaled, walkable scene."""

import json

import numpy as np
import pytest

from pipeline import scan as sc
from pipeline.grid import decode_free_bits, to_cell
from pipeline.tools.import_scan import import_scan
from pipeline.validator import load_and_validate_manifest
from tests.pipeline.rooms import BOXES, SIZE, room_points, turn_matrix


def splats(xyz, colour, size=0.02):
    n = len(xyz)
    return dict(xyz=xyz, alpha=np.full(n, 0.9), rgb=colour, f0=(colour - 0.5) / sc.C0, size=np.full((n, 3), size),
                quat=np.tile([0.0, 0, 0, 1], (n, 1)))


def write_cloud(path, xyz, colour):
    head = ("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(xyz)
            + "".join(f"property float {k}\n" for k in "xyz")
            + "".join(f"property uchar {k}\n" for k in ("red", "green", "blue")) + "end_header\n")
    v = np.zeros(len(xyz), [(k, "<f4") for k in "xyz"] + [(k, "u1") for k in ("red", "green", "blue")])
    for i in range(3):
        v["xyz"[i]] = xyz[:, i]
        v[("red", "green", "blue")[i]] = np.round(colour[:, i] * 255)
    path.write_bytes(head.encode() + v.tobytes())


def test_spz_roundtrip(tmp_path):
    rng = np.random.default_rng(1)
    s = splats(rng.uniform(-3, 3, (500, 3)), rng.uniform(0.1, 0.9, (500, 3)))
    s["quat"] = rng.normal(size=(500, 4))
    s["quat"] /= np.linalg.norm(s["quat"], axis=1, keepdims=True)
    s["size"] = np.exp(rng.uniform(-6, -2, (500, 3)))
    sc.write_spz(tmp_path / "a.spz", s)
    back = sc.read_spz(tmp_path / "a.spz")
    assert sc.count_splats(tmp_path / "a.spz") == 500
    assert np.abs(back["xyz"] - s["xyz"]).max() < 0.001
    assert np.abs(back["rgb"] - s["rgb"]).max() < 0.02
    assert np.abs(np.log(back["size"] / s["size"])).max() < 0.04
    assert np.abs((back["quat"] * s["quat"]).sum(1)).min() > 0.999          # q and -q are the same turn


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_any_turn_and_scale_with_known_size(seed):
    xyz, _, colour = room_points(0.05, seed)
    r, k = turn_matrix(seed), 0.37
    if (r[1:, 1] < 0).all():                              # a file whose +y and +z both point down needs --flip
        r[:, 1:] *= -1
    fit = sc.solve(splats(k * xyz @ r.T + 5, colour), SIZE)
    assert np.allclose(fit.found, SIZE, rtol=0.03)
    assert abs(fit.scale * k - 1) < 0.02
    world = (k * xyz @ r.T + 5) @ fit.matrix[:3, :3].T + fit.matrix[:3, 3]
    assert np.abs(world[:, 1] - xyz[:, 1]).max() < 0.06   # level, floor at 0, right way up


@pytest.mark.parametrize("part, height", [(0.22, 2.8), (0.9, 2.35)])
def test_a_loft_below_the_ceiling_is_not_the_ceiling(part, height):
    """At 2.35 m something faces down. If it covers only a part and the walls go on above it, the tape is right about the height."""
    rng = np.random.default_rng(1)

    def flat(n, low, high, facing):
        return rng.uniform(low, high, (n, 3)), np.tile(facing, (n, 1))
    l, w = 6.0, 4.0
    pieces = [flat(4000, (-l / 2, 0, -w / 2), (l / 2, 0.01, w / 2), (0, 1.0, 0)),
              flat(int(4000 * part), (-l / 2, 2.35, -w / 2), (l * (part - 0.5), 2.36, w / 2), (0, -1.0, 0))]
    for side in (-1.0, 1.0):
        for low, top, share in ((0, 2.35, 1.0), (2.35, 2.8, 0.05 if part < 0.5 else 0)):        # little was filmed up there
            pieces += [flat(int(1500 * share), (side * l / 2 - 0.01, low, -w / 2), (side * l / 2, top, w / 2), (-side, 0, 0)),
                       flat(int(2200 * share), (-l / 2, low, side * w / 2 - 0.01), (l / 2, top, side * w / 2), (0, 0, -side))]
    points, facing = (np.concatenate(v) for v in zip(*pieces))
    perm, ends, seen, remark = sc.walls_in_metres(points, facing, (6.0, 4.0, 2.8), lambda k: None)
    assert np.allclose([b - a for a, b in ends], [6.0, 4.0, height], atol=0.03)
    assert ("walls go on above" in remark) == (part < 0.5)


def test_metres_need_no_size_and_wrong_tape_is_found():
    xyz, _, colour = room_points(0.05)
    fit = sc.solve(splats(xyz, colour), up=np.array([0.0, 1, 0]))
    assert np.allclose(fit.found, SIZE, rtol=0.03)
    fit = sc.solve(splats(xyz, colour), (SIZE[0], SIZE[1] * 1.35, SIZE[2]))
    assert fit.wrong == 1 and "width" in fit.note
    assert np.allclose(fit.found, SIZE, rtol=0.04)


def test_import_writes_a_scene_the_viewer_can_open(tmp_path):
    xyz, _, colour = room_points(0.03)
    write_cloud(tmp_path / "room.ply", xyz[:, [0, 2, 1]] * [1, -1, 1], colour)                    # z up, as scanners save it
    (tmp_path / "round2").mkdir()
    (tmp_path / "round2" / "rooms.json").write_text(json.dumps(
        dict(schema_version=1, rooms=[dict(scene_id="scn_hostelroomac", name="K-720", kind="Hostel room")])))
    out = import_scan(tmp_path / "room.ply", tmp_path, "Test room", size=SIZE)
    manifest = load_and_validate_manifest(out / "manifest.json")
    assert manifest["scene_id"] == out.name
    rooms = json.loads((tmp_path / "round2" / "rooms.json").read_text())["rooms"]
    assert [r["name"] for r in rooms] == ["K-720", "Test room"]

    grid = json.loads((out / "grid.json").read_text())
    free = decode_free_bits(grid["free_bits_b64"], grid["width"], grid["height"])
    turned = manifest["transform"]["world_from_splat"]                    # the room may come out turned by half a turn
    m = np.array(turned).reshape(4, 4).T
    at = lambda x, z: free[to_cell(*((m @ [x, -z, 0.0, 1])[[0, 2]]), grid["origin"], 0.05)]
    assert at(0.5, 0.5)                                                   # open floor
    for name, (x0, z0, x1, z1, *_) in BOXES.items():
        assert not at((x0 + x1) / 2, (z0 + z1) / 2), name


def test_unusable_files_say_what_to_do(tmp_path):
    (tmp_path / "a.obj").write_text("v 0 0 0")
    with pytest.raises(sc.ScanError, match="Export"):
        sc.read_scan(tmp_path / "a.obj")
    (tmp_path / "b.spz").write_bytes(b"NGSP0000")
    with pytest.raises(sc.ScanError, match="newer version"):
        sc.read_scan(tmp_path / "b.spz")
