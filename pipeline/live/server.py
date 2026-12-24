"""
Namma Space: the program on the laptop. Two small web servers, Python's own library only.

  this laptop   http://localhost:8000   start page, Fix page and the walkthrough. Reachable from this laptop only.
  the phone     http://<laptop>:8765    opened by the Phone button. Takes pictures from a phone that knows the key in the QR code,
                                        and lets that phone walk through the finished room.

Every change needs a header that other web sites cannot send, and the phone side needs the key. Nothing leaves the local network.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import shutil
import socket
import struct
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from pipeline.live import jobs, plan
from pipeline.live.session import Writer, write_whole

PAGE = Path(__file__).parent / "page"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/json", ".jpg": "image/jpeg", ".png": "image/png", ".svg": "image/svg+xml",
         ".wasm": "application/wasm", ".glb": "model/gltf-binary", ".webmanifest": "application/manifest+json"}
SCENE = re.compile(r"scn_[a-z2-7]{12}")
CAPTURE = re.compile(r"cap_[a-z2-7]{12}")
MOST_PICTURE, MOST_JSON = 6 * 1024 ** 2, 2 * 1024 ** 2
HOSTED = "https://adarcside.github.io/namma-space/round2/capture.html"


class Bad(Exception):
    """An answer other than 200."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code = code


def clean_name(text: Any, most: int = 60) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f<>\"\\/|?*:]", " ", str(text or ""))).strip()[:most] or "Room"


def read_json(raw: bytes) -> Any:
    """Json without numbers that are none (NaN, Infinity, 1e999): browsers cannot read those back."""
    try:
        v = json.loads(raw)
        json.dumps(v, allow_nan=False)
        return v
    except (ValueError, RecursionError):
        raise Bad(400, "bad json") from None


def clean_size(v: Any) -> Optional[List[float]]:
    """[length, width, height] in metres, or None."""
    try:
        size = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return size if len(size) == 3 and all(1.0 <= x <= 200 for x in size) else None


class Program:
    """What both servers share."""

    def __init__(self, data: Path, site: Path, hosted: str = HOSTED) -> None:
        self.data, self.site, self.hosted = data, site, hosted
        for sub in ("captures", "jobs", "files"):
            (data / sub).mkdir(parents=True, exist_ok=True)
        (site / "round2").mkdir(parents=True, exist_ok=True)
        self.key = self._key()
        self.phone: Optional[ThreadingHTTPServer] = None
        self.lock = threading.Lock()
        self.open: Dict[str, Writer] = {}                              # recordings that are coming in
        self.seen: Dict[str, Any] = dict(at=0.0)                       # what the phone said last
        self.drone: Any = None
        self.stop = threading.Event()

    def _key(self) -> str:
        """Stays the same over restarts, so that a phone does not have to scan the code again."""
        path = self.data / "phone.key"
        if not path.is_file():
            path.write_text(secrets.token_urlsafe(9), encoding="utf-8")
        return path.read_text(encoding="utf-8").strip()

    # ---------- rooms ----------

    def scene(self, scene_id: str) -> Path:
        path = self.site / "round2" / scene_id
        if not SCENE.fullmatch(scene_id) or not (path / "manifest.json").is_file():
            raise Bad(404, "no such room")
        return path

    def rooms(self) -> List[Dict[str, Any]]:
        try:
            listed = json.loads((self.site / "round2" / "rooms.json").read_text(encoding="utf-8"))["rooms"]
        except (OSError, ValueError, KeyError):
            return []
        out = []
        for r in listed:
            path = self.site / "round2" / str(r.get("scene_id"))
            if not SCENE.fullmatch(path.name) or not (path / "manifest.json").is_file():
                continue
            item = dict(scene=path.name, name=r.get("name", ""), kind=r.get("kind", ""), changed=(path / "manifest.json").stat().st_mtime)
            try:
                made = json.loads((path / "build.json").read_text(encoding="utf-8"))
                item.update({k: made.get(k) for k in ("option", "size_m", "note", "not_seen_m2", "sketch")})
            except (OSError, ValueError):
                pass
            out.append(item)
        return sorted(out, key=lambda r: -r["changed"])

    def state(self) -> Dict[str, Any]:
        with self.lock:
            coming = [dict(id=c, name=w.info["name"], pictures=len(w.known), size=w.info.get("size_m")) for c, w in self.open.items()]
        return dict(rooms=self.rooms(), jobs=jobs.read(self.data)[:12], phone=self.phone_state(), coming=coming,
                    drone=self.drone.state() if self.drone else None)

    # ---------- the phone ----------

    def phone_state(self) -> Dict[str, Any]:
        if not self.phone:
            return dict(open=False)
        port, address = self.phone.server_port, own_address()
        here = f"{address}:{port}"
        return dict(open=True, address=here, link=f"{self.hosted}#laptop={here}&key={self.key}", direct=f"http://{here}/capture.html#key={self.key}",
                    last=time.time() - self.seen["at"] if self.seen["at"] else None, live=self.seen.get("live"))

    def open_phone(self, port: int = 8765) -> None:
        with self.lock:
            if self.phone:
                return
            self.phone = serve(PhoneSide, self, "0.0.0.0", port)

    def closed(self, capture: str) -> bool:
        """Was this recording finished before?"""
        try:
            return CAPTURE.fullmatch(capture) is not None and capture not in self.open and bool(
                json.loads((self.data / "captures" / capture / "session.json").read_text(encoding="utf-8")).get("done"))
        except (OSError, ValueError):
            return False

    def writer(self, capture: str, name: str = "", size: Any = None) -> Writer:
        if not CAPTURE.fullmatch(capture):
            raise Bad(400, "bad recording number")
        with self.lock:
            w = self.open.get(capture)
            if w is None:
                w = self.open[capture] = Writer(self.data / "captures" / capture, "phone", clean_name(name), clean_size(size),
                                                device="phone", capture_id=capture)
            return w

    def picture(self, body: bytes) -> Dict[str, Any]:
        """One picture: "NSP1", length of the text, text (json), photo (jpg), depth (png)."""
        if body[:4] != b"NSP1" or len(body) < 8:
            raise Bad(400, "not a picture")
        n = struct.unpack("<I", body[4:8])[0]
        v = read_json(body[8:8 + n])
        try:
            a, b = int(v.get("jpg") or 0), int(v.get("png") or 0)
            jpg, png = body[8 + n:8 + n + a], body[8 + n + a:8 + n + a + b]
            pose = None if v.get("pose") is None else np.array(v["pose"], float).reshape(4, 4).T
            i, t, part = int(v["i"]), float(v["t"]), int(v.get("part", 0))
            k, kd, move = (None if v.get(key) is None else [float(x) for x in v[key]] for key in ("k", "kd", "move"))
            if len(jpg) != a or len(png) != b or not 1 <= i < 10 ** 6 or (pose is not None and not np.isfinite(pose).all()):
                raise ValueError
            if (a and jpg[:2] != b"\xff\xd8") or (b and png[:8] != b"\x89PNG\r\n\x1a\n") or any(q and len(q) != 6 for q in (k, kd, move)):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Bad(400, "broken picture") from None
        if self.closed(str(v.get("capture"))):                         # sent again after DONE, because the answer got lost
            return dict(have=i, closed=True)
        w = self.writer(str(v.get("capture")), v.get("name", ""), v.get("size"))
        w.add(t, pose, jpg or None, k, png or None, kd, part, i, move)
        self.seen["at"] = time.time()
        return dict(have=len(w.known))

    def done(self, v: Dict[str, Any]) -> Dict[str, Any]:
        """The phone has sent everything: close the recording and build the room. joins: where the later parts of an interrupted
        recording begin, as well as the person could match it."""
        capture = str(v.get("capture"))
        try:
            want = [int(i) for i in v.get("pictures", [])][:100000]
            marks = [dict(name=clean_name(m.get("name")), position=[float(x) for x in m["position"]][:3], source=str(m.get("source", "person"))[:20])
                     for m in v.get("marks", [])[:200]]
            joins = {str(int(k)): [float(x) for x in m] for k, m in dict(v.get("joins") or {}).items() if len(m) == 16}
            seconds = float(v.get("seconds") or 0)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Bad(400, "broken list") from None
        w = self.writer(capture, v.get("name", ""), v.get("size"))
        missing = [i for i in want if i not in w.known]
        if missing:
            return dict(missing=missing[:500])
        write_whole(w.folder / "marks.json", json.dumps(marks, ensure_ascii=False))
        w.info.update(name=clean_name(v.get("name")), size_m=clean_size(v.get("size")), joins=joins)
        w.close(seconds=seconds)
        with self.lock:
            self.open.pop(capture, None)
        for job in jobs.read(self.data):
            if job["args"].get("folder") == str(w.folder) and job["state"] in ("waiting", "running", "ready"):
                return dict(job=job["id"])
        return dict(job=jobs.start(self.data, self.site, "capture", w.info["name"], folder=str(w.folder), size=w.info["size_m"]))


def own_address() -> str:
    """This laptop's address on the local network. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def qr(text: str) -> bytes:
    code = cv2.QRCodeEncoder_create().encode(text)
    big = cv2.resize(cv2.copyMakeBorder(code, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=255), None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
    return cv2.imencode(".png", big)[1].tobytes()


# ---------- both servers ----------

class Side(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    program: Program
    timeout = 30                                                       # seconds without a byte

    def log_message(self, *a: Any) -> None:                            # without a console the standard one would fail
        pass

    def answer(self, body: Any = None, code: int = 200, kind: str = "application/json", **head: str) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in {**self.extra(), **head}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def extra(self) -> Dict[str, str]:
        return {}

    def file(self, root: Path, rel: str, inject: bytes = b"") -> None:
        """A file below root; never anything else."""
        rel = urllib.parse.unquote(rel)
        if "\0" in rel:
            raise Bad(404, "not found")
        path = (root / rel.lstrip("/")).resolve()
        root = root.resolve()
        if path != root and root not in path.parents:
            raise Bad(404, "not found")
        if path.is_dir():
            path = path / "index.html"
        if not path.is_file() or any(p.startswith(".") for p in path.relative_to(root).parts):
            raise Bad(404, "not found")
        size, kind = path.stat().st_size, TYPES.get(path.suffix.lower(), "application/octet-stream")
        if inject and path.name == "index.html":
            return self.answer(path.read_bytes().replace(b"<head>", b"<head>" + inject, 1), kind=kind)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-cache" if path.suffix in (".html", ".json", ".spz", ".js") else "max-age=600")
        for k, v in self.extra().items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

    def length(self, most: int) -> int:
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise Bad(411, "length missing") from None
        if not 0 <= n <= most:
            self.close_connection = True
            raise Bad(413, "too large")
        return n

    def body(self, most: int = MOST_JSON) -> bytes:
        n = self.length(most)
        data = self.rfile.read(n)
        if len(data) != n:
            raise Bad(400, "cut off")
        return data

    def upload(self, q: Dict[str, str]) -> Dict[str, str]:
        """A video, a scan or a recording from the phone; may be several gigabytes."""
        n, name = self.length(40 * 1024 ** 3), clean_name(Path(q.get("name", "file")).name, 80).replace(" ", "_")
        if shutil.disk_usage(self.program.data).free < n + 2 * 1024 ** 3:
            self.close_connection = True
            raise Bad(507, "not enough free space on this laptop")
        out = self.program.data / "files" / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        part, left = out.with_name(out.name + ".part"), n
        try:
            with open(part, "wb") as f:
                while left:
                    block = self.rfile.read(min(left, 1 << 20))
                    if not block:
                        raise Bad(400, "the upload was cut off")
                    f.write(block)
                    left -= len(block)
            part.replace(out)
        finally:                                                       # also when the connection broke
            part.unlink(missing_ok=True)
        return dict(file=out.name)

    def json(self) -> Dict[str, Any]:
        v = read_json(self.body() or b"{}")
        if not isinstance(v, dict):
            raise Bad(400, "bad json")
        return v

    def handle_one(self, work: Any) -> None:
        url = urllib.parse.urlsplit(self.path)
        try:
            self.check(url)
            work(url.path, dict(urllib.parse.parse_qsl(url.query)))
        except Bad as e:
            self.close_connection = self.close_connection or self.command == "POST"            # its body may not have been read
            self.answer(dict(error=str(e)), e.code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            self.close_connection = True
            try:
                self.answer(dict(error="something went wrong on the laptop"), 500)
            except OSError:
                pass

    def check(self, url: urllib.parse.SplitResult) -> None:
        raise NotImplementedError

    def do_GET(self) -> None:
        self.handle_one(self.get)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        self.handle_one(self.post)

    def get(self, path: str, q: Dict[str, str]) -> None:
        raise Bad(404, "not found")

    def post(self, path: str, q: Dict[str, str]) -> None:
        raise Bad(404, "not found")


class LaptopSide(Side):
    """Start page, Fix page, walkthrough. Only for browsers on this laptop."""

    def check(self, url: urllib.parse.SplitResult) -> None:
        port = self.server.server_port                                 # type: ignore[attr-defined]
        if self.headers.get("Host") not in (f"localhost:{port}", f"127.0.0.1:{port}"):
            raise Bad(403, "open this page as http://localhost")
        if self.command == "POST" and (self.headers.get("X-Namma") != "1" or self.headers.get("Origin", "").split("//")[-1] not in (
                "", f"localhost:{port}", f"127.0.0.1:{port}")):
            raise Bad(403, "not from this page")

    def get(self, path: str, q: Dict[str, str]) -> None:
        p = self.program
        if path == "/":
            return self.file(PAGE, "home.html")
        if path.startswith("/round2"):
            return self.file(p.site, path)
        if path == "/api/hello":
            return self.answer(dict(namma=True))
        if path == "/api/state":
            return self.answer(p.state())
        if path == "/api/qr.png":
            return self.answer(qr(p.phone_state()["link" if q.get("kind") != "direct" else "direct"]) if p.phone else b"", kind="image/png")
        m = re.fullmatch(r"/api/scene/(scn_\w+)/(plan\.jpg|plan\.json|build\.json|fixes\.json|things)", path)
        if m:
            scene, what = p.scene(m[1]), m[2]
            if what.startswith("plan"):
                plan.picture(scene)
            if what == "things":
                from pipeline.live import fixes
                return self.answer(fixes.things(scene))
            return self.file(scene, what) if (scene / what).is_file() else self.answer({})
        if path.startswith("/api/drone") and p.drone:
            return self.answer(p.drone.state(full=True))
        return self.file(PAGE, path)

    def post(self, path: str, q: Dict[str, str]) -> None:
        p = self.program
        if path == "/api/phone":
            self.body()
            p.open_phone()
            return self.answer(p.phone_state())
        if path == "/api/upload":
            return self.answer(self.upload(q))
        if path == "/api/job":
            v = self.json()
            if "again" in v:
                return self.answer(dict(job=jobs.again(p.data, str(v["again"]))))
            kind, file = str(v.get("kind")), p.data / "files" / Path(str(v.get("file"))).name
            if kind not in ("scan", "video", "recording") or not file.is_file():
                raise Bad(400, "unknown job or file")
            more = dict(up=v["up"], flip=bool(v.get("flip"))) if kind == "scan" and v.get("up") in ("auto", "y", "z", "-y", "-z") else {}
            return self.answer(dict(job=jobs.start(p.data, p.site, kind, clean_name(v.get("name")), file=str(file), size=clean_size(v.get("size")), **more)))
        m = re.fullmatch(r"/api/scene/(scn_\w+)/(fixes|name|things)", path)
        if m:
            from pipeline.live import fixes
            return self.answer(fixes.from_page(p.scene(m[1]), m[2], self.json(), p.site))
        if path.startswith("/api/drone/"):
            from pipeline.live import dronepage
            return self.answer(dronepage.command(p, path.rsplit("/", 1)[1], self.json()))
        if path == "/api/quit":
            self.body()
            self.answer(dict(ok=True))
            return p.stop.set()
        raise Bad(404, "not found")


class PhoneSide(Side):
    """Takes pictures from the phone that scanned the QR code, and shows it the finished room."""

    def origin(self) -> str:
        o = self.headers.get("Origin", "")
        hosted = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(self.program.hosted))
        return o if o in (hosted, "http://" + self.headers.get("Host", "?")) or re.fullmatch(r"http://localhost(:\d+)?", o) else ""

    def extra(self) -> Dict[str, str]:
        o = self.origin()
        return {"Access-Control-Allow-Origin": o, "Vary": "Origin"} if o else {}

    def do_OPTIONS(self) -> None:
        self.answer(b"", 204 if self.origin() else 403, Access_Control_Allow_Methods="GET, POST", Access_Control_Allow_Private_Network="true",
                    Access_Control_Allow_Headers="content-type, x-key", Access_Control_Max_Age="600")

    def key_ok(self, given: Optional[str]) -> bool:
        return hmac.compare_digest((given or "").encode(), self.program.key.encode())

    def check(self, url: urllib.parse.SplitResult) -> None:
        if url.path in ("/capture.html", "/capture-sw.js") or (url.path.startswith("/capture/") and self.command in ("GET", "HEAD")):
            return                                                     # the page itself holds nothing secret
        if self.command == "GET" and url.path.startswith("/round2"):
            if self.key_ok(dict(urllib.parse.parse_qsl(url.query)).get("key")):
                return
            if any(self.key_ok(c.partition("=")[2]) for c in self.headers.get("Cookie", "").split("; ") if c.startswith("namma=")):
                return
            raise Bad(403, "scan the QR code on the laptop")
        if not self.key_ok(self.headers.get("X-Key")):
            time.sleep(0.3)
            raise Bad(403, "wrong key: scan the QR code on the laptop again")

    def get(self, path: str, q: Dict[str, str]) -> None:
        p = self.program
        if path == "/capture.html" or path == "/capture-sw.js" or path.startswith("/capture/"):
            return self.file(PAGE, path)
        if path == "/hello":
            p.seen["at"] = time.time()
            return self.answer(dict(namma=True, laptop=socket.gethostname()[:40]))
        if path == "/job":
            job = next((j for j in jobs.read(p.data) if j["id"] == q.get("id")), None)
            return self.answer({k: job.get(k) for k in ("id", "name", "state", "text", "percent", "scene")} if job else {})
        if path.startswith("/round2"):
            if q.get("key"):                                           # keep the key out of the address from now on
                rest = urllib.parse.urlencode({k: v for k, v in q.items() if k != "key"})
                return self.answer(b"", 302, kind="text/plain", Location=path + ("?" + rest if rest else ""),
                                   Set_Cookie=f"namma={p.key}; HttpOnly; SameSite=Strict; Path=/round2")
            return self.file(p.site, path, inject=b"<script>" + (PAGE / "sha256.js").read_bytes() + b"</script>")
        raise Bad(404, "not found")

    def post(self, path: str, q: Dict[str, str]) -> None:
        p = self.program
        if path == "/picture":
            return self.answer(p.picture(self.body(MOST_PICTURE)))
        if path == "/live":
            v = self.json()
            p.seen.update(at=time.time(), live=v)
            return self.answer(dict(ok=True))
        if path == "/done":
            return self.answer(p.done(self.json()))
        if path == "/video":                                           # a film for one room: work on it at once
            size = clean_size(re.split(r"[x\s]+", q["size"].strip().replace(",", "."))) if q.get("size") else None
            if q.get("size") and not size:
                self.close_connection = True
                raise Bad(400, "length, width and height have to be metres from 1 to 200, like 6.2x3.9x2.8")
            got = self.upload(q)
            return self.answer(dict(job=jobs.start(p.data, p.site, "video", clean_name(q.get("room")), file=str(p.data / "files" / got["file"]), size=size)))
        raise Bad(404, "not found")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    MOST = 96                                                          # connections at once; a phone needs about six

    def __init__(self, *a: Any) -> None:
        self.places = threading.BoundedSemaphore(self.MOST)
        super().__init__(*a)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.places.acquire(blocking=False):                    # somebody opens connections without end
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.places.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.places.release()

    allow_reuse_address = sys.platform != "win32"                      # on Windows two programs could otherwise share the port


def serve(side: type, program: Program, host: str, port: int) -> ThreadingHTTPServer:
    server = Server((host, port), type(side.__name__, (side,), dict(program=program)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
