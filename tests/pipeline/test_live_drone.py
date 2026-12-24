"""The drone: rules of the mission, the planner, and a whole flight in simulation (pipeline/live/mission.py, explore.py, flight.py)."""

from concurrent.futures import Future

import numpy as np
import pytest

from pipeline.live.explore import APART, FREE, HEIGHTS, SOLID, UNKNOWN, Cubes, Plan, may_be, plan_home, plan_next
from pipeline.live.mission import DroneState, Mission


class Toy:
    """A drone that does what it is told, at half a metre a second."""

    def __init__(self):
        self.p, self.way, self.up, self.flying, self.battery = np.array([0.0, 0.1, 0.0]), [], None, False, 1.0
        self.sure, self.near, self.linked, self.orders = True, 2.0, True, []

    def state(self):
        return DroneState(tuple(self.p), self.flying, bool(self.way), self.battery, self.sure, self.near, self.linked)

    def do(self, o):
        if o.do != "nothing":
            self.orders.append(o.do)
        if o.do == "takeoff":
            self.flying, self.way = True, [np.array([self.p[0], o.height, self.p[2]])]
        elif o.do == "go":
            self.way = [np.array(p) for p in o.way]
        elif o.do == "hold":
            self.way = []
        elif o.do == "land":
            self.way = [np.array([self.p[0], 0.1, self.p[2]])]

    def tick(self, dt):
        self.battery -= dt / 480 if self.flying else 0
        if self.way:
            d = self.way[0] - self.p
            n = np.linalg.norm(d)
            self.p = self.way[0].copy() if n <= 0.5 * dt else self.p + d / n * 0.5 * dt
            if n <= 0.5 * dt:
                self.way.pop(0)
                if self.orders[-1] == "land" and self.p[1] <= 0.11:
                    self.flying = False


def planner(places):
    """Answers at once: one place after the other, then nothing more."""
    rest = [tuple(map(float, p)) for p in places]

    def think(here, home, stops, left, back):
        f = Future()
        far = lambda a, b: float(np.linalg.norm(np.array(a) - b))
        if back:
            f.set_result(Plan([home], far(here, home) / 0.5, 0.0, 0.0, "Coming back"))
        elif not rest or (left is not None and (far(here, rest[0]) + far(rest[0], home)) / 0.5 + 2 > left):
            f.set_result(Plan([], 0.0, 0.0, 0.5, "The time is up" if rest else "Nothing left to see"))
        else:
            p = rest.pop(0)
            f.set_result(Plan([p], far(here, p) / 0.5, far(p, home) / 0.5, 0.5, "Exploring"))
        return f
    return think


def fly(mission, toy, seconds=200.0, events=()):
    """events: (time, what to do then)."""
    t, todo = 0.0, sorted(events, key=lambda e: e[0])
    mission.order("start")
    while t < seconds and mission.phase != "done":
        while todo and todo[0][0] <= t:
            todo.pop(0)[1](mission, toy)
        toy.tick(0.1)
        t += 0.1
        toy.do(mission.step(toy.state(), t))
    return t


PLACES = [(2, 1.5, 0), (2, 1.5, 2), (0, 1.5, 2), (-2, 0.9, 1)]


def at_home(toy):
    return not toy.flying and np.linalg.norm(toy.p[[0, 2]]) < 0.2


def test_whole_flight():
    m, toy = Mission(planner(PLACES)), Toy()
    fly(m, toy)
    assert m.phase == "done" and at_home(toy) and len(m.stops) == 5
    assert toy.orders[0] == "takeoff" and toy.orders[-1] == "land"


def test_it_is_back_in_time():
    for limit in (20, 30, 45):
        m, toy = Mission(planner(PLACES * 5), limit=limit), Toy()
        t = fly(m, toy)
        assert at_home(toy) and t <= limit, (limit, t)


def test_a_person_always_wins():
    m, toy = Mission(planner(PLACES)), Toy()
    t = fly(m, toy, events=[(8, lambda m, d: m.order("land"))])
    assert not toy.flying and t < 13 and not at_home(toy)
    m, toy = Mission(planner(PLACES * 9)), Toy()
    fly(m, toy, events=[(8, lambda m, d: m.order("hold")), (20, lambda m, d: m.order("on")), (30, lambda m, d: m.order("back"))])
    assert at_home(toy) and [text for _, text in m.log].count("Holding") == 1


def test_lost_position():
    lost = lambda v: lambda m, d: setattr(d, "sure", not v)
    m, toy = Mission(planner(PLACES)), Toy()
    fly(m, toy, events=[(6, lost(True)), (7.5, lost(False))])
    assert at_home(toy) and len(m.stops) >= 4                          # found again in time: it goes on
    m, toy = Mission(planner(PLACES)), Toy()
    t = fly(m, toy, events=[(6, lost(True))])
    assert not toy.flying and 9 < t < 14                               # otherwise it lands where it is


def test_link_battery_and_near_things():
    cut = lambda m, d: setattr(d, "linked", False)
    m, toy = Mission(planner(PLACES)), Toy()
    fly(m, toy, events=[(6, cut)])
    assert at_home(toy) and len(m.stops) == 5                          # the link is not needed
    m, toy = Mission(planner(PLACES * 9)), Toy()
    t = fly(m, toy, events=[(8, lambda m, d: m.order("hold")), (9, cut)])
    assert at_home(toy) and t < 40                                     # it does not hold for ever
    m, toy = Mission(planner(PLACES * 40)), Toy()
    toy.battery = 0.3
    fly(m, toy)
    assert at_home(toy) and toy.battery > 0.1
    m, toy = Mission(planner(PLACES)), Toy()
    fly(m, toy, events=[(6, lambda m, d: setattr(d, "near", 0.1)), (8, lambda m, d: setattr(d, "near", 2.0))])
    assert at_home(toy) and "hold" in toy.orders


def test_a_slow_planner_never_blocks():
    m, toy = Mission(lambda *a: Future(), limit=30), Toy()             # never answers
    t = fly(m, toy, seconds=60, events=[(25, lambda m, d: m.order("land"))])
    assert m.phase == "done" and t < 30


def cubes():
    """A room of 6 x 2.6 x 4 m, known to be free but for the far end; a wall with a gap of 1 m in the middle."""
    s = np.full((60, 26, 40), FREE, np.uint8)
    s[[0, -1]], s[:, [0, -1]], s[:, :, [0, -1]] = SOLID, SOLID, SOLID
    s[30, :, :] = SOLID
    s[30, 1:-1, 15:25] = FREE
    s[45:59, 1:-1, 1:-1] = UNKNOWN
    return Cubes(s, np.array([-3.0, 0.0, -2.0]), np.array([0.1, 0.1, 0.1]))


def test_planner_flies_through_known_free_space_only():
    c = cubes()
    here, home, stops = (-2.0, 1.5, 0.0), (-2.0, 1.5, 0.0), []
    for _ in range(12):
        plan = plan_next(c, here, home, np.array([*stops, here]), None)
        if not plan.way:
            break
        last = here
        for p in plan.way:
            for q in np.linspace(last, p, 60):
                away = np.linalg.norm((np.argwhere(c.state == SOLID) + 0.5) * 0.1 + c.low - q, axis=1).min()
                assert c.state[c.cell(q)] == FREE and away > 0.25
            last = p
        stops.append(here)
        here = plan.way[-1]
    assert max(p[0] for p in stops) > 0.2                              # it went through the gap to look into the unknown
    back = plan_home(c, here, home)
    assert back.way and np.allclose(back.way[-1], home, atol=0.1)
    assert may_be(c, c.cell(home), 0.4)[c.cell(home)]


def test_planner_never_proposes_the_place_where_it_is():
    """That is a way of length 0, and the drone took it for "nothing left to see" and went home at once."""
    c, step = cubes(), round(APART / 0.1)
    for h in HEIGHTS:
        for x in range(step // 2, 30, step):
            here = tuple(c.low + (np.array([x, int(h / 0.1), step // 2 + step * 2]) + 0.5) * 0.1)
            plan = plan_next(c, here, here, np.zeros((0, 3)), None)
            assert plan.way or plan.why == "Nothing left to see"
            assert plan.way or x < 5                                   # too close to the wall to get away from there


def test_planner_keeps_the_time():
    c = cubes()
    home = (-2.0, 1.5, 0.0)
    assert not plan_next(c, home, home, np.array([home]), 2.0).way
    for left in (6.0, 10.0):
        plan = plan_next(c, home, home, np.array([home]), left)
        assert plan.way and plan.seconds + plan.home <= left


@pytest.mark.parametrize("limit", [40])
def test_flight_in_simulation(room, tmp_path, limit):
    from pipeline.live.flight import Flight
    from pipeline.live.session import Session
    from pipeline.live.simdrone import SimDrone
    drone = SimDrone(room, door=(1.3, 1.2))
    f = Flight(drone, tmp_path / "flight", "Test room", drone.size, limit, pace=0)
    f.run()
    assert f.mission.phase == "done" and not f.error and f.t <= limit and drone.touched == 0
    assert np.hypot(drone.true[0] - f.mission.home[0], drone.true[2] - f.mission.home[2]) < 0.3
    s = Session(tmp_path / "flight")
    assert s.option == "drone" and len(list(s.with_image())) == f.photos > 40 and s.size == pytest.approx(drone.size)
    assert f.mission.captured > 0.5 and f.picture()["w"] > 40
