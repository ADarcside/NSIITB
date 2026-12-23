"""From a recording to a room that can be walked in (pipeline/live/scene.py, names.py, fixes.py, align.py)."""

import json

import numpy as np
import pytest

from pipeline import scan as sc
from pipeline.live import fixes
from pipeline.live.align import align, join_parts
from pipeline.live.plan import in_room
from pipeline.live.scene import build
from tests.pipeline.rooms import SIZE, camera, record, walk


def quiet(text):
    pass


def test_room_is_measured_and_named(built_once):
    made = json.loads((built_once / "build.json").read_text(encoding="utf-8"))
    assert np.allclose(made["measured_m"], SIZE, atol=0.03) and made["size_m"] == pytest.approx(SIZE, abs=1e-6)
    assert sorted(t["name"] for t in made["things"]) == ["Bed", "Cupboard", "Table"]
    assert made["walkable_m2"] > 5 and made["note"] == ""
    bed = next(t for t in made["things"] if t["name"] == "Bed")
    assert np.allclose([bed["x"], bed["z"]], [-1.5, -1.2], atol=0.06)
    menu = json.loads((built_once.parent / "rooms.json").read_text(encoding="utf-8"))
    assert [r["scene_id"] for r in menu["rooms"]] == [built_once.name]


def test_half_filmed_room_keeps_its_size_and_says_what_is_missing(tmp_path):
    looks = [camera(1.4 + 0.3 * np.sin(a), 0.5, -90 + b, p) for a in range(4) for b in (-60, -30, 0, 30, 60) for p in (-25, 5)]
    out = build(record(tmp_path / "c", looks), tmp_path / "site", polish=0, exact=False, log=quiet)
    made = json.loads((out / "build.json").read_text(encoding="utf-8"))
    assert np.allclose(made["size_m"], SIZE, atol=0.12)                # from the tape, although only one end was filmed
    assert made["not_seen_m2"] > 8


def test_sizes_in_feet_are_not_believed(tmp_path):
    out = build(record(tmp_path / "c", walk(30), size=[v * 3.28 for v in SIZE]), tmp_path / "site", polish=0, exact=False, log=quiet)
    made = json.loads((out / "build.json").read_text(encoding="utf-8"))
    assert np.allclose(made["size_m"], SIZE, atol=0.08)
    assert "feet" in made["note"]


def test_quick_fixes_and_undo(room):
    def bed_at():
        s, _, _ = in_room(room)
        c = s["rgb"]                                                   # the bed is the only red thing
        return np.median(s["world"][(c[:, 0] > c[:, 1] + 0.2) & (np.abs(c[:, 1] - c[:, 2]) < 0.08) & (s["world"][:, 1] > 0.5), 0])

    before, at = (room / "full.spz").read_bytes(), bed_at()
    r = fixes.Room(room)
    r.move("Bed", dx=0.4, dz=0.3)
    r.remove("Table")
    r.box(1.0, 1.2, 0.6, 0.4, 0.5, name="Box")
    r.remove(dict(x=9, z=9, length=1, width=1))                        # nothing is there
    failed = r.save()
    assert len(failed) == 1
    made = {t["name"]: t for t in fixes.things(room)["things"]}
    assert {n.rstrip("?") for n in made} == {"Bed", "Cupboard", "Box"}
    bed = next(t for n, t in made.items() if n.startswith("Bed"))
    assert np.allclose([bed["x"], bed["z"]], [-1.1, -0.9], atol=0.07)
    assert abs(bed_at() - at - 0.4) < 0.05
    again = fixes.Room(room)
    again.actions = []
    again.save()
    assert (room / "full.spz").read_bytes() == before


def drifted(poses, seed=1, size=0.012, degrees=0.25):
    """As a phone feels its way: the error grows."""
    rng = np.random.default_rng(seed)
    off, turn, out = np.zeros(3), 0.0, []
    for p in poses:
        off, turn = off + rng.normal(0, size, 3), turn + rng.normal(0, np.radians(degrees))
        m = np.array([[np.cos(turn), 0, np.sin(turn)], [0, 1, 0], [-np.sin(turn), 0, np.cos(turn)]])
        q = p.copy()
        q[:3, :3], q[:3, 3] = m @ p[:3, :3], m @ p[:3, 3] + off
        out.append(q)
    return out


def error(found, true):
    """Median distance between two camera paths, after laying one on the other (m)."""
    a, b = found[:, :3, 3], np.array(true)[:, :3, 3]
    ma, mb = a.mean(0), b.mean(0)
    u, _, v = np.linalg.svd((a - ma).T @ (b - mb))
    r = v.T @ np.diag([1, 1, np.linalg.det(v.T @ u.T)]) @ u.T
    return float(np.median(np.linalg.norm((a - ma) @ r.T + mb - b, axis=1)))


def test_positions_are_put_right_by_the_photos(tmp_path):
    true = walk(50)
    s = _retake(tmp_path / "d", true, drifted(true))
    before = error(np.array([f.pose for f in s.frames]), true)
    fixed = align(s.placed(), quiet)
    assert fixed.ok and before > 0.03
    assert error(fixed.poses, true) < min(0.02, 0.4 * before)


def _retake(folder, true, believed, part=lambda i: 0):
    """Pictures from the true places, with the positions that the phone believed."""
    import cv2

    from pipeline.live.session import Session, Writer
    from tests.pipeline.rooms import K, KD, picture
    w = Writer(folder, "phone", "Test room", SIZE, "test")
    for i, (p, q) in enumerate(zip(true, believed)):
        jpg = cv2.imencode(".jpg", picture(p, K, busy=True)[0][:, :, ::-1])[1].tobytes()
        w.add(i * 0.4, q, jpg, K, picture(p, KD)[1], KD, part=part(i))
    w.close()
    return Session(folder)


def test_interrupted_recording_becomes_one(tmp_path):
    true = walk(50)
    m = camera(1.3, -0.7, 35, 0, 0.0)                                  # after the break the phone starts to count somewhere else
    s = _retake(tmp_path / "c", true, [p if i < 27 else np.linalg.inv(m) @ p for i, p in enumerate(true)], lambda i: int(i >= 27))
    joined, _, lost = join_parts(s.placed(), None, quiet)
    assert len(joined) == 50 and lost == 0
    assert error(np.array([f.pose for f in joined]), true) < 0.1


def test_foreign_part_is_left_out(tmp_path):
    true = walk(40)
    s = record(tmp_path / "c", true)                                   # plain pictures: nothing to compare
    s.frames = [f._replace(part=int(i >= 30)) for i, f in enumerate(s.frames)]
    joined, _, lost = join_parts(s.placed(), None, quiet)
    assert len(joined) == 30 and lost > 3


def test_two_programs_write_into_one_site(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    root = tmp_path / "round2"
    root.mkdir()
    n = []

    def one(i):
        with sc.only_one(root):
            have = len(n)
            n.append(i)
            assert len(n) == have + 1
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(40)))
    assert len(n) == 40 and not (root / ".lock").exists()
