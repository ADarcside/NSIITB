"""
Namma Space: starts the program on the laptop and opens its page.

    python -m pipeline.live [--site ../namma-space] [--data ~/NammaSpace]

--site  folder of the namma-space site (it holds the compiled viewer and the rooms)
--data  where recordings and jobs are kept
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
import webbrowser
from pathlib import Path
from typing import List, Optional

from pipeline.scan import plain_output


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", type=Path, default=Path(__file__).resolve().parents[3] / "namma-space")
    ap.add_argument("--data", type=Path, default=Path.home() / "NammaSpace")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    plain_output()
    a.data.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:                       # started by the desktop icon, without a console
        sys.stdout = sys.stderr = open(a.data / "program.log", "a", encoding="utf-8", buffering=1)
    address = f"http://localhost:{a.port}/"
    show = (lambda: None) if a.no_browser else (lambda: webbrowser.open(address))
    try:                                                               # a second click on the icon: show the running one
        with urllib.request.urlopen(address + "api/hello", timeout=1.5) as r:
            if json.loads(r.read()).get("namma"):
                show()
                return 0
    except (OSError, ValueError):
        pass
    if not (a.site / "round2" / "index.html").is_file():
        print(f"The viewer was not found in {a.site}. Give the folder of the namma-space site with --site.")
        return 1

    from pipeline.live.server import LaptopSide, Program, serve
    program = Program(a.data, a.site)
    server = serve(LaptopSide, program, "127.0.0.1", a.port)
    print(f"Namma Space is running: {address}  (Ctrl+C to stop)")
    show()
    try:
        while not program.stop.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
