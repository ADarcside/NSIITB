"""
Namma Space: the best picture, on a computer with an NVIDIA card and Nerfstudio 1.1.5 (the lab PC).

A recording already knows the camera positions, the lens, the size of the room and its surfaces. So no COLMAP is needed, and
Splatfacto starts from the finished first version instead of from nothing: minutes, not hours. Only the picture of the room is
replaced. Its floor map, its names and the NOT SEEN signs stay.

    python -m pipeline.live.gpu <capture folder> --site ../namma-space [--steps 15000]
    python -m pipeline.live.gpu <capture folder> --site ../namma-space --pack      writes the training data only

This step is written for the settings of pipeline/trainers/splatfacto.py, but we have not run it on a card yet.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import cv2
import numpy as np

from pipeline import scan as sc
from pipeline.live import details, paint, scene
from pipeline.live.session import CaptureError, Session

Log = Callable[[str], None]


def worth_it(state: Dict[str, Any], many: int = 7, least: float = 0.04) -> List[int]:
    """Splatfacto cannot undo the smear of a moving hand, it would learn it. So only photos that are among the best many for some part
    of the room. A place that only smeared photos show keeps them."""
    views, real = state["views"], scene.Shape(*(v[~state["plain"]] for v in state["whole"]))
    photos = details.Photos([np.zeros((int(k[5]), int(k[4]), 3), np.uint8) for k in views.k], state["gain"], views, real, state["front"], state["shrink"])
    photos.exposure = paint.EXPOSURE
    photos.choose(many)
    return [i for i, good in enumerate(photos.good[1.0]) if good.mean() >= least]


def write_data(folder: Path, state: Dict[str, Any]) -> Path:
    """Photos, their places in the room and the surface as coloured points, in the layout of Nerfstudio (transforms.json)."""
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "images").mkdir(parents=True)
    views, frames = state["views"], []
    for i in worth_it(state):
        img = state["frames"][i].read_image()                          # already straight: the bend of the lens is taken out
        name = f"images/{i + 1:06d}.jpg"
        cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 97])[1].tofile(str(folder / name))
        m = np.eye(4)
        m[:3] = views.w2c[i]
        m = np.linalg.inv(m)
        m[:3, 1:3] *= -1                                               # Nerfstudio: y up, the camera looks along -z
        k = [float(v) for v in views.k[i]]
        frames.append(dict(file_path=name, fl_x=k[0], fl_y=k[1], cx=k[2], cy=k[3], w=int(k[4]), h=int(k[5]), transform_matrix=m.tolist()))
    real = ~state["plain"]
    xyz, rgb = state["whole"].xyz[real], state["colour"][real].mean((1, 2))
    table = np.empty(len(xyz), [("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("red", "u1"), ("green", "u1"), ("blue", "u1")])
    for k_, name in enumerate("xyz"):
        table[name] = xyz[:, k_]
    for k_, name in enumerate(("red", "green", "blue")):
        table[name] = np.clip(rgb[:, k_], 0, 255)
    head = f"ply\nformat binary_little_endian 1.0\nelement vertex {len(xyz)}\n" + "".join(f"property float {a}\n" for a in "xyz") + \
        "".join(f"property uchar {a}\n" for a in ("red", "green", "blue")) + "end_header\n"
    (folder / "points.ply").write_bytes(head.encode() + table.tobytes())
    (folder / "transforms.json").write_text(json.dumps(dict(camera_model="OPENCV", k1=0.0, k2=0.0, p1=0.0, p2=0.0, ply_file_path="points.ply",
                                                            frames=frames), indent=1), encoding="utf-8")
    return folder


def commands(data: Path, out: Path, steps: int) -> List[List[str]]:
    """Training, then export. The place and the scale of the room must not change, so everything Nerfstudio would move is off."""
    config = out / "room" / "splatfacto" / "run" / "config.yml"
    return [["ns-train", "splatfacto", "--output-dir", str(out), "--experiment-name", "room", "--timestamp", "run", "--max-num-iterations", str(steps),
             "--vis", "tensorboard", "--viewer.quit-on-train-completion", "True",
             "--pipeline.model.sh-degree", "1", "--pipeline.model.use-scale-regularization", "True", "--pipeline.model.use-bilateral-grid", "True",
             "--pipeline.datamanager.cache-images-type", "uint8", "--pipeline.model.num-downscales", "1",
             "--pipeline.model.resolution-schedule", str(steps // 10), "--pipeline.model.stop-split-at", str(steps // 2),
             "nerfstudio-data", "--data", str(data), "--downscale-factor", "1", "--orientation-method", "none", "--center-method", "none",
             "--auto-scale-poses", "False", "--load-3D-points", "True", "--eval-mode", "all"],
            ["ns-export", "gaussian-splat", "--load-config", str(config), "--output-dir", str(out / "export")]]


def run(command: Sequence[str], log: Path) -> None:
    # ns-export breaks when this points at a CUDA environment (see pipeline/stages/s05_export.py)
    env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH" or command[0] != "ns-export"}
    with open(log, "w", encoding="utf-8") as f:
        code = subprocess.run(list(command), stdout=f, stderr=subprocess.STDOUT, env=env, check=False).returncode
    if code:
        raise CaptureError(f"{command[0]} stopped with an error, see {log}. The room keeps its picture from before.")


def bring_back(ply: Path, state: Dict[str, Any], stretch: np.ndarray) -> sc.Splats:
    """The trained splats, without what lies outside the room or in front of a NOT SEEN sign, and the signs."""
    from scipy.spatial import cKDTree
    s, room = sc.read_ply(ply), state["room"]
    p = s["xyz"]
    keep = (np.abs(p[:, 0]) < room[0] / 2 + 0.5) & (np.abs(p[:, 2]) < room[1] / 2 + 0.5) & (p[:, 1] > -0.3) & (p[:, 1] < room[2] + 0.3)
    keep &= (s["alpha"] > 0.03) & (s["size"].max(1) < 0.8)
    blank = scene.Shape(*(v[state["plain"]] for v in state["whole"]))
    signs = scene.to_splats(blank, state["colour"][state["plain"]], 20.0)
    if len(blank.xyz):
        keep &= cKDTree(blank.xyz).query(p, distance_upper_bound=0.08, workers=-1)[0] > 0.08
    if keep.sum() < 10000:
        raise CaptureError("The training gave almost nothing. The room keeps its picture from before.")
    s = {k: v[keep] for k, v in s.items() if k != "map_size"}
    if "sh" in s:
        signs["sh"] = np.zeros((len(signs["xyz"]), *s["sh"].shape[1:]))
    return scene.splats_in_room({k: np.concatenate([s[k], signs[k]]) for k in s}, stretch)


def finish(session: Session, site: Path, work: Path, steps: int = 15000, pack: bool = False, log: Log = print, **more: Any) -> Path:
    state: Dict[str, Any] = {}
    out = scene.build(session, site, polish=0, keep_state=state, log=log, **more)
    data = write_data(work / "data", state)
    todo = commands(data, work / "runs", steps)
    if pack:
        log(f"Training data: {data}\n" + "\n".join(" ".join(c) for c in todo))
        return out
    log(f"training on {len(list((data / 'images').iterdir()))} photos, {steps} steps")
    for c in todo:
        run(c, work / f"{c[0]}.log")
    ply = next(iter(sorted((work / "runs" / "export").glob("*.ply"))), None)
    if ply is None:
        raise CaptureError(f"ns-export wrote no file, see {work}")
    made = json.loads((out / "build.json").read_text(encoding="utf-8"))
    stretch = np.array(made["size_m"])[[0, 2, 1]] / np.array(state["room"])[[0, 2, 1]]
    best = bring_back(ply, state, stretch)
    sc.replace_splats(out, best)
    made["trained_steps"] = steps
    (out / "build.json").write_text(json.dumps(made, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"picture finished, {len(best['xyz']):,} splats ({out.name})")
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture", type=Path)
    ap.add_argument("--site", required=True, type=Path)
    ap.add_argument("--name")
    ap.add_argument("--steps", type=int, default=15000)
    ap.add_argument("--work", type=Path, help="folder for the training (default: training/ inside the recording)")
    ap.add_argument("--pack", action="store_true", help="only write the training data and print the commands")
    a = ap.parse_args(argv)
    sc.plain_output()
    if not a.pack and not (shutil.which("ns-train") and shutil.which("ns-export")):
        print("Nerfstudio (ns-train, ns-export) was not found here. Activate its environment first, or use --pack.", file=sys.stderr)
        return 1
    try:
        finish(Session(a.capture), a.site, a.work or a.capture / "training", a.steps, a.pack, name=a.name)
    except (CaptureError, sc.ScanError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
