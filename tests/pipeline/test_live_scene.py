"""From a recording to a room that can be walked in (pipeline/live/scene.py, names.py, fixes.py, align.py)."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from pipeline import scan as sc
from pipeline.live import fixes, gpu
from pipeline.live.align import align, join_parts
from pipeline.live.plan import in_room
from pipeline.live.scene import build, to_tape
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


def test_desks_and_shelves_are_told_apart():
    from pipeline.live import names

    def level(x, z, y):                                                # a flat top, points every 2 cm
        g = np.stack(np.meshgrid(np.arange(*x, 0.02), [y], np.arange(*z, 0.02), indexing="ij"), -1).reshape(-1, 3)
        return g, np.tile([0.0, 1.0, 0.0], (len(g), 1))

    def front(x, z):                                                   # a cupboard door that faces -z
        g = np.stack(np.meshgrid(np.arange(*x, 0.02), np.arange(0.0, 2.0, 0.02), [z], indexing="ij"), -1).reshape(-1, 3)
        return g, np.tile([0.0, 0.0, -1.0], (len(g), 1))

    parts = [level((-2.8, -0.8), (-1.9, -1.25), 0.66),                 # two desks side by side, no bed
             level((0.5, 0.95), (-1.9, -1.35), 0.75), level((1.05, 1.5), (-1.9, -1.35), 0.8),        # one desk with a pile on it
             front((-1.0, 1.0), 1.4), level((-0.6, 0.2), (1.45, 1.95), 0.85),        # a cupboard and a board inside it
             level((2.0, 2.9), (1.62, 1.95), 0.9)]                     # a window sill
    found = names.find(np.concatenate([p for p, _ in parts]), np.concatenate([n for _, n in parts]), (6.0, 4.0, 2.8), 0.02)
    assert sorted(t["name"] for t in found) == ["Cupboard", "Table 1", "Table 2"]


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
        c = s["rgb"]                                                   # the bed is the only red thing; its free end
        return np.percentile(s["world"][(c[:, 0] > c[:, 1] + 0.2) & (np.abs(c[:, 1] - c[:, 2]) < 0.08) & (s["world"][:, 1] > 0.5), 0], 97)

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


def test_fixes_that_make_no_sense_are_refused(room):
    walk = fixes.walkable(room)
    assert walk > 3
    page = lambda what, body: fixes.from_page(room, what, body, room.parent.parent)
    assert "error" in page("fixes", {})                                # not the same as "undo everything"
    nan = float("nan")
    boxes = [dict(x=nan, z=0, length=1, width=1), dict(x=0, z=0, length=-1, width=1), dict(x=0, z=0, length=1, width=1, y0=1.0, y1=0.5)]
    bed = next(t for t in fixes.things(room)["things"] if t["name"].startswith("Bed"))
    steps = [dict(do="box", to=b, name="Box") for b in boxes] + [dict(do="move", thing=bed, to=dict(x=bed["x"], z=bed["z"], lift=5))]
    assert len(page("fixes", dict(actions=steps))["failed"]) == 4
    assert "NaN" not in (room / "pois.json").read_text(encoding="utf-8") + (room / "build.json").read_text(encoding="utf-8")
    names = [t["name"] for t in fixes.things(room)["things"]]
    assert "error" in page("name", dict(old=names[0], new=names[1].rstrip("?")))
    across = [dict(do="box", to=dict(x=0.0, z=0.0, length=0.4, width=SIZE[1], y0=0.0, y1=1.0), name="Shelf")]
    floor = page("fixes", dict(actions=across))["floor"]
    assert floor[1] < 0.75 * floor[0]                                  # the page tells the person


def test_dark_recording_becomes_a_bright_room(tmp_path):
    session = record(tmp_path / "c", walk(24))
    for f in session.frames:
        cv2.imwrite(str(f.image), (cv2.imread(str(f.image)) * 0.22).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 95])
    out = build(session, tmp_path / "site", polish=0, exact=False, log=quiet)
    s, _, _ = in_room(out)
    assert np.percentile(s["rgb"].mean(1), 90) > 0.5
    assert "made brighter" in json.loads((out / "build.json").read_text(encoding="utf-8"))["note"]


def test_two_pages_save_at_once(room):
    steps = lambda x: [dict(do="box", to=dict(x=x, z=0.0, length=0.4, width=0.4, y0=0.0, y1=0.4), name="Box")]
    with ThreadPoolExecutor() as pool:
        assert list(pool.map(lambda x: fixes.save_steps(room, steps(x)), (0.2, 0.6, 1.0))) == [[], [], []]


@pytest.mark.parametrize("tape, says", [((6.6, 3.4, 2.6), "Check the length"), ((5, 3.4, 2.6), ""), ((5, 2.6, 2.6), "Check the width"), ((5, 3.4, 3.3), "Check the height")])
def test_a_wrong_tape_is_noticed(tape, says):
    size, rng = np.array(SIZE), np.random.default_rng(0)
    u = rng.uniform(-0.5, 0.5, (30000, 3)) * size
    axis, way = rng.integers(0, 3, len(u)), rng.choice([-1, 1], len(u))
    normal = np.zeros_like(u)
    u[np.arange(len(u)), axis], normal[np.arange(len(u)), axis] = way * size[axis] / 2, -way
    window = rng.random(len(u)) < 0.02                                 # a little is seen of what lies outside
    u[window] = [size[0] / 2, 0, 0] + rng.uniform([0.5, -0.8, 0], [2.5, 0.8, 1.2], (window.sum(), 3))
    turn = Rotation.from_euler("y", 8, degrees=True).as_matrix()       # nobody starts exactly along a wall
    xyz = (u[:, [0, 2, 1]] + [0, size[2] / 2, 0] + rng.normal(0, 0.015, u.shape)) @ turn.T
    fit = sc.solve(dict(xyz=xyz, normal=normal[:, [0, 2, 1]] @ turn.T, alpha=np.ones(len(u)), rgb=np.full(u.shape, 0.5)), tape, up=np.array([0.0, 1, 0]), metres=True)
    stretch, note = to_tape(fit.found, tape)
    assert np.allclose(fit.found, size, atol=0.03) and all(fit.seen)
    assert (says in note) if says else not note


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


def test_picture_from_a_graphics_card_comes_back_into_the_room(tmp_path, monkeypatch):
    """The card itself cannot be tested here: a stand-in gives the start points back as trained splats."""
    session = record(tmp_path / "c", walk(24))

    def pretend(command, log):
        if command[0] == "ns-train":
            data = Path(command[command.index("--data") + 1])
            t = json.loads((data / "transforms.json").read_text(encoding="utf-8"))
            assert 12 <= len(t["frames"]) <= 24 and all((data / f["file_path"]).is_file() for f in t["frames"])
            eye = np.array([np.array(f["transform_matrix"])[:3, 3] for f in t["frames"]])
            assert (np.abs(eye[:, [0, 2]]) < np.array(SIZE[:2]) / 2).all() and abs(np.median(eye[:, 1]) - 1.45) < 0.2
            return
        points = sc.read_ply(tmp_path / "work" / "data" / "points.ply")
        names = ["x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2", *(f"f_rest_{i}" for i in range(9)), "opacity",
                 "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
        n = len(points["xyz"])
        away = np.vstack([points["xyz"], points["xyz"] + [30, 0, 0]])  # fog outside the room has to go
        v = np.hstack([away, np.tile(points["f0"], (2, 1)), np.zeros((2 * n, 9)), np.full((2 * n, 1), 3.0), np.full((2 * n, 3), -4.0), np.tile([1.0, 0, 0, 0], (2 * n, 1))])
        out = Path(command[command.index("--output-dir") + 1])
        out.mkdir(parents=True)
        head = f"ply\nformat binary_little_endian 1.0\nelement vertex {2 * n}\n" + "".join(f"property float {k}\n" for k in names) + "end_header\n"
        (out / "splat.ply").write_bytes(head.encode() + v.astype("<f4").tobytes())
    monkeypatch.setattr(gpu, "run", pretend)
    out = gpu.finish(session, tmp_path / "site", tmp_path / "work", log=quiet, exact=False)
    s, _, _ = in_room(out)
    assert (np.abs(s["world"][:, [0, 2]]) < np.array(SIZE[:2]) / 2 + 0.6).all() and len(s["world"]) > 20000
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == 2 and (out / "grid.json").is_file()


def test_brightness_of_photos_is_evened_out():
    from pipeline.live import paint
    rng = np.random.default_rng(0)
    gain = np.exp(rng.normal(0, 0.15, (40, 3)))
    first = rng.integers(0, 37, 3000)
    seen = first[:, None] + np.arange(4)                               # neighbours in time see the same place, as on a walk
    colour = rng.uniform(40, 150, (3000, 1, 3)) / gain[np.minimum(seen, 39)]
    colour[::9, 1] *= 0.5                                              # somebody stood in front
    left = np.log(paint.even_out(np.where(seen < 40, seen, -1), colour, 40) / gain)
    assert (left - left.mean(0)).std() < 0.01


def test_what_the_depth_pictures_look_past_is_no_surface():
    from pipeline.live import paint
    from pipeline.live.testroom import KD, picture
    poses = walk(60)
    depths = np.stack([picture(p, KD)[1] for p in poses])
    air = np.array([[x, y, z] for x in (-1.5, -0.8, 0.0) for y in (1.3, 1.5, 1.7) for z in (0.4, 0.9)])
    real = np.array([[-2.5, y, z] for y in (0.9, 1.4) for z in (0.0, 0.6, 1.2)] + [[x, 0.55, z] for x in (-2.0, -1.0) for z in (-1.4, -1.0)])
    past, there = paint.look_past(np.r_[air, real], np.array([paint.to_view(p) for p in poses]), np.tile(KD, (60, 1)), depths)
    ghost = past > 0.2 * (past + there)
    assert ghost[:len(air)].all() and not ghost[len(air):].any() and (there[len(air):] > 0).all()


def test_smeared_photos_make_a_sharp_room(tmp_path, monkeypatch):
    """The hand turns by about 30 degrees per second and every photo takes 1/30 s."""
    from pipeline.live import details
    from pipeline.live.polish import Painter
    from pipeline.live.testroom import picture
    many, part, k = 84, 7, (220.0, 220.0, 120.0, 160.0, 240, 320)     # 84 moments between two photos, 7 of them are 1/30 s
    path = walk(40 * many)
    session = record(tmp_path / "c", path[::many], k=k, busy=True, size=None)
    for f, i in zip(session.frames, range(0, 40 * many, many)):
        smeared = np.mean([picture(path[(i + j) % len(path)], k, busy=True)[0].astype(float) for j in range(-(part // 2), part // 2 + 1)], 0)
        cv2.imwrite(str(f.image), smeared[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 95])
    st = {}
    build(session, tmp_path / "site", polish=0, exact=False, log=quiet, keep_state=st, budget=100_000)
    real, found, wrong = type(st["whole"])(*(v[~st["plain"]] for v in st["whole"])), [], []
    find = details.exposed
    for known in (True, False):
        monkeypatch.setattr(details, "exposed", lambda *a, **b: found.append(find(*a, **b)) or found[-1] if known else 0.0)
        p = Painter(st["full"])
        photos = details.Photos([f.read_image() for f in st["frames"]], st["gain"], st["views"], real, st["front"], st["shrink"])
        details.improve(p, photos, rounds=2, seconds=900, most=150_000)
        off = [np.abs(p.draw(photos.w2c[i], k)[20:-20, 20:-20, :3] * 255 - picture(path[i * many], k, busy=True)[0][20:-20, 20:-20]).mean() for i in range(2, 40, 5)]
        wrong.append(np.mean(off))
    print("exposure 1/%.0f s, difference to the true pictures %.1f with it, %.1f without" % (1 / max(found[-1], 1e-9), *wrong))
    assert 1 / 42 < found[-1] < 1 / 21
    assert wrong[0] < 0.9 * wrong[1]
