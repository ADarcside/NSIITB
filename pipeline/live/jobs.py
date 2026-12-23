"""
Namma Space: work that takes minutes. Each job is a process of its own that writes its state to a small file, so a closed
page, a restarted program or a crash in one job never hurts anything else.

    <data>/jobs/<id>/job.json    kind, name, state (running, ready, done, failed), text for the operator, percent, scene, beat
    <data>/jobs/<id>/log.txt     everything the job said

ready means: the room can be walked in, and the picture is still getting better.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pipeline.live.session import CaptureError, Session, new_id, unpack, write_whole
from pipeline.scan import ScanError, make_id, plain_output

ROOT = Path(__file__).resolve().parents[2]
SILENT = 90.0                             # seconds without a sign of life: the job was stopped (the very first run is slow)

# what a log line means for the operator, and how far the work is
STEPS = (
    ("pictures from", 8, "Finding where the camera was"),
    ("photos placed", 24, "Measuring depth from the film"),
    ("percent of it confirmed", 40, "Measuring the room"),
    ("photo pairs match", 30, "Placing the photos"),
    ("depth within", 38, "Measuring the room"),
    ("measured", 42, "Building walls and floor"),
    ("surface ready", 46, "Taking colours from the photos"),
    ("colours taken", 50, "Writing the room"),
    ("whole room", 88, "Working on small details"),
    ("details:", 96, "Last touches"),
)


class State:
    """The job's own side: writes job.json, also every few seconds as a sign of life."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.path = folder, folder / "job.json"
        self.data: Dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        self.lock, self.live, self.sketch = threading.Lock(), True, False
        self.set(state="running", text="Starting", percent=1, pid=os.getpid())
        threading.Thread(target=self._beat, daemon=True).start()

    def set(self, **more: Any) -> None:
        with self.lock:
            self.data.update(more, beat=time.time())
            write_whole(self.path, json.dumps(self.data, ensure_ascii=False))

    def _beat(self) -> None:
        while self.live:
            time.sleep(3)
            if self.live:
                self.set()

    def say(self, text: str) -> None:
        print(text, flush=True)
        for word, percent, meaning in STEPS:
            if word in text:
                busy = self.data.get("state") == "ready"
                self.set(percent=max(percent, self.data.get("percent", 0)), text="Ready. The picture is getting sharper" if busy and not self.sketch
                         else f"The sketch is ready. {meaning}" if self.sketch else meaning)

    def ready(self, scene: Path, sketch: bool = False) -> None:
        self.sketch = sketch
        self.set(state="ready", scene=scene.name, percent=self.data["percent"] if sketch else max(52, self.data["percent"]),
                 text="The sketch is ready. The room is being measured" if sketch else "Ready. The picture is getting sharper")

    def end(self, **more: Any) -> None:
        self.live = False
        self.set(percent=100, ended=time.time(), **more)


def start(data: Path, site: Path, kind: str, name: str, **args: Any) -> str:
    """Starts a job and returns its id."""
    job = new_id("job")
    folder = data / "jobs" / job
    folder.mkdir(parents=True)
    now = time.time()
    write_whole(folder / "job.json", json.dumps(dict(id=job, kind=kind, name=name, state="waiting", text="Waiting", percent=0, started=now,
                                                     beat=now, site=str(site), data=str(data), args=args), ensure_ascii=False))
    with open(folder / "log.txt", "ab") as log:
        # on its own, so that Ctrl+C in the window of the program does not stop it
        subprocess.Popen([sys.executable, "-m", "pipeline.live.jobs", str(folder)], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=sys.platform != "win32")
    return job


def read(data: Path) -> List[Dict[str, Any]]:
    """All jobs, newest first. A job that has gone silent is reported as stopped."""
    out = []
    for path in (data / "jobs").glob("job_*/job.json"):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if job["state"] in ("waiting", "running", "ready") and time.time() - job.get("beat", 0) > SILENT:
            job.update(state="done" if job.get("scene") else "failed", percent=100,
                       text="Ready" if job.get("scene") else "Stopped before it was finished. Nothing is lost: press AGAIN.")
        out.append(job)
    return sorted(out, key=lambda j: -j.get("started", 0))


def again(data: Path, job_id: str) -> Optional[str]:
    for job in read(data):
        if job["id"] == job_id:
            return start(data, Path(job["site"]), job["kind"], job["name"], **job["args"])
    return None


# ---------- what the jobs do ----------

def capture(state: State, site: Path, name: str, folder: str, size: Optional[List[float]] = None, **_: Any) -> Path:
    from pipeline.live.scene import build
    return build(Session(folder), site, name, size, log=state.say, ready=state.ready)


def recording(state: State, site: Path, name: str, file: str, size: Optional[List[float]] = None, **_: Any) -> Path:
    """A recording that came as one file from the phone."""
    folder = unpack(file, Path(state.data["data"]) / "captures" / Path(file).stem)
    return capture(state, site, name, str(folder), size)


def video(state: State, site: Path, name: str, file: str, size: Optional[List[float]] = None, **_: Any) -> Path:
    """A film: first a sketch, then the measured room under the same address, if the film allows it."""
    from pipeline.live import sketch
    from pipeline.live.scene import build
    from pipeline.live.video import convert
    capture_id = new_id()
    drawn: List[Path] = []

    def ready(pics: List[Any]) -> None:
        drawn.append(sketch.write([p.file for p in pics], site, make_id(name, capture_id), name, size))
        state.ready(drawn[0], sketch=True)
    state.set(text="Taking pictures out of the film", percent=3)
    folder = Path(state.data["data"]) / "captures" / capture_id
    try:
        session = convert(file, folder, name, size, state.say, ready, capture_id)
        return build(session, site, name, size, log=state.say, ready=state.ready)
    except (CaptureError, ScanError) as e:
        if drawn and state.sketch:
            note = drawn[0] / "build.json"
            write_whole(note, json.dumps(dict(json.loads(note.read_text(encoding="utf-8")), note=f"{e}. This sketch stays."), indent=1, ensure_ascii=False))
        raise


def scan(state: State, site: Path, name: str, file: str, size: Optional[List[float]] = None, up: str = "auto", flip: bool = False,
         **_: Any) -> Path:
    from pipeline.tools.import_scan import import_scan
    state.set(text="Finding floor and walls", percent=20)
    return import_scan(Path(file), site, name, size=size, up=up, flip=flip)


KINDS: Dict[str, Callable[..., Path]] = dict(capture=capture, recording=recording, video=video, scan=scan)


def main(argv: Optional[List[str]] = None) -> int:
    plain_output()
    folder = Path((argv or sys.argv[1:])[0])
    state = State(folder)
    d = state.data
    me = (d["started"], d["id"])
    while any(j["state"] in ("waiting", "running") and (j["started"], j["id"]) < me for j in read(folder.parent.parent)):
        state.set(state="waiting", text="Waiting for the room before this one")
        time.sleep(1)
    state.set(state="running", text="Starting")
    try:
        out = KINDS[d["kind"]](state, Path(d["site"]), d["name"], **d["args"])
        state.end(state="done", scene=out.name, text="Ready")
        return 0
    except (CaptureError, ScanError) as e:
        print(e, flush=True)
        state.end(state="done" if state.data.get("scene") else "failed", text=str(e))
    except Exception:                                                  # anything else is a bug: keep the details in the log
        traceback.print_exc()
        state.end(state="done" if state.data.get("scene") else "failed",
                  text="Ready" if state.data.get("scene") else "Something went wrong. The recording is safe. Details are in log.txt.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
