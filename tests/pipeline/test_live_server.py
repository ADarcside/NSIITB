"""The program on the laptop: who may do what, and how a recording arrives (pipeline/live/server.py, jobs.py)."""

import http.client
import json
import struct
import time

import cv2
import numpy as np
import pytest

from pipeline.live import jobs, server
from pipeline.live.session import Session
from tests.pipeline.rooms import K, KD, camera, picture


class Call:
    def __init__(self, port):
        self.port = port

    def __call__(self, method, path, body=None, **head):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        c.request(method, path, data, {k.replace("_", "-"): v for k, v in head.items()})
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw), r.headers
        except ValueError:
            return r.status, raw, r.headers


@pytest.fixture
def both(tmp_path, monkeypatch):
    """The two sides on free ports, a site with a viewer page, and the jobs that would have been started."""
    (tmp_path / "site" / "round2").mkdir(parents=True)
    (tmp_path / "site" / "round2" / "index.html").write_text("<html><head></head>viewer</html>")
    (tmp_path / "secret.txt").write_text("secret")
    asked = []
    monkeypatch.setattr(jobs, "start", lambda data, site, kind, name, **args: asked.append((kind, name, args)) or "job_test")
    p = server.Program(tmp_path / "data", tmp_path / "site")
    a, b = server.serve(server.LaptopSide, p, "127.0.0.1", 0), server.serve(server.PhoneSide, p, "127.0.0.1", 0)
    yield p, Call(a.server_port), Call(b.server_port), asked
    a.shutdown()
    b.shutdown()


def shot(i, capture="cap_abcdefgh2345", part=0, x=0.0):
    pose = camera(x, 0.5, 20 * i)
    jpg = cv2.imencode(".jpg", picture(pose, K)[0][:, :, ::-1])[1].tobytes()
    png = cv2.imencode(".png", (picture(pose, KD)[1] * 1000).astype(np.uint16))[1].tobytes()
    text = json.dumps(dict(capture=capture, name="Room 1", size=[5, 3.4, 2.6], i=i, t=0.4 * i, part=part, pose=pose.T.ravel().tolist(),
                           k=K, kd=KD, jpg=len(jpg), png=len(png))).encode()
    return b"NSP1" + struct.pack("<I", len(text)) + text + jpg + png


def test_laptop_side_answers_only_its_own_page(both):
    _, laptop, _, _ = both
    assert laptop("GET", "/")[0] == 200 and laptop("GET", "/api/state")[1]["rooms"] == []
    assert laptop("GET", "/api/state", Host="evil.example")[0] == 403                                  # another name for 127.0.0.1
    assert laptop("POST", "/api/phone", {})[0] == 403                                                  # a form of another site
    assert laptop("POST", "/api/phone", {}, X_Namma="1", Origin="http://evil.example")[0] == 403
    for path in ("/round2/../../secret.txt", "/round2/%2e%2e/%2e%2e/secret.txt", "/../secret.txt", "/round2/..%2f..%2fsecret.txt", "/api/scene/scn_x/plan.jpg"):
        status, body, _ = laptop("GET", path)
        assert status in (403, 404) and b"secret" not in (body if isinstance(body, bytes) else b""), path


def test_phone_side_needs_the_key(both):
    p, _, phone, _ = both
    assert phone("GET", "/capture.html")[0] == 200                                                     # the page is no secret
    assert phone("GET", "/hello")[0] == phone("GET", "/hello", X_Key="wrong")[0] == phone("GET", "/round2/")[0] == 403
    assert phone("GET", "/api/state", X_Key=p.key)[0] == 404                                           # nothing of the laptop side
    status, answer, head = phone("GET", "/hello", X_Key=p.key, Origin="https://adarcside.github.io")
    assert status == 200 and answer["namma"] and head["Access-Control-Allow-Origin"] == "https://adarcside.github.io"
    assert "Access-Control-Allow-Origin" not in phone("GET", "/hello", X_Key=p.key, Origin="https://evil.example")[2]
    status, _, head = phone("GET", f"/round2/?scene=scn_a&key={p.key}")
    assert status == 302 and p.key not in head["Location"] and "HttpOnly" in head["Set-Cookie"]
    assert phone("GET", "/round2/", Cookie=f"namma={p.key}")[0] == 200


def test_recording_arrives_and_is_built_once(both):
    p, _, phone, asked = both
    send = lambda body: phone("POST", "/picture", body, X_Key=p.key)
    for i in (1, 2, 3, 2):                                                                             # one is sent twice
        assert send(shot(i))[0] == 200
    end = dict(capture="cap_abcdefgh2345", name="Room 1", size=[5, 3.4, 2.6], pictures=[1, 2, 3, 4], seconds=2, marks=[], joins={})
    assert phone("POST", "/done", end, X_Key=p.key)[1] == dict(missing=[4])
    send(shot(4))
    assert phone("POST", "/done", end, X_Key=p.key)[1] == dict(job="job_test")
    kind, name, args = asked[0]
    s = Session(args["folder"])
    assert (kind, name, args["size"]) == ("capture", "Room 1", [5.0, 3.4, 2.6])
    assert [f.i for f in s.frames] == [1, 2, 3, 4] and len(list(s.with_depth())) == 4 and s.size == [5.0, 3.4, 2.6]


def test_broken_pictures_are_refused(both):
    p, _, phone, _ = both
    good = shot(1)
    for bad in (b"", b"NSP1", b"NSP1" + struct.pack("<I", 2 ** 31) + b"x", good[:-40], good.replace(b'"i": 1', b'"i": -1'),
                good.replace(b"cap_abcdefgh2345", b"../../../../evil"), b"GET / HTTP/1.1"):
        assert phone("POST", "/picture", bad, X_Key=p.key)[0] == 400
    assert not list((p.data / "captures").iterdir())
    assert phone("GET", "/hello", X_Key=p.key)[0] == 200


def test_film_from_the_phone_is_worked_on_at_once(both):
    p, _, phone, asked = both
    status, answer, _ = phone("POST", "/video?name=..%2Fmy%20film.mp4&room=Room%207&size=6.2x3.9x2.8", b"0123456789", X_Key=p.key)
    assert status == 200 and answer == dict(job="job_test")
    kind, name, args = asked[0]
    assert (kind, name, args["size"]) == ("video", "Room 7", [6.2, 3.9, 2.8])
    files = list((p.data / "files").iterdir())
    assert len(files) == 1 and str(files[0]) == args["file"] and files[0].read_bytes() == b"0123456789"


def test_nonsense_is_refused_not_stored(both):
    p, laptop, phone, asked = both
    key, mine = dict(X_Key=p.key), dict(X_Namma="1")
    for body in (b'{"x": 1e999}', b'{"x": NaN}', b'[1]', b'{'):
        assert phone("POST", "/live", body, **key)[0] == 400
    for more in (dict(pictures=["a"]), dict(marks=[1]), dict(joins=[1]), dict(joins={"a": [0] * 16}), dict(seconds="long")):
        assert phone("POST", "/done", dict(capture="cap_abcdefgh2345", pictures=[], **more) if "pictures" not in more else dict(capture="cap_abcdefgh2345", **more), **key)[0] == 400
    for size in ("-6 -4 -3", "0 0 0", "6,21", "big"):
        assert phone("POST", "/video?room=R&size=" + size.replace(" ", "%20"), b"film", **key)[0] == 400
    assert phone("GET", "/capture/%00", **key)[0] == laptop("GET", "/%00")[0] == 404
    assert laptop("GET", "/api/state")[1]["coming"] == [] and not asked
    assert laptop("POST", "/api/job", dict(kind="scan"), **mine)[0] == 400


def test_picture_after_done_does_not_open_the_recording_again(both):
    p, laptop, phone, asked = both
    for i in (1, 2):
        assert phone("POST", "/picture", shot(i), X_Key=p.key)[0] == 200
    assert phone("POST", "/done", dict(capture="cap_abcdefgh2345", pictures=[1, 2]), X_Key=p.key)[1]["job"]
    assert phone("POST", "/picture", shot(3), X_Key=p.key)[1]["closed"]
    assert laptop("GET", "/api/state")[1]["coming"] == [] and len(asked) == 1


def test_upload_that_breaks_off_leaves_nothing(both):
    p, _, phone, _ = both
    c = http.client.HTTPConnection("127.0.0.1", phone.port, timeout=20)
    c.putrequest("POST", "/video?name=a.mp4&room=R")
    c.putheader("X-Key", p.key)
    c.putheader("Content-Length", "1000000")
    c.endheaders()
    c.send(b"x" * 1000)
    c.close()
    for _ in range(50):
        time.sleep(0.1)
        if not list((p.data / "files").iterdir()):
            break
    assert not list((p.data / "files").iterdir())


def test_job_that_was_killed_says_so(tmp_path):
    folder = tmp_path / "jobs" / "job_dead"
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps(dict(id="job_dead", kind="capture", name="Room", args={}, state="running", text="Working", percent=30,
                                                     started=1.0, beat=1.0, data=str(tmp_path), site=str(tmp_path))))
    job = jobs.read(tmp_path)[0]
    assert job["state"] == "failed" and job["text"]
