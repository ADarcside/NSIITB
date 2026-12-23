<p align="center">
  <img src="docs/assets/banner.svg" alt="Namma Space: film a room with your phone, walk it in your browser" width="100%">
</p>

<p align="center">
  <a href="https://adarcside.github.io/namma-space/round2/"><img alt="Live Round 2 demo" src="https://img.shields.io/badge/Round_2-live_demo-fbbf24?style=flat-square"></a>
  <img alt="Techfest IIT Bombay" src="https://img.shields.io/badge/Techfest_IIT_Bombay-Namma_Space_challenge-a78bfa?style=flat-square">
  <img alt="Gaussian splatting" src="https://img.shields.io/badge/3D-Gaussian_splatting-fb7185?style=flat-square">
  <a href="https://github.com/ADarcside/NSIITB/actions/workflows/ci.yml?query=branch%3Around-2"><img alt="CI" src="https://github.com/ADarcside/NSIITB/actions/workflows/ci.yml/badge.svg?branch=round-2"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-38bdf8?style=flat-square"></a>
</p>

<p align="center">
  <b><a href="https://adarcside.github.io/namma-space/round2/">Walk the room (Round 2)</a></b> ·
  <a href="#for-judges-round-2-criteria">For judges</a> ·
  <a href="docs/round2.md">How search and paths work</a> ·
  <a href="docs/sop.md">Capture SOP</a> ·
  <a href="docs/field-checklist.md">Field checklist</a> ·
  <a href="#1-try-the-viewer-no-gpu">Run it yourself</a>
</p>

---

*Namma* means "our" in Kannada and Tamil. The idea is simple: any space that's yours, a hostel room, a lab, a hall, should be something you can hand to anyone as a link and let them walk around in.

**Namma Space** turns a phone video of a real indoor room into a photorealistic 3D scene (a Gaussian splat) that you can walk through in a web browser, with nothing to install. One person films the room by following a short [capture SOP](docs/sop.md). A GPU machine runs [`pipeline/run_pipeline.py`](pipeline/run_pipeline.py), which checks the video, picks sharp frames, recovers camera poses with COLMAP, trains a splat with Nerfstudio Splatfacto, levels and scales it to real metres, compresses it and writes a `manifest.json`. The browser viewer reads only that manifest and lets you walk the room with WASD and the mouse.

## The first room: K-720

Our first real space is one of our own hostel rooms, K-720, bunks and all, filmed on an iPhone. You can walk it right now:

### → [adarcside.github.io/namma-space](https://adarcside.github.io/namma-space/)

Laptops load the full scene straight away; phones start with a lighter version so the first view arrives fast on mobile data. Walls, beds and bunk posts are solid, and you can fly up with **E** to look over the top bunk.

**Two rooms.** The Round 2 site shows two real rooms, K-720 and Room 3, each with all four walls, floor, ceiling and furniture. Room 3 (6.05 × 3.40 × 2.61 m) went through the same pipeline code with its own config ([`pipeline/config/room3/lab_dense_antifog.yaml`](pipeline/config/room3/lab_dense_antifog.yaml): more frames, an anti-fog training setting and two skipped clips where a foot and a thumb were in shot), then the photo-checked fixer ([`pipeline/autofix.py`](pipeline/autofix.py)). A **Room** menu under the search box switches between them. For a space with several rooms on one floor, the plan is one continuous walk through the doorways, run through the same pipeline as a single scene; we have not tested that on a real multi-room space yet. Separate floors are not joined: today each floor would be its own scene with its own link.

## Live capture (this branch)

The branch `live-capture` adds a program for the laptop that makes a walkable room within minutes, on a normal laptop without a GPU. A phone shows a live 3D map while filming and marks what is still missing. An old video first becomes a sketch and then a measured room. A drone captures a room in simulation. Pieces can be moved, removed and added afterwards. How to start it and what has been tested: [docs/live-capture.md](docs/live-capture.md).

## Round 2: find a place, follow the path

Round 2 adds **POI labels, search and walkable-path navigation** to the same viewer. All of it lives on this branch, [`round-2`](https://github.com/ADarcside/NSIITB/tree/round-2). The [`main`](https://github.com/ADarcside/NSIITB/tree/main) branch stays exactly as we submitted it for Round 1.

### → [adarcside.github.io/namma-space/round2](https://adarcside.github.io/namma-space/round2/)

<p align="center">
  <a href="https://adarcside.github.io/namma-space/round2/"><img src="docs/assets/round2-route.jpg" alt="The live Round 2 viewer in room K-720: place labels over the room, a gold path on the floor to the Front door, the place card, the route card and the minimap" width="100%"></a>
</p>
<p align="center"><sub>The live viewer: search "Front door", and a walkable path, the place card, the route card and the minimap show up.</sub></p>

The Round 1 link above stays as it was submitted.

### For judges: Round 2 criteria

| Criterion | Where to see it live | Where it is in the code |
|---|---|---|
| **Spatial indexing & POI tagging** | 14 places in 6 categories float over the room; the minimap (`N`) shows them on the floor plan. Open the site with `?tag=1` and press `P` to tag a place. | Walkable floor grid, connected areas and clearance in [`astar.ts`](viewer/src/nav/astar.ts); places in [`pois.ts`](viewer/src/nav/pois.ts) and [`pois.schema.json`](pipeline/schemas/pois.schema.json); attach with [`pipeline/pois.py`](pipeline/pois.py). Explained in [docs/round2.md](docs/round2.md#the-spatial-index). |
| **Pathfinding accuracy** | Search a place and pick it: the gold path bends around the bunks and keeps clear of furniture. **Take me there** walks it. The voice guide calls out each turn and the arrival. Routes to all 14 places and all 182 place-to-place pairs are found. | A* with a clearance cost and string pulling in [`astar.ts`](viewer/src/nav/astar.ts); tests in [`nav.test.ts`](tests/viewer/nav.test.ts), [`k720_tags.test.ts`](tests/viewer/k720_tags.test.ts) and [`room3_tags.test.ts`](tests/viewer/room3_tags.test.ts) (all 72 Room 3 place-to-place routes). |
| **Search UI & transition** | Press `/`. Each result shows its walking distance from you; try "dor" (typo), "almirah" (alias) or "sleep" (nearest bunk first). Picking a result turns the camera smoothly to the place and draws the route. | [`search.ts`](viewer/src/nav/search.ts), [`nav_ui.ts`](viewer/src/ui/nav_ui.ts), labels in [`route_view.ts`](viewer/src/nav/route_view.ts). |
| **Code cleanliness & repo setup** | CI badge above: typecheck, viewer tests, build and pipeline tests on every push. | [Run it yourself](#1-try-the-viewer-no-gpu) needs no GPU; [repository layout](#6-repository-layout). |

- **Labels:** tagged places float over the room. Click one to see its card, with the walking distance and **Navigate** / **Look**.
- **Spatial search** (`/`): every result shows how far it is to walk from where you stand, measured along the floor, and when two places match equally the nearer one comes first. It handles typos ("dor"), word order, aliases ("almirah" finds the cupboards) and number words, and "Room 4" never matches "Room 14".
- **Paths that avoid furniture:** A* on the scene's walkable floor grid, kept clear of walls and bunks, drawn as a glowing line on the floor that updates as you walk. **Take me there** walks you along it.
- **Voice guide:** when a route starts, a voice says where you are going, how far it is, each turn before you reach it ("In 4 metres, turn left."), the distance left and when you arrive. The same words show as a line under the route card, so it works on mute too. The speaker button on the route card turns the voice off and on. It uses the browser's built-in speech, so nothing extra loads from a server. Code: [`tour_guide.ts`](viewer/src/nav/tour_guide.ts), [`voice_guide.ts`](viewer/src/nav/voice_guide.ts), [`speaker.ts`](viewer/src/nav/speaker.ts).
- **Floor-plan minimap** (`N`): the room footprint, every POI, you, and your route.
- **Stray splats trimmed automatically:** a filter in S06 removes floaters but keeps every splat the room needs to stay solid, checked from every walkable spot ([pipeline/floaters.py](pipeline/floaters.py)).
- **Automatic clean-up only:** nothing in a scene is painted, added or moved by hand. Besides the floater filter, a photo-checked fixer removes only splats that held-out photos show are not there (code: [`pipeline/autofix.py`](pipeline/autofix.py), run as its own command after S06; it is not part of the default S01–S08 run). Room 3 was also trained with an anti-fog setting so that haze becomes real surfaces.
- **Tagging in minutes:** open the viewer with `?tag=1`, walk to a spot, press `P`, type a name. Export `pois.json` and attach it to the scene with `python -m pipeline.pois attach <scene_dir> pois.json`. To move a tag, press `T` (Adjust mode) and drag its label or its minimap dot. A tag can sit anywhere, even on a bunk, and its route ends at the closest floor spot. Fourteen places took us a few minutes.
- **Rearrange furniture** (in the **…** menu): slide and rotate furniture in your own browser, and the floor grid, paths and distances follow the new layout. This is a visitor feature in the browser: it never changes the published scene files. The owner can save a layout for everyone from tag mode (a separate `layout.json`); none is saved on the live site.

The local steps in [Try the viewer](#1-try-the-viewer-no-gpu) attach the tags to the sample room, so they show without extra URL options.

**Save to live (owner only).** On the live `/round2/` site, tag mode has a **Save to live** button. It commits the places straight to the site repository (`pois.json` plus the manifest's checksum for it) and to `sample/test-capture/pois.json` on this branch, and GitHub Pages shows them about a minute later. It asks once per browser for a fine-grained GitHub token with *Contents: read and write* on those two repositories; the token stays in that browser's local storage and never ships with the site. A build gets the button only when the targets are set:

```bash
VITE_SAVE_LIVE='ADarcside/namma-space@main:round2/scn_hostelroomac' \
VITE_SAVE_SOURCE='ADarcside/NSIITB@round-2:sample/test-capture/pois.json' \
scripts/build_site.sh <scene_dir> site
```

### Extras: Walk mode game feel and Play with friends

- **Walk mode feel** (`F` switches to Walk): sprint (Shift, double-tap for a short burst), slide (C while sprinting), crouch (C or Ctrl), climb onto low furniture (Space facing it), zoom (right mouse), plus an arrival ring when **Take me there** finishes. Head bob, tilt, mouse sensitivity and field of view are in Help. Free roam stays the default and is unchanged.
- **Play with friends**: the gold button in the top bar opens multiplayer after a short warning (your mic turns on in a room, and anyone with the invite link can join). Pick a cartoon character, create a room, and send the invite link. Up to 2 to 6 people (it depends on the room's walkable floor area) walk the same scene, see each other move, and talk by voice. **Go** next to a friend's name draws the Round 2 path to them, and **G** points at a spot for everyone. **Leave** goes back to exploring alone. Reset and the collision mode sit in the **…** menu.
- The relay is a small Cloudflare Worker that passes messages between the people in a room and stores nothing. Voice goes browser to browser. The multiplayer code only downloads after you press Continue. Setup, local testing and the build switches (`VITE_MP_URL`, and `VITE_MP_BUTTON=0` to hide the button) are in [multiplayer/README.md](multiplayer/README.md).

### Extra: AR guide on the phone (Round 3 bonus)

An Android phone with Chrome and ARCore can follow a route through its camera: gold arrows on the floor, a floating pin over the place, an arrow at the screen edge when the target is out of view, a buzz and a spoken line on arrival, and English or Hindi hints. On the live site, open a place, tap **Navigate**, close the place card and tap **AR** on the route card. The button shows only on phones that support WebXR AR. **Not yet tested on an ARCore phone:** we have no ARCore device, so the AR page is checked with tests and desktop emulation only.

- **Alignment:** two tape crosses on the floor about 2 m apart, tagged in tag mode as `Mark 1A` and `Mark 1B`. In AR you tap the two crosses. Marks never show to visitors.
- **Ways in:** the **AR** button, a direct link `ar.html?to=<place id>`, or the printable QR sheet at [`ar.html?qr=1`](https://adarcside.github.io/namma-space/round2/ar.html?qr=1).
- **Offline:** after one visit online, the AR page and the room's small files are kept on the phone, so a route still works in flight mode. The offline copy covers only `ar.html`, never the 3D viewer.
- **Build:** `VITE_AR=1 scripts/build_site.sh <scene_dir> site`. Without `VITE_AR=1` there is no AR button and no AR code. Setting it up at a venue is in [docs/sop.md](docs/sop.md#10-ar-guide-at-a-venue), and the code is in [viewer/src/ar/](viewer/src/ar/).

How the spatial index, search and pathfinding work is in [docs/round2.md](docs/round2.md). The data format is in [pipeline/schemas/pois.schema.json](pipeline/schemas/pois.schema.json), the pathfinder in [viewer/src/nav/astar.ts](viewer/src/nav/astar.ts), and search in [viewer/src/nav/search.ts](viewer/src/nav/search.ts).

## How a room becomes a link

```mermaid
flowchart LR
    A["📱 phone video<br/>+ capture.json"] --> B[S01 validate]
    B --> C[S02 sharp frames]
    C --> D[S03 camera poses<br/>COLMAP]
    D --> E[S04 train splat<br/>Splatfacto]
    E --> F[S05 export PLY]
    F --> G[S06 level, scale to metres,<br/>walkable grid]
    G --> H[S07 compress<br/>SPZ]
    H --> I[S08 manifest]
    I --> J["🌐 browser viewer"]
```

A person does the parts that need a person: getting consent, filming, measuring the room with a tape, and three quick visual checks (sparse cloud, training renders, normalised views). The pipeline does everything else. Every stage has a pass/fail gate and writes what it measured to `runs/<run>/run_report.json`, so when something goes wrong you know which stage and why. The gates are listed in [docs/sop.md §7](docs/sop.md#7-what-the-pipeline-checks-and-what-to-do-when-a-gate-fails).

## Things we learned the hard way

- **Your feet are in the shot.** Our first floor passes pointed straight down and the room grew blurry blobs wherever we stood. The SOP now aims the floor passes about a metre ahead.
- **Scale from the video alone drifts.** Three tape-measured room dimensions fix the size of the whole scene to real metres, so we made them required.
- **Bunks need layers, not a floor plan.** A flat collision map can't tell "under the top bunk" from "inside it", so the walkable grid is stored in height slices and collision follows your eye height.
- **Ceilings get forgotten.** A dedicated straight-up pass is now part of every capture.

All of this went back into the [SOP](docs/sop.md), which is written to be repeated on a room we've never seen, under a clock.

---

## Run it yourself

1. [Try the viewer (no GPU)](#1-try-the-viewer-no-gpu)
2. [Set up a GPU machine for reconstruction](#2-set-up-a-gpu-machine-for-reconstruction)
3. [Reconstruct a room](#3-reconstruct-a-room)
4. [View and publish the result](#4-view-and-publish-the-result)
5. [Run the tests](#5-run-the-tests)
6. [Repository layout](#6-repository-layout)
7. [Who made this](#7-who-made-this)

---

## 1. Try the viewer (no GPU)

Needs **Node 22.12 or newer** and **Python 3.10+** with NumPy and jsonschema (`pip install numpy jsonschema`; the full pipeline and tool versions are pinned in [`requirements-tools.txt`](requirements-tools.txt)), to build a small synthetic test room and attach the tags.

```bash
git clone -b round-2 https://github.com/ADarcside/NSIITB.git aR
cd aR/viewer
npm ci
npm run make:dev-scene      # writes a synthetic room to viewer/public/dev/ (not committed)
npm run dev
```

Open http://localhost:5173/ . With no `?scene=` the viewer loads the synthetic dev scene.

To open our real reconstructed room with its 14 tagged places, copy the sample scene in, attach the tags and add `?scene=`:
```bash
mkdir -p public && cp -r ../sample/test-capture/scn_hostelroomac public/
(cd .. && python -m pipeline.pois attach viewer/public/scn_hostelroomac sample/test-capture/pois.json)
# open http://localhost:5173/?scene=scn_hostelroomac
```
Then press `/` to search, click a label, or pick **Navigate** to see a path.

Controls: click the canvas to capture the mouse, **WASD** to walk, mouse to look, **Q / E** to fly down and up (eye height 0.7 to 2.7 m), the Reset button to return to the start position. Esc releases the mouse.

When a scene ships a walkable grid (`grid.json`), the viewer starts in **Grid** mode, where walls and furniture are solid. Once you fly with Q / E, collision switches to the height layer you are at, so you can rise over a bunk or crouch through the gap between bunks without passing through them. The Mode button switches to **Ghost** mode, which walks through everything but stays inside the room bounds.

---

## 2. Set up a GPU machine for reconstruction

Tested on Ubuntu 22.04 with an NVIDIA RTX A4000 (16 GB), driver 580, **without root**. Everything installs into your home folder with micromamba. You need about 25 GB free for the tools plus about 25 GB per room run. One-time setup takes 30 to 45 min, mostly downloads.

The steps below build three environments:

| Environment | Holds | Used for |
|---|---|---|
| `tools` (micromamba) | Python 3.10, COLMAP 4 with CUDA, ffmpeg, OpenCV, NumPy, jsonschema, PyYAML, Node | the pipeline itself, S01–S03, S05–S08 |
| `cu118` (micromamba) | CUDA 11.8 compiler, gcc 11 | compiling gsplat the first time Splatfacto runs |
| `notebooks/ns-env` (uv venv) | PyTorch 2.1.2 cu118, Nerfstudio 1.1.5 | `ns-train`, `ns-eval`, `ns-export` in S04–S05 |

### 2.1 micromamba
```bash
mkdir -p ~/bin
curl -sSL -o ~/bin/micromamba https://github.com/mamba-org/micromamba-releases/releases/latest/download/micromamba-linux-64
chmod +x ~/bin/micromamba
export MAMBA_ROOT_PREFIX=~/mamba
```

### 2.2 Tools environment
```bash
~/bin/micromamba create -y -n tools -c conda-forge \
  python=3.10 colmap "libopenimageio=3.1" ffmpeg ninja opencv numpy \
  jsonschema=4.23.0 pyyaml pytest "nodejs>=22.12" uv
```
`libopenimageio=3.1` is listed because the conda-forge COLMAP 4.1 package does not pull it in by itself (symptom: `libOpenImageIO.so.3.1: cannot open shared object file`).

### 2.3 CUDA 11.8 compiler
PyTorch 2.1.2 is built for CUDA 11.8, and Splatfacto compiles gsplat on first use, so it needs nvcc 11.8 whatever the system CUDA is.
```bash
~/bin/micromamba create -y -n cu118 -c "nvidia/label/cuda-11.8.0" cuda-toolkit
~/bin/micromamba install -y -n cu118 -c conda-forge gcc=11 gxx=11
ln -sfn lib ~/mamba/envs/cu118/lib64
```

### 2.4 One script to switch everything on
```bash
cat > ~/ns_env.sh <<'SH'
export MAMBA_ROOT_PREFIX=~/mamba
export CUDA_HOME=~/mamba/envs/cu118
export PATH=$CUDA_HOME/bin:~/mamba/envs/tools/bin:~/bin:$PATH
export LD_LIBRARY_PATH=$CUDA_HOME/lib:$LD_LIBRARY_PATH
export CC=$CUDA_HOME/bin/x86_64-conda-linux-gnu-gcc
export CXX=$CUDA_HOME/bin/x86_64-conda-linux-gnu-g++
export NVCC_PREPEND_FLAGS="-ccbin $CXX"
export TORCH_CUDA_ARCH_LIST="8.6"     # 8.6 = RTX A4000 / RTX 30xx. Use 8.9 for RTX 40xx.
SH
```
Run these two lines in **every new terminal**:
```bash
source ~/ns_env.sh
export PATH="$PATH:$HOME/aR/notebooks/ns-env/bin"   # ns-train etc.; tools python stays first
```
Check:
```bash
nvcc --version | tail -1     # release 11.8
colmap -h | head -1          # "... with CUDA"
which python ffmpeg node     # all inside ~/mamba/envs/tools
```

### 2.5 Clone and create the Nerfstudio environment
```bash
cd ~ && git clone -b round-2 https://github.com/ADarcside/NSIITB.git aR && cd aR
uv venv notebooks/ns-env --python 3.10
uv pip install --python notebooks/ns-env/bin/python \
  torch==2.1.2+cu118 torchvision==0.16.2+cu118 --extra-index-url https://download.pytorch.org/whl/cu118
uv pip install --python notebooks/ns-env/bin/python nerfstudio==1.1.5 "numpy<2" "setuptools<70"
notebooks/ns-env/bin/python -c "import torch;print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```
`numpy<2` is needed because PyTorch 2.1.2 cannot load NumPy 2. `setuptools<70` keeps `pkg_resources`, which PyTorch 2.1 needs to compile gsplat.

### 2.6 Viewer dependencies
```bash
cd ~/aR/viewer && npm ci
```

---

## 3. Reconstruct a room

### 3.1 Capture
Follow [docs/sop.md](docs/sop.md) on site (print [docs/field-checklist.md](docs/field-checklist.md)). You come back with one video and the three room measurements.

### 3.2 Put the inputs in place
```bash
cp ~/Downloads/IMG_XXXX.MOV ~/aR/sample/room.mov     # original file, not converted; never committed
cp tests/fixtures/capture_valid.json sample/room_capture.json
# edit sample/room_capture.json as described in docs/sop.md §6, then:
python -c "import json,jsonschema;jsonschema.validate(json.load(open('sample/room_capture.json')),json.load(open('pipeline/schemas/capture.schema.json')));print('capture OK')"
```

### 3.3 Run S01 → S08
Use `pipeline/config/room.yaml` for a full room or a long walkthrough (2 candidate frames per second, keeps the sharpest 1,200–1,400, 30,000 training steps). `pipeline/config/default.yaml` is a lighter profile (200–400 frames).

```bash
source ~/ns_env.sh && export PATH="$PATH:$HOME/aR/notebooks/ns-env/bin"
cd ~/aR && mkdir -p runs/room_v1
nohup setsid python -u -m pipeline.run_pipeline \
  --video sample/room.mov --capture sample/room_capture.json \
  --run-dir runs/room_v1 --config pipeline/config/room.yaml \
  --max-width 1920 > runs/room_v1/run.log 2>&1 &
```
`nohup setsid` keeps the run alive if the terminal closes. Measured on an RTX A4000 with exhaustive matching: K-720 took 7.4 h end to end (COLMAP 4.2 h) and Room 3 12.5 h (COLMAP 4.7 h). A shorter finale video and sequential matching are faster, but we have not timed a full finale run yet. COLMAP and training can print nothing for long stretches, which is normal.

COLMAP runs SIFT on the CPU by default (`colmap: use_gpu: false`), because COLMAP's GPU SIFT (SiftGPU) has a non-commercial licence. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**Per-run settings.** A video with a few bad seconds (a foot or a thumb in shot) can drop them with `frames: skip_ranges: ["33:41-33:49"]` in a copy of the config. S06 stops the run when the three tape-based scale estimates disagree by more than 5 % (`room_dims_gate: fail`) or when the walked camera path does not fit inside the taped room (`path_gate: fail`).

**Optional photo-checked fixer (after S06).** It renders the model from the held-out photos and removes only clusters of splats that the photos show are not there:
```bash
python -m pipeline.autofix judge --ply runs/room_v1/clean.ply --transform runs/room_v1/transform.json \
  --colmap runs/room_v1/colmap/sparse/0 --frames runs/room_v1/frames --out runs/room_v1/autofix
```
It never adds anything; `python -m pipeline.autofix restore` puts removed clusters back. Both live rooms used it.

- Progress: `tail -5 runs/room_v1/run.log` and the newest file in `runs/room_v1/logs/`.
- Finished when `pgrep -f run_pipeline` prints nothing. The last lines of `run.log` are a table of every stage and gate.
- Useful flags: `--stop-after s02` (stop early), `--stages s06,s07,s08` (rerun only some stages; finished stages are skipped by input hash anyway), `--scale <m per unit>` (manual scale override for S06).

### 3.4 Visual checks (human)
| After | Look at | Good when |
|---|---|---|
| S03 | the sparse model in `runs/room_v1/colmap/sparse/`: run `colmap gui`, then File > Import model and pick the numbered model folder | the room's shape is recognisable, cameras follow the walk path |
| S04/S05 | `runs/room_v1/metrics.json` (PSNR), and the exported PLY dragged into https://superspl.at/editor | walls and furniture are sharp and in the right place |
| S06 | `python -m pipeline.debug_views --run-dir runs/room_v1`, then the PNGs in `runs/room_v1/debug_views/` | floor flat and level, walls straight, room size matches the tape |
| S06 grid | `runs/room_v1/navgrid.png` (grey = walkable, green = where the camera went) and `navgrid_layers.png` (solid cells per height slice) | grey covers the open floor, beds, walls and bunk posts are not grey, the green path sits inside grey |

### 3.5 Results
All measured numbers are in `runs/room_v1/run_report.json`. Quick summary:
```bash
python -c "import json;r=json.load(open('runs/room_v1/run_report.json'));[print(n,s.get('status'),s.get('gate')) for n,s in r.get('stages',{}).items()]"
```

---

## 4. View and publish the result

S08 writes a self-contained folder: `runs/room_v1/publish/<scene_id>/` with `manifest.json`, `full.spz`, `lite.spz` and `grid.json` (the walkable floor grid S06 builds; its settings are under `grid:` in the config).

**Locally:**
```bash
mkdir -p viewer/public && cp -r runs/room_v1/publish/<scene_id> viewer/public/
cd viewer && npm run dev
# open http://localhost:5173/?scene=<scene_id>
```

**Publicly:** build a static site that contains the viewer plus one scene, then put it on any static host.
```bash
scripts/build_site.sh runs/room_v1/publish/<scene_id> site
npx vite preview --outDir site      # optional local check of the built site
```
`site/` holds `index.html`, `assets/` and `<scene_id>/`. The scene opens by default (no `?scene=` needed), and all paths are relative, so the site works from a sub-path such as GitHub Pages. Local test scenes in `viewer/public/` are left out.

**Several rooms on one site.** The Room menu reads `rooms.json` next to the scene folders (see [`room_picker.ts`](viewer/src/ui/room_picker.ts)), for example `{"schema_version": 1, "rooms": [{"scene_id": "scn_hostelroomac", "name": "K-720"}, {"scene_id": "scn_hostelroom3f", "name": "Room 3"}]}`. Build the site with the first scene, copy each further `<scene_id>/` folder next to it, and add a row per room to `rooms.json`. With no `rooms.json` the menu is hidden.

We host it on GitHub Pages from a separate repository ([ADarcside/namma-space](https://github.com/ADarcside/namma-space)) that holds only the built site: push the contents of `site/` to the `main` branch root of that repository, with Pages set to serve from `main` / root.

**Public Round 2 viewer: https://adarcside.github.io/namma-space/round2/** (two hostel rooms, K-720 and Room 3, with places, search and paths; pick the room in the Room menu). The Round 1 viewer stays at https://adarcside.github.io/namma-space/ .

---

## 5. Run the tests

```bash
source ~/ns_env.sh && cd ~/aR
python -m pytest -q                         # pipeline contracts and stages (synthetic data, no GPU)
python -m pytest -q tests/pipeline/test_sample_scene.py   # sample K-720 scene matches its manifest

cd viewer
npm run make:dev-scene                      # needed once after a fresh clone, or 4 viewer tests fail
npm run typecheck && npm test
```
On Windows, run the Python parts inside WSL and open the repo from WSL in VS Code (`code .` from the WSL terminal).

---

## 6. Repository layout

| Path | What it is |
|---|---|
| `pipeline/run_pipeline.py` | the orchestrator, S01–S08 |
| `pipeline/stages/` | one file per stage |
| `pipeline/config/` | `default.yaml`, `room.yaml`, `room_sharp.yaml` (thresholds and stage settings; the hash is recorded in every report); `room3/` holds the configs that made Room 3 |
| `pipeline/floaters.py`, `pipeline/autofix.py`, `pipeline/colmap_prune.py` | automatic clean-up: the floater filter (S06), the photo-checked fixer (own command) and dropping wild COLMAP cameras (S03); all only remove |
| `pipeline/schemas/` | JSON schemas for `capture.json`, `manifest.json`, the navigation grid and `pois.json` |
| `pipeline/pois.py` | attach and check a scene's places (`pois.json`) |
| `viewer/` | the browser viewer (TypeScript, Three.js, Spark, Vite) |
| `viewer/src/nav/` | Round 2: places, search, pathfinding, route drawing, save to live |
| `viewer/src/layout/` | Rearrange: moving furniture and the shared layout |
| `multiplayer/` | the room relay (Cloudflare Worker) and the editable avatar `.blend` files; `tools/avatars/` builds the characters |
| `tests/` | pytest and Vitest suites; `tests/fixtures/` has template JSON files |
| `sample/test-capture/` | sample data: the published K-720 scene (manifest, full and lite SPZ, walkable grid), see its README |
| `sample/room3-capture/` | sample data: the published Room 3 scene, see its README |
| `docs/sop.md`, `docs/field-checklist.md` | how to capture |
| `docs/round2.md` | how the spatial index, search and pathfinding work |
| `docs/decisions/` | short records of tool and format decisions |
| `trash/` | old notes and duplicates kept for reference, not used by anything |

---

## 7. Who made this

We're **team NoGrass**: **Satvik Garg** and **Aditya Gupta**, two students at VIT Vellore, building this for the Namma Space challenge at Techfest, IIT Bombay. K-720 and Room 3 are our own hostel rooms (filmed with the occupants' consent), which made them the obvious first test subjects.

**Built with.** Namma Space stands on COLMAP, Nerfstudio and gsplat, PyTorch, Three.js, Spark, PlayCanvas splat-transform, OpenCV, NumPy and more. Every dependency and its licence is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). AI coding assistants helped us write and review code and docs. The filming, the measuring, and the calls on what to ship were ours.

**Services and cost.** Namma Space calls no paid API. Reconstruction runs on our own GPU, and everything a visitor touches is a static file or a free service:

| Job | What we use | Cost |
|---|---|---|
| Reconstruction (COLMAP, Splatfacto) | self-hosted: one lab PC with an NVIDIA RTX A4000 (16 GB), about 7.4 h for K-720 and 12.5 h for Room 3 | no API fee; about 1 to 2 kWh of electricity per room |
| Hosting the viewer and scene | GitHub Pages (static project hosting) | free |
| Multiplayer relay | Cloudflare Workers, free plan (about 100,000 requests a day; an hour with six people is roughly 15,000) | free |
| Voice chat connection | public STUN servers (Cloudflare, Google); voice goes browser to browser | free |
| Voice guide | the browser's built-in speech, no text-to-speech API | free |
| Search, paths, minimap, AR | run in the browser, no server | free |
| Save to live (owner only) | GitHub REST API with the owner's own token | free |

So the API bill is zero, and the comparison with self-hosted GPU infrastructure is simple: the only compute cost is the GPU machine we already had. A rented cloud GPU or a hosted reconstruction API would bill for those same hours on every room and would send the video off site; we needed neither. The multiplayer relay is the one hosted piece, and it can be self-hosted with `wrangler dev` or left out with `VITE_MP_BUTTON=0`.

Our own code is under the [MIT licence](LICENSE).

<p align="center"><sub>Filmed in K-720. Rendered one splat at a time. 🟡</sub></p>
