# Live capture: a room in minutes, without a GPU

This branch adds a program for the laptop that turns a recording into a room for the viewer within minutes. There are four ways in. They do not depend on each other, and all of them end in the same builder and the same kind of scene.

| Way in | What it needs | What it gives |
|---|---|---|
| **Phone** | an Android phone with depth in Chrome | a live 3D map while filming: position, walls, gaps, things found by themselves; every picture is copied to the laptop at once |
| **Old video** | any film of the room and its size | a sketch in about 10 seconds, then the measured room |
| **Drone** | nothing, it is a **simulation** | plans and flies a capture inside a finished room, so the software can be tried without hardware |
| **Scan file** | `.ply` or `.spz` from another app | upright, in metres, with a floor map |

## Start

```
python -m pip install numpy scipy numba opencv-python-headless
python -m pipeline.live.install          # once: warms up, puts an icon on the desktop
python -m pipeline.live                  # or click the icon
```

The `namma-space` site has to lie next to this folder, or give its place with `--site`. Recordings are kept in `~/NammaSpace`. The page opens in the browser at `http://localhost:8000`.

## Phone

1. Copy `pipeline/live/page/capture.html`, `capture-sw.js` and the folder `capture/` into `round2/` of the hosted site once. Chrome only gives position and depth to a page with https.
2. Laptop and phone in the same Wi-Fi (the phone's own hotspot is best). Press **Phone** on the laptop and scan the code. After the first visit the page also opens without internet.
3. Press **PHONE CHECK** once on a new phone. It says whether position, picture and depth work.
4. Stand in the doorway, press **START**, walk slowly. Green is measured, orange is missing, the arrow shows the way to the next gap. Nothing has to be typed; the size of the room can be given, but does not have to be.
5. Press **DONE**. If the laptop is near, the room is ready about a minute later and gets sharper for some minutes more.

If the laptop is not near, the recording stays on the phone and is copied later, or saved as one file. If the phone cannot measure (every iPhone, some Android phones), send a normal video from the same page.

## Old video

Choose the file and give the size of the room. A camera alone cannot tell metres. Films up to three minutes are read completely, longer ones at up to 900 places.

- **Sketch:** a plain room of the given size with the sharpest pictures on its walls. It says NOT MEASURED everywhere and offers no routes.
- **Measured room:** camera path, lens and depth are found from the pictures alone. It takes the place of the sketch under the same address.
- If the film does not allow it, the sketch stays and the page says why.

Best films: walk while filming, turn slowly (a quarter turn in about four seconds), switch all lights on. Smear from fast turning is what makes a room look soft, more than anything else. If the camera app has a shutter setting, 1/120 s or faster.

The sizes only set the scale. If one of them does not fit the film, the room says so ("Check the length") and the measured value is used. Sizes in feet are recognised by the height of the camera.

## Drone (simulation)

Choose a finished room, click where the door is, set a time limit, press **START**. The simulated drone knows only the size of the room and the door. It looks around with four cameras, plans its way through space it has seen to be free, comes back in time and lands. **HOLD**, **COME BACK** and **LAND NOW** always work. *Cut the radio link* shows what it does alone: it finishes and comes back.

No real drone is connected. `pipeline/live/mission.py` only needs something with `state, takeoff, go, hold, land`, so a real one can be added later, with a safety pilot and a net.

## Quick fixes

**Fix** next to a room opens it from above: move, turn, remove or add a piece, confirm names, set one true length, undo. Everything placed by hand gets a blue outline and the words BY HAND. The untouched build is kept; all steps are played on it again. The same from Python:

```python
from pipeline.live.fixes import Room
r = Room("../namma-space/round2/scn_...")
r.move("Table 2", dx=0.4, turn=90)
r.remove("Box 1")
r.save()
```

## Best picture on the lab PC

A computer with an NVIDIA card and Nerfstudio 1.1.5 can train the picture of a room that was already recorded. It needs no COLMAP, because positions, lens and size are known, and it starts from the finished surface.

```
python -m pipeline.live.gpu <capture folder> --site ../namma-space
```

Floor map, names and NOT SEEN signs stay as they are. **We have not run this step on a card yet**; the parts before and after the training are tested with a stand-in.

## What it never does

- It does not invent walls. What nobody filmed is grey with orange stripes and says **NOT SEEN**.
- Names found by shape carry a **?** until somebody confirms them.
- It says when the sizes given do not fit the recording, or when a part of it could not be used.

## How it works

| Step | File |
|---|---|
| Recording: photos, depth, positions | `pipeline/live/session.py` |
| Positions put right by comparing photos; focal length and bend of the lens; parts of an interrupted recording joined | `align.py` |
| Old video: pictures, camera path, depth | `video.py`, `track.py`, `stereo.py`, `sketch.py` |
| Map of small cubes, the same on phone and laptop | `livemap.py`, `page/capture/livemap.js` |
| Room: walls, colours, floor map | `scene.py`, `paint.py`, `pipeline/scan.py` |
| Sharper picture: splats compared with the photos, most work on small details (prints, bars, things, edges) | `polish.py`, `details.py` |
| Names by shape | `names.py` |
| Training on a graphics card (optional) | `gpu.py` |
| Drone: where to go, rules, simulation | `explore.py`, `mission.py`, `simdrone.py`, `flight.py` |
| Program, jobs, pages | `server.py`, `jobs.py`, `page/` |

The laptop page answers only on the laptop itself. The phone side opens when **Phone** is pressed and only takes pictures from a phone that has the key from the code. What goes through the Wi-Fi is not encrypted, so use the phone's own hotspot, not a public network.
