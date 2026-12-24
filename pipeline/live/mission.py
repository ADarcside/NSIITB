"""
Namma Space: the rules of a capture flight, for any drone.

The drone captures a room on its own: take off at the door, explore, come back in time, land. A person can always say hold,
go on, come back or land now. step() is called about ten times a second with what the drone reports. It answers with one order
and never waits: planning (pipeline/live/explore.py) runs beside it, and the drone hovers until the plan is there.

What it does by itself, the most important first
    land now          because the person said so, or because it does not know where it is for longer than 3 seconds
    stop              something is closer than it should be; it then looks for another way
    come back         the time or the battery only just reaches, everything is seen, or no more orders arrive while it holds
Losing the radio link alone changes nothing: it finishes the flight and lands where it started.

Tested in simulation only (pipeline/live/simdrone.py). A real drone needs its own Vehicle, a safety pilot and a net.
"""

from __future__ import annotations

from typing import Any, Callable, List, NamedTuple, Optional, Protocol, Tuple

Point = Tuple[float, float, float]
TOO_CLOSE = 0.22                          # metres to the nearest thing: stop
LOST_FOR = 3.0                            # seconds without a sure position: land
RESERVE = 4.0                             # seconds to spare when it turns back
BATTERY_LEFT = 0.15                       # land with this much


class DroneState(NamedTuple):
    """What a drone reports. Room frame: metres, x along the length, y up, z along the width, floor 0."""
    position: Point
    flying: bool
    moving: bool
    battery: float                        # 0 to 1
    sure: bool                            # it knows where it is
    near: float                           # metres from its middle to the nearest thing that its sensors see now
    linked: bool                          # orders and pictures get through


class Order(NamedTuple):
    do: str                               # nothing, takeoff, go, hold, land
    way: Tuple[Point, ...] = ()
    height: float = 0.0


class Vehicle(Protocol):
    """All that a mission needs from a drone. Every call returns at once."""
    def state(self) -> DroneState: ...
    def takeoff(self, height: float) -> None: ...
    def go(self, way: Tuple[Point, ...]) -> None: ...
    def hold(self) -> None: ...
    def land(self) -> None: ...


class Mission:
    """think(here, home, stops, seconds left or None, coming back) returns a future with a Plan or None."""

    def __init__(self, think: Callable[..., Any], limit: Optional[float] = None, height: float = 1.5) -> None:
        self.think, self.limit, self.height = think, limit, height
        self.phase, self.text = "ready", "Ready"                       # ready, takeoff, explore, hold, back, land, done
        self.home: Point = (0.0, 0.0, 0.0)
        self.began = self.full = 0.0
        self.stops: List[Point] = []
        self.trail: List[Point] = []
        self.captured = 0.0
        self.log: List[Tuple[float, str]] = []
        self._wish = ""
        self._plan: Any = None                                         # a future while it thinks
        self._home_in = 0.0                                            # seconds back to the start from where it flies to
        self._arrive: Optional[float] = None                           # when it should have arrived
        self._pause = self._lost = self._unlinked = self._close = None  # since when, or None
        self._tries = 0

    # ---------- the person ----------

    def order(self, what: str) -> None:
        """start, hold, on, back, land"""
        if what in ("start", "hold", "on", "back", "land"):
            self._wish = what

    # ---------- the drone ----------

    def step(self, s: DroneState, now: float) -> Order:
        wish, self._wish = self._wish, ""
        if self.phase == "done":
            return Order("nothing")
        if self.phase == "ready":
            if wish != "start":
                return Order("nothing")
            self.home, self.began, self.full = (s.position[0], self.height, s.position[2]), now, s.battery
            self._say(now, "takeoff", "Taking off")
            return Order("takeoff", height=self.height)
        if self.phase == "land":
            if not s.flying:
                self._say(now, "done", "Landed")
            return Order("nothing")
        if not s.flying and self.phase != "takeoff":                   # it stands on the ground although nobody told it to
            self._say(now, "done", "It has landed by itself")
            return Order("nothing")
        if wish == "land":
            return self._land(now, "Landing where it is")
        if not s.sure:
            self._lost = now if self._lost is None else self._lost
            if now - self._lost > LOST_FOR:
                return self._land(now, "Landing: it does not know where it is")
            self.text = "Stopped: finding out where it is"
            self._plan = self._arrive = None
            return Order("hold")
        if self._lost is not None:
            self._lost = None
            return self._think(s, now)
        if not self.trail or _far(self.trail[-1], s.position) > 0.3:
            self.trail.append(s.position)
        if self.phase == "takeoff":
            if abs(s.position[1] - self.height) > 0.1 or s.moving:
                return Order("nothing")
            self.stops.append(s.position)
            self.phase = "explore"
            self._pause = now
        if s.near < TOO_CLOSE and s.moving:
            if self._close is None:
                self._close = now
                self._say(now, self.phase, "Something is close: looking for another way")
                self._arrive = None
                self._pause = now
                self._plan = None
                return Order("hold")
        elif s.near > 1.3 * TOO_CLOSE:
            self._close = None

        if wish == "hold" and self.phase in ("explore", "back"):
            self._say(now, "hold", "Holding")
            self._plan = self._arrive = self._pause = None
            return Order("hold")
        if self.phase == "hold":
            self._unlinked = None if s.linked else now if self._unlinked is None else self._unlinked
            if wish == "on":
                self._say(now, "explore", "Going on")
                return self._think(s, now)
            if wish == "back" or self._must_return(s, now, _far(s.position, self.home) * 3):
                return self._back(s, now, "Coming back" if wish == "back" else "Coming back: the time or the battery only just reaches")
            if self._unlinked is not None and now - self._unlinked > 10:
                return self._back(s, now, "Coming back: no more orders arrive")
            return Order("nothing")
        if self.phase == "explore":
            if wish == "back":
                return self._back(s, now, "Coming back")
            if self._must_return(s, now, max(self._home_in, _far(s.position, self.home) / 0.5)):
                return self._back(s, now, "Coming back: the time or the battery only just reaches")
        return self._fly(s, now)

    # ---------- inside ----------

    def _fly(self, s: DroneState, now: float) -> Order:
        if self._plan is not None:                                     # it hovers and thinks
            if not self._plan.done():
                return Order("nothing")
            plan, self._plan = self._plan.result(), None
            if self.phase == "back":
                way = tuple(plan.way) if plan else self._along_the_trail(s.position)
                if not way or _far(s.position, self.home) < 0.15:
                    return self._land(now, "Landing")
                self._arrive = now + _length(s.position, way) / 0.5 * 2 + 3
                return Order("go", way)
            self.captured = max(self.captured, plan.captured)
            if not plan.way:
                return self._back(s, now, f"Coming back: {plan.why[0].lower()}{plan.why[1:]}")
            self._home_in = plan.home
            self._arrive = now + plan.seconds * 2 + 3
            self.text = "Exploring"
            return Order("go", tuple(plan.way))
        if self._arrive is not None:                                   # on the way
            if s.moving:
                if now > self._arrive:
                    self._tries += 1
                    self._arrive = None
                    if self._tries > 3 and self.phase == "explore":
                        return self._back(s, now, "Coming back: it cannot get on")
                    self._pause = now
                    return Order("hold")
                return Order("nothing")
            self._arrive, self._tries, self._pause = None, 0, now
            if self.phase == "explore":
                self.stops.append(s.position)
            return Order("nothing")
        if self._pause is not None and now - self._pause < 0.5:        # a sharp picture from here
            return Order("nothing")
        self._pause = None
        if self.phase == "back" and _far(s.position, self.home) < 0.3:
            return self._land(now, "Landing")
        return self._think(s, now)

    def _think(self, s: DroneState, now: float) -> Order:
        left = None if self.limit is None else self.limit - (now - self.began) - self._down() - RESERVE
        self._plan = self.think(s.position, self.home, list(self.stops), left, self.phase == "back")
        return Order("nothing")

    def _down(self) -> float:
        return self.height / 0.5

    def _must_return(self, s: DroneState, now: float, home_in: float) -> bool:
        flown = now - self.began
        if self.limit is not None and flown + home_in + self._down() + RESERVE * 0.5 > self.limit:
            return True
        used = self.full - s.battery
        return s.battery < BATTERY_LEFT + (used / flown if flown > 5 else 0.0) * (home_in + self._down())

    def _back(self, s: DroneState, now: float, why: str) -> Order:
        self._say(now, "back", why)
        self._arrive = self._pause = None
        self._think(s, now)
        return Order("hold")

    def _land(self, now: float, why: str) -> Order:
        self._say(now, "land", why)
        self._plan = self._arrive = None
        return Order("land")

    def _along_the_trail(self, here: Point) -> Tuple[Point, ...]:
        """Back over the places it came by: they were free a moment ago."""
        return (*reversed(self.trail), self.home) if self.trail else ()

    def _say(self, now: float, phase: str, text: str) -> None:
        self.phase, self.text = phase, text
        self.log.append((round(now - self.began, 1), text))


def _far(a: Point, b: Point) -> float:
    return sum((p - q) ** 2 for p, q in zip(a, b)) ** 0.5


def _length(here: Point, way: Tuple[Point, ...]) -> float:
    return sum(_far(a, b) for a, b in zip((here, *way), way))
