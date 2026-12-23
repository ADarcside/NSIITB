"""
Namma Space: bring any 3D scan of a room into the viewer, without the filming guide, COLMAP or training.

    python -m pipeline.tools.import_scan scan.ply --size 6.21 3.93 2.82 --name "K-720" --site ../namma-space

The scan can come from a phone app, a drone or an old build: a Gaussian splat (.spz version 2 or 3, .ply) or a plain
point cloud (.ply). The floor and walls are found, the room is stood upright and scaled, and the floor map and height
layers are made with the project's own code.

--size  length, width, height in metres, from a tape or a floor plan. Leave it out only if the scan is already in
        metres, as most phone apps and depth sensors save it. Then check the printed size.
--up    y or z, if the scan file already knows which way is up. Without it the program works it out.
--flip  add this if the room comes out upside down.

It never refuses a scan because the sizes disagree. In a room it can usually tell when one tape reading is wrong,
leaves that one out and says so.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np

from pipeline import scan as sc


def import_scan(path: Path, site: Path, name: str, kind: str = "Room", size: Optional[Sequence[float]] = None,
                up: str = "auto", flip: bool = False) -> Path:
    t0 = time.time()
    scan = sc.read_scan(path)
    axis = None if up == "auto" else np.eye(3)["xyz".index(up[-1])] * (-1.0 if up[0] == "-" else 1.0)
    fit = sc.solve(scan, size, flip, axis)
    room = list(size) if size else [round(float(v), 2) for v in fit.found]
    off = [round(100 * (f / r - 1), 1) for f, r in zip(fit.found, room)]
    world, alpha = sc.fill_in(scan, fit.matrix, fit.scale, fit.found)
    tall = fit.found[2] if fit.wrong == 2 else room[2]
    fmap = sc.floor_map(world, alpha, [fit.found[0], fit.found[1], tall])
    out = sc.write_scene(site, sc.make_id(name, path.name), name, kind, path if path.suffix.lower() == ".spz" else scan,
                         fit, fmap, size_error_pct=max(map(abs, off)))

    print(f"{name}: {len(scan['xyz']):,} splats, ready in {time.time() - t0:.0f} s")
    if size:
        print("  size given   {:.2f} x {:.2f} x {:.2f} m".format(*room))
        print("  size in scan {:.2f} x {:.2f} x {:.2f} m".format(*fit.found),
              "(off by {:+} / {:+} / {:+} percent)".format(*off))
        if fit.note:
            print("  " + fit.note)
        elif max(map(abs, off)) > 5:
            print("  Note: more than 5 percent off on one side. Usable, but treat distances along it as rough.")
    else:
        print("  size in scan {:.2f} x {:.2f} x {:.2f} m, taken as metres. Check it.".format(*fit.found))
    print(f"  walkable {fmap.meta['grid_free_m2']} m2\n  open: http://localhost:8000/round2/?scene={out.name}")
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scan", type=Path)
    ap.add_argument("--size", type=float, nargs=3, metavar=("L", "W", "H"))
    ap.add_argument("--name", default="Imported room")
    ap.add_argument("--kind", default="Room")
    ap.add_argument("--site", required=True, type=Path, help="folder of the namma-space site")
    ap.add_argument("--up", default="auto", choices=["auto", "x", "y", "z", "-x", "-y", "-z"])
    ap.add_argument("--flip", action="store_true")
    a = ap.parse_args(argv)
    sc.plain_output()
    try:
        import_scan(a.scan, a.site, a.name, a.kind, a.size, a.up, a.flip)
    except sc.ScanError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
