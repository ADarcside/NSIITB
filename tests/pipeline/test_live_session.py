"""The capture folder (pipeline/live/session.py): nothing that was recorded may get lost."""

import json
import zipfile

import numpy as np
import pytest

from pipeline.live.session import CaptureError, Session, Writer, unpack
from tests.pipeline.rooms import KD, K, SIZE, camera, picture


def record(folder, count=3, **more):
    w = Writer(folder, "phone", "K-720", SIZE, **more)
    for i in range(count):
        pose = camera(0.2 * i, 0.5, 30 * i)
        rgb, depth = picture(pose, KD)
        w.add(0.2 * i, pose, rgb if i % 2 == 0 else None, KD if i % 2 == 0 else None, depth, KD)
    return w


def test_roundtrip(tmp_path):
    record(tmp_path / "a").close()
    s = Session(tmp_path / "a")
    assert (s.name, s.option, s.size, s.info["done"], len(s.frames)) == ("K-720", "phone", list(SIZE), True, 3)
    assert [f.image is not None for f in s.frames] == [True, False, True]
    pose = camera(0.2, 0.5, 30)
    rgb, depth = picture(pose, KD)
    assert np.allclose(s.frames[1].pose, pose, atol=1e-5)
    assert np.abs(s.frames[1].read_depth() - depth).max() < 0.001
    assert s.frames[0].read_image().shape == (160, 120, 3)


def test_cut_off_recording_is_still_good_and_can_go_on(tmp_path):
    w = record(tmp_path / "a")                            # never closed, as after a crash
    first = (tmp_path / "a/depth/000001.png").read_bytes()
    capture = w.info["capture_id"]
    with open(tmp_path / "a/poses.jsonl", "a") as f:
        f.write('{"i": 4, "t": 0.8, "pose": [1, 0')
    (tmp_path / "a/depth/000002.png").write_bytes(b"")
    assert [f.i for f in Session(tmp_path / "a").frames] == [1, 3]
    w = Writer(tmp_path / "a", "phone", "K-720", SIZE)
    w.add(5.0, camera(0, 0, 0), depth=picture(camera(0, 0, 0), KD)[1], kd=KD, part=1)
    w.close()
    s = Session(tmp_path / "a")
    assert [f.i for f in s.frames] == [1, 3, 4] and [f.part for f in s.frames] == [0, 0, 1]
    assert s.info["capture_id"] == capture
    assert (tmp_path / "a/depth/000001.png").read_bytes() == first


def test_photos_without_position_are_kept(tmp_path):
    w = record(tmp_path / "a", 1)
    w.add(1.0, None, picture(camera(0, 0, 0), K)[0], K)
    w.close()
    s = Session(tmp_path / "a")
    assert len(s.frames) == 2 and s.frames[1].pose is None
    assert len(list(s.with_image())) == 1


def test_zip_takes_only_capture_files(tmp_path):
    record(tmp_path / "a").close()
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z:
        for p in (tmp_path / "a").rglob("*.*"):
            z.write(p, "K-720/" + p.relative_to(tmp_path / "a").as_posix())
        z.writestr("K-720/frames/../../../evil.jpg", b"x")
        z.writestr("K-720/run.exe", b"x")
    s = Session(unpack(tmp_path / "a.zip", tmp_path / "out"))
    assert len(s.frames) == 3
    assert not list(tmp_path.rglob("evil*")) and not list((tmp_path / "out").rglob("*.exe"))
    with zipfile.ZipFile(tmp_path / "b.zip", "w") as z:
        z.writestr("photo.jpg", b"x")
    with pytest.raises(CaptureError, match="not a Namma Space recording"):
        unpack(tmp_path / "b.zip", tmp_path / "out2")


def test_file_names_cannot_leave_the_folder(tmp_path):
    record(tmp_path / "a", 1).close()
    (tmp_path / "secret.jpg").write_bytes(b"x")
    line = json.loads((tmp_path / "a/poses.jsonl").read_text().splitlines()[0])
    line.update(i=2, image="../secret.jpg", depth=None)
    with open(tmp_path / "a/poses.jsonl", "a") as f:
        f.write(json.dumps(line) + "\n")
    assert len(Session(tmp_path / "a").frames) == 1


def test_empty_recording_says_so(tmp_path):
    Writer(tmp_path / "a", "phone", "x").close()
    with pytest.raises(CaptureError, match="empty"):
        Session(tmp_path / "a")


def test_pictures_from_several_connections_stay_together(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    w = Writer(tmp_path / "a", "phone", "x")

    def send(n):
        depth = np.full((8, 6), 1 + n / 100, np.float32)
        pose = np.eye(4)
        pose[0, 3] = n
        w.add(n, pose, depth=depth, kd=(5, 5, 3, 4, 6, 8))
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(send, range(120)))
    w.close()
    frames = Session(tmp_path / "a").frames
    assert sorted(f.t for f in frames) == list(range(120)) and [f.i for f in frames] == list(range(1, 121))
    assert all(abs(f.read_depth()[0, 0] - (1 + f.pose[0, 3] / 100)) < 0.001 for f in frames)
