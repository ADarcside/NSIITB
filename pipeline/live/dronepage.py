"""Namma Space: the drone on the laptop's page (page/drone.js). Simulation only: the drone and its cameras exist only in here."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

from pipeline.live import jobs
from pipeline.live.flight import Flight
from pipeline.live.session import new_id
from pipeline.live.simdrone import SimDrone
from pipeline.live.server import Bad, Program, clean_name


class Panel:
    """The flight that runs now, or the last one."""

    def __init__(self, program: Program, scene: str, door: Any, limit: Any, name: str) -> None:
        self.program, self.scene, self.name = program, scene, name
        program.scene(scene)                                           # it must exist
        try:
            self.door = (float(door[0]), float(door[1]))
        except (TypeError, ValueError, IndexError):
            self.door = None
        self.limit = float(limit) if isinstance(limit, (int, float)) and 20 <= limit <= 900 else None
        self.flight: Optional[Flight] = None
        self.folder = program.data / "captures" / new_id()
        self.job, self.problem = "", ""
        self.shown: Dict[str, Any] = dict(phase="loading", text="Preparing the simulated drone", t=0, limit=self.limit, battery=1.0, captured=0,
                                          at=None, photos=0, linked=True, error="")
        self.map: Dict[str, Any] = {}
        self.cut_at: Optional[float] = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            drone = SimDrone(self.program.scene(self.scene), self.door)
            self.flight = Flight(drone, self.folder, self.name, drone.size, self.limit, simulated_from=self.scene)
            self.flight.run()
            if self.flight.photos >= 8:
                self.job = jobs.start(self.program.data, self.program.site, "capture", self.name, folder=str(self.folder), size=drone.size)
            else:
                self.problem = "It saw too little to build a room."
        except Exception as e:                                         # the page has to say so instead of waiting for ever
            self.problem = f"The simulation stopped: {e}"

    def state(self, full: bool = False) -> Dict[str, Any]:
        """What the ground station knows. While the link is cut it knows nothing new."""
        f = self.flight
        if f and (f.drone.linked or f.mission.phase == "done"):
            self.shown, self.cut_at = f.state(), None
            if full:
                self.map = f.picture()
        elif f and self.cut_at is None:
            self.cut_at = time.time()
        out = dict(self.shown, name=self.name, scene=self.scene, job=self.job, problem=self.problem, simulation=True,
                   silent=round(time.time() - self.cut_at) if self.cut_at else 0)
        return dict(out, map=self.map) if full else out


def command(program: Program, what: str, v: Dict[str, Any]) -> Dict[str, Any]:
    panel: Optional[Panel] = program.drone
    if what == "start":
        if panel and panel.shown["phase"] not in ("done",) and not panel.problem:
            raise Bad(409, "a drone is already flying")
        program.drone = Panel(program, str(v.get("scene")), v.get("door"), v.get("limit"), clean_name(v.get("name")))
    elif what == "close":
        if panel and (panel.shown["phase"] == "done" or panel.problem):
            program.drone = None
        return dict(ok=True)
    elif panel is None or panel.flight is None:
        raise Bad(409, "no drone is flying")
    elif what == "link":                                               # for trying out: what happens without a radio link?
        panel.flight.drone.linked = not v.get("cut")
    elif what in ("hold", "on", "back", "land"):
        if panel.flight.drone.linked:
            panel.flight.mission.order(what)
        else:
            raise Bad(409, "the link is cut: the drone cannot hear you")
    else:
        raise Bad(404, "not found")
    return program.drone.state()
