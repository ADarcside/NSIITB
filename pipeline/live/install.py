"""
Namma Space: makes the program on the laptop ready. Run once, with internet, before the first use:

    python -m pipeline.live.install [--site ../namma-space] [--no-icon]

It checks the Python packages, builds a small test room (the first run of every step is slow because it is translated for this
processor; afterwards it starts at once) and puts an icon on the desktop.
"""

from __future__ import annotations

import argparse
import importlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from pipeline.scan import plain_output

NEEDED = dict(numpy="numpy", scipy="scipy", numba="numba", cv2="opencv-python-headless")
REPO = Path(__file__).resolve().parents[2]


def missing() -> List[str]:
    out = []
    for module, package in NEEDED.items():
        try:
            importlib.import_module(module)
        except ImportError:
            out.append(package)
    return out


def warm_up() -> float:
    """Films and builds the test room with every step that a real one needs. Returns the seconds it took."""
    from pipeline.live import align
    from pipeline.live.scene import build
    from pipeline.live.testroom import record, walk
    began = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        session = record(Path(folder) / "capture", walk(24), busy=True)
        align.align(session.placed()[:12])
        build(session, Path(folder) / "site", "Warm up", seconds=20, log=lambda text: None)
        from pipeline.live import stereo
        views = [stereo.view(f.read_image(), f.pose[:3, :3].T * [[1], [-1], [-1]], f.pose[:3, 3], f.k) for f in session.placed()[:4]]
        rig = stereo.Together([stereo.depth(views[0], views[1:], session.size)[0]] * 4, views, [[1, 2]] * 4)
        rig.check(session.size)
    return time.time() - began


def icon(site: Path, data: Optional[Path]) -> Path:
    """An icon on the desktop that starts the program without a console window."""
    extra = ["--site", str(site.resolve())] + (["--data", str(data.resolve())] if data else [])
    desktop = Path.home() / "Desktop"
    if sys.platform == "win32":
        python = Path(sys.executable).with_name("pythonw.exe")
        # the real desktop may lie in OneDrive, so Windows is asked for it; values go in as variables, not as text of the script
        script = ("$s = New-Object -ComObject WScript.Shell; $f = Join-Path $s.SpecialFolders('Desktop') 'Namma Space.lnk'; "
                  "$l = $s.CreateShortcut($f); $l.TargetPath = $env:NS_PYTHON; $l.Arguments = $env:NS_ARGS; "
                  "$l.WorkingDirectory = $env:NS_REPO; $l.Save(); $f")
        args = subprocess.list2cmdline(["-m", "pipeline.live", *extra])
        done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True,
                              env=dict(os.environ, NS_PYTHON=str(python if python.is_file() else sys.executable), NS_ARGS=args, NS_REPO=str(REPO)))
        return Path(done.stdout.strip())
    import shlex
    command = shlex.join([sys.executable, "-m", "pipeline.live", *extra])
    desktop.mkdir(exist_ok=True)
    if sys.platform == "darwin":
        file = desktop / "Namma Space.command"
        file.write_text(f"#!/bin/sh\ncd {shlex.quote(str(REPO))} && exec {command}\n", encoding="utf-8")
    else:
        file = desktop / "namma-space.desktop"
        file.write_text(f"[Desktop Entry]\nType=Application\nName=Namma Space\nTerminal=false\nPath={REPO}\n"
                        "Exec=" + " ".join(f'"{v}"' for v in [sys.executable, "-m", "pipeline.live", *extra]) + "\n", encoding="utf-8")
    file.chmod(0o755)
    return file


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", type=Path, default=REPO.parent / "namma-space")
    ap.add_argument("--data", type=Path)
    ap.add_argument("--no-icon", action="store_true")
    a = ap.parse_args(argv)
    plain_output()
    if sys.version_info < (3, 10):
        print("Python 3.10 or newer is needed")
        return 1
    gone = missing()
    if gone:
        print("These packages are missing. Install them with:\n  python -m pip install " + " ".join(gone))
        return 1
    print("Getting ready. The first time this takes some minutes.")
    print(f"Test room built after {warm_up():.0f} s")
    if not (a.site / "round2" / "index.html").is_file():
        print(f"The viewer was not found in {a.site}. Clone the namma-space site next to this folder, or give its place with --site.")
        return 1
    if not a.no_icon:
        try:
            print(f"Icon: {icon(a.site, a.data)}")
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"No icon could be made ({e}). Start the program with: python -m pipeline.live --site \"{a.site}\"")
    print("Ready. When Windows asks about the firewall, allow private networks: the phone needs it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
