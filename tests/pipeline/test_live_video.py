"""An ordinary film becomes a measured room, or an honest sketch (pipeline/live/video.py, track.py, stereo.py, sketch.py)."""

import json
import struct

import cv2
import numpy as np
import pytest

from pipeline.live import sketch, stereo, video
from pipeline.live.session import CaptureError, unbend
from tests.pipeline.rooms import SIZE, camera, picture

LENS = (250.0, 250.0, 135.0, 240.0, 270, 480)


def way(n):
    """Around the room, always looking across it, up and down in between."""
    out = []
    for i in range(n):
        s = 2 * np.pi * i / n
        x, z = 1.1 * np.cos(s), 0.6 + 0.45 * np.sin(s)
        out.append(camera(x, z, np.degrees(np.arctan2(x, z - 0.2)) + 25 * np.sin(3 * s), 14 * np.sin(5 * s), 1.45 + 0.1 * np.sin(2 * s)))
    return out


def film(path, poses, rate=10):
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), rate, (LENS[4], LENS[5]))
    assert w.isOpened()
    for p in poses:
        w.write(picture(p, LENS, busy=True)[0][:, :, ::-1])
    w.release()
    return path


def test_film_gives_the_room_and_the_lens(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "MOST_DEPTH", 28)                       # enough for this small room, and faster
    true = way(90)
    seen = []
    s = video.convert(film(tmp_path / "film.mp4", true), tmp_path / "capture", "Room", SIZE, ready=seen.append)
    assert len(seen) == 1 and len(seen[0]) > 25                        # the sketch can start before the long work
    assert s.option == "video" and s.info["solved"] and s.info["placed_share"] > 0.9
    k = s.frames[0].k
    assert abs(k[0] / LENS[0] - 1) < 0.02 and abs(s.info["bend"]) < 0.02
    # positions, after laying one path on the other (the room may come out turned by half a circle)
    a = np.array([f.pose[:3, 3] for f in s.frames])
    b = np.array([true[min(89, round(f.t * 10))][:3, 3] for f in s.frames])
    ma, mb = a.mean(0), b.mean(0)
    u, sv, v = np.linalg.svd((a - ma).T @ (b - mb))
    r = v.T @ np.diag([1, 1, np.linalg.det(v.T @ u.T)]) @ u.T
    size = float((sv * [1, 1, np.linalg.det(v.T @ u.T)]).sum() / ((a - ma) ** 2).sum())
    assert abs(size - 1) < 0.03                                        # metres
    assert np.median(np.linalg.norm(size * (a - ma) @ r.T + mb - b, axis=1)) < 0.03
    assert abs(r[1, 1]) > np.cos(np.radians(2))                        # upright
    depth = [f for f in s.frames if f.depth]
    good = [np.abs(f.read_depth() * size - picture(true[min(89, round(f.t * 10))], f.kd)[1])[f.read_depth() > 0] < 0.1 for f in depth[::5]]
    assert len(depth) > 20 and np.concatenate(good).mean() > 0.8


@pytest.mark.parametrize("what", ["dark", "text", "short"])
def test_useless_films_say_so(tmp_path, what):
    path = tmp_path / "film.mp4"
    if what == "text":
        path.write_text("this is not a film")
    elif what == "dark":
        w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (270, 480))
        for _ in range(30):
            w.write(np.zeros((480, 270, 3), np.uint8))
        w.release()
    else:
        film(path, way(400)[:12])
    with pytest.raises(CaptureError):
        video.convert(path, tmp_path / "capture", "Room", SIZE)


def test_long_film_is_read_in_places(tmp_path, monkeypatch):
    path = film(tmp_path / "film.mp4", way(60))
    monkeypatch.setattr(video, "LONG_FILM", 3.0)
    got = video.pictures(path, tmp_path / "pics")
    assert len(got) == 12 and all(p.file.is_file() for p in got)
    assert np.allclose(np.diff([p.t for p in got]), 0.5, atol=0.01)
    for p in got[::4]:
        a = cv2.imread(str(p.file)).astype(float)
        off = [np.abs(a - picture(q, LENS, busy=True)[0][:, :, ::-1]).mean() for q in way(60)]
        assert abs(int(np.argmin(off)) - p.t * 10) < 4


def test_hdr_film_is_read_as_filmed_and_not_changed(tmp_path):
    from pipeline.live import film as hdr_film

    def box(kind, inside):
        return struct.pack(">I4s", 8 + len(inside), kind) + inside

    def numbers(data, bit):                                            # colours, brightness and matrix as eight bits each
        bits = "".join(f"{b:08b}" for b in data)
        return [int(bits[bit + 8 * i:bit + 8 * i + 8], 2) for i in range(3)]

    bits = "1011" * 9 + "00001001" + "00010010" + "00001001" + "0110"  # the numbers do not start at a whole byte
    sps = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
    path = tmp_path / "IMG_0001.MOV"
    path.write_bytes(box(b"ftyp", b"qt  ") + box(b"mdat", bytes(999) + b"\x4e\x01\x93\x01\x12\x80" + bytes(99)) + box(b"moov", box(b"colr", b"nclc" + struct.pack(">HHH", 9, 18, 9)) + box(b"hvcC", sps)))
    before = path.read_bytes()
    how, other = hdr_film.hdr(path)
    assert how == hdr_film.HLG
    f = hdr_film._AsFilmed(path, other)
    read = b"".join(iter(lambda: f.read(7), b""))
    f.close()
    at = before.index(b"colr") + 8
    assert struct.unpack(">HHH", read[at:at + 6]) == (1, 1, 9)
    at = before.index(b"hvcC") + 4
    assert numbers(before[at:], 36) == [9, 18, 9] and numbers(read[at:], 36) == [1, 1, 9]
    assert before.count(b"\x4e\x01\x93\x01\x12\x80") == 1 and read.count(b"\x4e\x01\x93\x01\x01\x80") == 1
    assert len(read) == len(before) and path.read_bytes() == before
    assert hdr_film.hdr(film(tmp_path / "film.mp4", way(3))) == (0, {})


@pytest.mark.parametrize("how, wall", [(18, 191), (16, 148)])          # a white wall in both kinds of HDR
def test_hdr_colours_look_normal(how, wall):
    from pipeline.live.film import normal
    grey = normal(np.repeat(np.arange(256, dtype=np.uint8), 3).reshape(1, 256, 3), how)[0].astype(int)
    assert (np.ptp(grey, axis=1) <= 2).all() and (np.diff(grey[:, 1]) >= 0).all()
    assert 210 < grey[wall, 1] < 240 and grey[wall + 40, 1] > grey[wall, 1] + 8       # what is brighter than a wall still differs
    b, g, r = normal(np.uint8([[[wall - 36, wall - 24, wall - 12]]]), how)[0, 0].astype(int)
    assert r > g + 10 and g > b + 10
    img = np.uint8([[[1, 2, 3]]])
    assert normal(img, 0) is img


def test_sketch_is_marked_and_has_no_places(tmp_path):
    files = []
    for i, p in enumerate(way(12)):
        files.append(tmp_path / f"{i}.jpg")
        cv2.imwrite(str(files[-1]), picture(p, LENS)[0][:, :, ::-1])
    out = sketch.write(files, tmp_path / "site", "abcdefgh2345", "Room", SIZE)
    made = json.loads((out / "build.json").read_text(encoding="utf-8"))
    assert made["sketch"] and "Nothing is measured" in made["note"]
    assert json.loads((out / "pois.json").read_text(encoding="utf-8"))["pois"] == []
    assert json.loads((out / "grid.json").read_text(encoding="utf-8"))["width"] > 40


def test_lens_is_straightened():
    pose, bend = camera(1.0, 0.6, 40), 0.06
    k = np.array(LENS)
    y, x = np.mgrid[0:480, 0:270].astype(np.float32)
    x, y = (x + 0.5 - k[2]) / k[0], (y + 0.5 - k[3]) / k[1]
    g = 1 + bend * (x * x + y * y)
    to = [(v * g * f + c - 0.5).astype(np.float32) for v, f, c in ((x, k[0], k[2]), (y, k[1], k[3]))]
    flat = picture(pose, LENS)[0]
    bent = cv2.remap(flat, *to, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    inner = (slice(40, -40), slice(20, -20))
    off = lambda a: np.abs(a.astype(float) - flat)[inner].mean()
    assert off(unbend(bent, k, bend)) < 0.35 * off(bent)


def test_depth_on_planes_of_the_room():
    poses = [camera(0.6 + 0.12 * i, 0.9, 10 + 2 * i, -8 + 3 * i) for i in range(5)]
    look = lambda p: stereo.view(picture(p, LENS, busy=True)[0], (p[:3, :3] * [1, -1, -1]).T, p[:3, 3], LENS)
    views = [look(p) for p in poses]
    z, sure = stereo.depth(views[2], [views[i] for i in (0, 1, 3, 4)], SIZE)
    h, w = z.shape
    true = picture(poses[2], (LENS[0] * w / 270, LENS[1] * h / 480, w / 2, h / 2, w, h))[1]
    ok = (z > 0) & (true < 5)
    assert ok.mean() > 0.8 and (np.abs(z - true)[ok] < 0.06).mean() > 0.8
