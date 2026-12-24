"""
Namma Space: one capture flight from START to the finished recording.

Ten times a second: ask the drone how it is, let the mission decide, pass on the order. The depth pictures go into the live map,
where the planner sees what is free and what is missing. Photos and depth go into the same kind of folder as with the phone, so
the same builder makes the room; nothing in it depends on the phone.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from pipeline import scan as sc
from pipeline.live import explore
from pipeline.live.livemap import LiveMap
from pipeline.live.mission import DroneState, Mission, Order, Point
from pipeline.live.scene import Shape, room_state
from pipeline.live.session import Writer
from pipeline.live.simdrone import DEPTH, PHOTO, REACH, SimDrone

TICK, SENSE = 0.1, 0.5                    # seconds between orders, and between looks
APART, OFTEN = 0.35, 1.5                  # a new photo after so many metres, or seconds


class Flight:
    def __init__(self, drone: SimDrone, folder: Path, name: str, size: Sequence[float], limit: Optional[float] = None,
                 pace: float = 1.0, **about: Any) -> None:
        """pace: 1 is real time, 0 as fast as the computer can."""
        self.drone, self.size, self.pace = drone, [float(v) for v in size], pace
        self.writer = Writer(folder, "drone", name, self.size, "simulated drone", **about)
        self.map = LiveMap(0.05, colour=False, far=REACH)
        self.lock = threading.Lock()                                   # the planner reads the map while the drone adds to it
        self.pool = ThreadPoolExecutor(1)
        self.mission = Mission(self._think, limit)
        self.cubes: Optional[explore.Cubes] = None
        self.t, self.error, self.photos = 0.0, "", 0
        self._sensed, self._photo_at, self._photo_t, self._moving = -9.0, np.full(3, 99.0), -9.0, False
        self.thread: Optional[threading.Thread] = None

    # ---------- planning ----------

    def look_at_map(self, been: Sequence[Point]) -> explore.Cubes:
        """What is known now. been: where the drone was, so there is room for it, although its sensors cannot see so close."""
        with self.lock:
            s = self.map.surface(0.3)
            fit = sc.Fit(np.eye(4), 1.0, np.array(self.size), 0.0, None, "")
            # one look at something far away says little about where that is, but the space in between is certainly free
            _, free, solid = room_state(self.map, fit, Shape(s.xyz, s.normal, s.xyz, s.xyz), self.size, 0.03)
        state = np.zeros(free.shape, np.uint8)
        state[free], state[solid] = explore.FREE, explore.SOLID
        l, w, h = self.size
        cubes = explore.Cubes(state, np.array([-l / 2, 0.0, -w / 2]), np.array([l, h, w]) / state.shape)
        explore.clear_around(cubes, been, 0.35)
        return cubes

    def _think(self, here: Point, home: Point, stops: List[Point], left: Optional[float], back: bool) -> Future:
        been = [*self.mission.trail, here]

        def work() -> Optional[explore.Plan]:
            self.cubes = cubes = self.look_at_map(been)
            if back:
                return explore.plan_home(cubes, here, home)
            return explore.plan_next(cubes, here, home, np.array(stops), left)
        return self.pool.submit(work)

    # ---------- flying ----------

    def sense(self, s: DroneState) -> None:
        p = np.array(s.position)
        stopped = self._moving and not s.moving
        photo = s.flying and (stopped or np.linalg.norm(p - self._photo_at) > APART or self.t - self._photo_t > OFTEN)
        for look in self.drone.look(photo):
            with self.lock:
                self.map.add(look.guard, look.pose, DEPTH)
            if photo:
                self.writer.add(self.t, look.pose, look.photo, PHOTO, look.depth, DEPTH)
        if photo:
            self._photo_at, self._photo_t = p, self.t
            self.photos += 4
        self._moving, self._sensed = s.moving, self.t

    def tick(self) -> None:
        self.drone.tick(TICK)
        self.t += TICK
        s = self.drone.state()
        if s.flying and (self.t - self._sensed >= SENSE - 1e-6 or (self._moving and not s.moving)):
            self.sense(s)
            s = self.drone.state()
        o: Order = self.mission.step(s, self.t)
        if o.do == "takeoff":
            self.drone.takeoff(o.height)
        elif o.do == "go":
            self.drone.go(o.way)
        elif o.do in ("hold", "land"):
            getattr(self.drone, o.do)()

    def run(self, most: float = 900.0) -> None:
        """Flies until it has landed."""
        try:
            if self.mission.phase == "ready":
                self.mission.order("start")
            while self.mission.phase != "done":
                began = time.time()
                self.tick()
                if self.t > most and self.mission.phase != "land":
                    self.mission.order("land")
                plan = self.mission._plan
                if self.pace:
                    time.sleep(max(0.0, TICK / self.pace - (time.time() - began)))
                elif plan is not None and not plan.done():             # do not let the clock run away from the planner
                    plan.exception()
        except Exception as e:                                         # a crash of the program must not look like a flight
            self.error = f"{type(e).__name__}: {e}"
            self.mission.phase, self.mission.text = "done", "The simulation stopped with an error"
            raise
        finally:
            self.writer.close()
            self.pool.shutdown(wait=False)
            getattr(self.drone, "close", lambda: None)()

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    # ---------- for the screen ----------

    def state(self) -> Dict[str, Any]:
        s, m = self.drone.state(), self.mission
        return dict(phase=m.phase, text=m.text, t=round(self.t, 1), limit=m.limit, battery=round(s.battery, 3), captured=round(m.captured, 3),
                    at=[round(v, 2) for v in s.position], photos=self.photos, linked=s.linked, error=self.error)

    def picture(self) -> Dict[str, Any]:
        """The map from above: 0 unknown, 1 free, 2 something stands there."""
        c = self.cubes
        if c is None:
            return {}
        a, b = (int(np.clip(v / c.size[1], 0, c.state.shape[1])) for v in (0.3, 1.9))
        part = c.state[:, a:b]
        top = np.where((part == explore.SOLID).any(1), 2, np.where((part == explore.FREE).any(1), 1, 0))
        return dict(w=top.shape[0], h=top.shape[1], cells="".join(map(str, top.T.ravel())), size=self.size,
                    trail=[[round(p[0], 2), round(p[2], 2)] for p in self.mission.trail], home=[self.mission.home[0], self.mission.home[2]],
                    stops=[[round(p[0], 2), round(p[2], 2)] for p in self.mission.stops])
