"""The parts that know nothing about Home Assistant's state machine."""

from __future__ import annotations

import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from custom_components.adaptive_heating import model
from custom_components.adaptive_heating.history import resample
from custom_components.adaptive_heating.planner import horizon_minutes, make_plan
from custom_components.adaptive_heating.rules import RuleLearner
from custom_components.adaptive_heating.sample_log import KEEP, SampleLog
from custom_components.adaptive_heating.schedule import changes_from_week

STEP = model.STEP_SECONDS
TRUE = np.array([0.7, 0.4, 5.0, 0.8, 0.05, 0.25, 0.3, 0.05])
PLAN = {
    "tolerance": 0.3,
    "max_overshoot": 0.3,
    "min_on": 10,
    "min_off": 10,
    "max_preheat": 180,
}


def made_up_series(days: float = 5, params: np.ndarray = TRUE) -> model.Series:
    """Measurements that follow the model exactly, heated by a thermostat with a moving target."""
    n = int(days * 288)
    time = 1_736_121_600 + np.arange(n) * float(STEP)
    outdoor = 5 + 3 * np.sin(np.arange(n) / 288 * 2 * np.pi)
    sun = model.sun_height(time, 52, 5)
    tau, rho, a, b, c, g, s, f = params
    room, heat = np.empty(n), np.zeros(n)
    air, walls, charge, on = 18.0, 18.0, 0.0, False
    for i in range(n):
        room[i] = air
        target = 20 if i % 288 > 200 else 17
        on = air < target + (0.2 if on else -0.2)
        heat[i] = on
        charge += model.DT / (tau * rho if on > charge else tau) * (on - charge)
        slope = a * charge - b * (air - walls) - c * (air - outdoor[i]) + s * sun[i] + f
        air, walls = air + model.DT * slope, walls + model.DT * g * (air - walls)
    return model.Series(time, room, outdoor, heat, np.zeros(n, bool), sun)


def test_fit_learns_an_unknown_room() -> None:
    """The fit must forecast much better than the starting values it is pulled towards."""
    series = made_up_series()
    fitted = model.fit(series)
    now = len(series.time) - 1
    before, after = (model.recent_error(series, p, now) for p in (model.PRIOR, fitted))
    assert after < 0.05
    assert after < before / 3


def test_fit_needs_data() -> None:
    """Too short, never heated or full of gaps: no model is better than a wild one."""
    assert model.fit(made_up_series(0.4)) is None
    never_heated = made_up_series(3)
    never_heated.heat[:] = 0
    assert model.fit(never_heated) is None
    gaps = made_up_series(3)
    gaps.room[::20] = np.nan
    assert model.fit(gaps) is None
    assert not model.can_forecast(gaps, len(gaps.time) - 1)


def test_sun_height_is_plausible() -> None:
    """High at noon in June, low at noon in December, nothing at midnight."""
    june, december = datetime(2025, 6, 21, 12).timestamp(), datetime(2025, 12, 21, 12).timestamp()
    noon = model.sun_height(np.array([june, december, june + 43200]), 52, 0)
    assert noon[0] > 0.8
    assert 0.1 < noon[1] < 0.35
    assert noon[2] == 0


def simple_room(start: float, gain: float = 2.0, loss: float = 0.5):
    """A forecast without memory: `gain` K/h while heating, `loss` K/h otherwise."""

    def forecast(heat: np.ndarray) -> np.ndarray:
        change = (heat * (gain + loss) - loss) / 12
        return start + np.hstack([np.zeros((len(heat), 1)), np.cumsum(change, axis=1)])

    return forecast


def test_planner_preheats_as_late_as_possible() -> None:
    """2 K to climb at 2 K/h, two hours ahead: wait, then heat about an hour."""
    targets = [(0.0, 15.0), (120.0, 20.0)]
    plan = make_plan(targets, simple_room(18.5), heating=False, since_minutes=300, **PLAN)
    assert not plan.heat_now
    assert 30 <= plan.start <= 75
    late = make_plan([(0.0, 15.0), (45.0, 20.0)], simple_room(18.5), heating=False, since_minutes=300, **PLAN)
    assert late.start <= 10


def test_planner_leaves_a_warm_room_alone() -> None:
    plan = make_plan([(0.0, 17.0)], simple_room(21), heating=False, since_minutes=300, **PLAN)
    assert plan.start is None
    assert not plan.heat_now


def test_planner_respects_the_shortest_burn_and_pause() -> None:
    cold = make_plan([(0.0, 20.0)], simple_room(18), heating=False, since_minutes=2, **PLAN | {"min_off": 30})
    assert cold.start >= 28
    hot = make_plan([(0.0, 17.0)], simple_room(22), heating=True, since_minutes=1, **PLAN | {"min_on": 20})
    assert hot.heat_now


def test_planner_gives_up_on_nonsense() -> None:
    nonsense = make_plan(
        [(0.0, 20.0)],
        lambda heat: np.full((len(heat), heat.shape[1] + 1), np.nan),
        heating=False,
        since_minutes=9,
        **PLAN,
    )
    assert nonsense is None


def test_horizon_looks_past_the_next_rise() -> None:
    assert horizon_minutes([(0, 16), (90, 20)], 180) == 150
    assert horizon_minutes([(0, 16), (400, 20)], 180) == 150
    assert horizon_minutes([(0, 20), (30, 16)], 180) == 150


def run_cycle(learner: RuleLearner, rate: float, after_heat: float, start: float = 0) -> float:
    """One hour on, then two hours off."""
    room, now = 18.0, start
    for minute in range(0, 181, 5):
        heating = minute < 60
        learner.update(now, round(room, 3), heating)
        now += 300
        if heating:
            room += rate / 12 if minute >= 15 else 0
        else:
            room += after_heat / 6 if minute < 90 else -0.02
    return now


def test_rules_learn_rate_and_after_heat() -> None:
    learner = RuleLearner()
    now = 0.0
    for _ in range(12):
        now = run_cycle(learner, 3.0, 0.6, now)
    assert learner.learned.rate == pytest.approx(3.0, abs=0.1)
    assert learner.learned.after_heat == pytest.approx(0.6, abs=0.1)


def test_rules_ignore_disturbed_and_broken_cycles() -> None:
    learner = RuleLearner()
    for minute in range(0, 120, 5):
        learner.update(minute * 60, 18 + minute / 60, True, disturbed=minute == 60)
    learner.update(10_000, None, False)
    learner.update(90_000, 18.0, False)
    assert learner.learned.rate_count == 0
    assert learner.learned.after_heat_count == 0


def test_radiator_charge_rises_and_fades() -> None:
    learner = RuleLearner()
    for i in range(8):
        learner.update(i * 300, 18, True)
    assert learner.charge == 1
    for i in range(8, 26):
        learner.update(i * 300, 18, False)
    assert 0.05 < learner.charge < 0.25


def test_log_keeps_gaps_and_forgets_old_rows() -> None:
    log = SampleLog()
    log.add(0, 18, 5, 0, False)
    log.add(100, 99, 5, 0, False)  # same five minutes
    log.add(900, 18.5, None, 2, True)
    assert len(log) == 4
    assert log.series(52, 5).outdoor[3] == 5  # held
    for i in range(KEEP + 50):
        log.add(1200 + i * STEP, 18, 5, 0, False)
    assert len(log) == KEEP
    log.add(1e9, 18, 5, 0, False)
    assert len(log) == 1


def test_short_gaps_are_bridged_and_long_ones_are_not() -> None:
    """A restart may not stop the model for hours, but nothing is learned from invented rows."""
    log = SampleLog()
    for step, room in ((0, 18.0), (3, 19.5), (12, 20.0)):
        log.add(step * STEP, room, 5, 0, False)
    log.add(13 * STEP, None, 5, 0, False)
    series = log.series(52, 5)
    assert series.room[:4].tolist() == pytest.approx([18, 18.5, 19, 19.5])
    assert series.disturbed[:4].tolist() == [False, True, True, False]
    assert np.isnan(series.room[4:12]).all()
    assert np.isnan(series.room[13])  # now missing stays missing


def test_log_drops_the_future_when_the_clock_goes_back() -> None:
    log = SampleLog()
    for step in range(10):
        log.add(step * STEP, 18 + step, 5, 0, False)
    log.add(4 * STEP, 30, 5, 0, False)
    assert log.series(52, 5).room.tolist() == [18, 19, 20, 21, 30]
    log.add(-STEP, 17, 5, 0, False)
    assert len(log) == 1


def test_log_survives_storage() -> None:
    log = SampleLog()
    log.add(300, 18.123, None, 0.5, True)
    log.add(1200, None, 4, 0, False)
    copy = SampleLog.from_dict(log.as_dict())
    assert copy.as_dict() == log.as_dict()
    assert copy.last == log.last == 4


def test_log_sees_a_sudden_drop() -> None:
    log = SampleLog()
    for i, room in enumerate((20, 20, 19.9, 19.1)):
        log.add(i * STEP, room, 5, 0, False)
    assert log.dropping()
    log.add(4 * STEP, None, 5, 0, False)
    assert not log.dropping()


def test_history_is_put_on_the_grid() -> None:
    """Heat is a share of the five minutes before, unavailable is a gap and old values expire."""
    room = [(0.0, 18.0), (1500.0, None), (2100.0, 19.0)]
    heat = [(0.0, 0.0), (600.0 + 180, 1.0), (1200.0, 0.0)]
    temperature, outdoor, share = resample([room, [], heat], first=1, steps=60)
    assert temperature[:4].tolist() == [18, 18, 18, 18]
    assert np.isnan(temperature[4:6]).all()
    assert temperature[6] == 19
    assert math.isnan(temperature[-1])
    assert np.isnan(outdoor).all()
    assert share[:5].tolist() == pytest.approx([0, 0, 0.4, 1, 0])


BRUSSELS = ZoneInfo("Europe/Brussels")


def minutes_and_targets(week: dict, now: datetime) -> list[tuple[float, float]]:
    return [
        ((moment.timestamp() - now.timestamp()) / 3600, target)
        for moment, target in changes_from_week(week, now, 20, 16)
    ]


def test_schedule_blocks_and_own_temperature() -> None:
    week = {
        "monday": [
            {"from": time(7), "to": time(9)},
            {"from": "17:00:00", "to": "22:00:00", "data": {"temperature": "21.5"}},
        ]
    }
    now = datetime(2025, 1, 6, 6, tzinfo=BRUSSELS)
    assert minutes_and_targets(week, now)[1:] == [(1, 20), (3, 16), (11, 21.5), (16, 16)]
    during = minutes_and_targets(week, now.replace(hour=8))
    assert during[0][1] == 20
    assert during[1] == (1, 16)


@pytest.mark.parametrize("own", [68, -3, "warm", None, "nan"])
def test_impossible_block_temperature_is_ignored(own: object) -> None:
    """68 is a comfortable room in °F and an oven in °C."""
    week = {"monday": [{"from": time(7), "to": time(9), "data": {"temperature": own}}]}
    assert minutes_and_targets(week, datetime(2025, 1, 6, 8, tzinfo=BRUSSELS))[0][1] == 20


def test_schedule_joins_blocks_over_midnight() -> None:
    """The helper writes the end of the day as 24:00, which arrives as the largest time of a day."""
    week = {
        "monday": [{"from": time(20), "to": time.max}],
        "tuesday": [{"from": time(0), "to": time(1)}],
    }
    now = datetime(2025, 1, 6, 21, tzinfo=BRUSSELS)
    assert minutes_and_targets(week, now)[0][1] == 20
    assert minutes_and_targets(week, now)[1] == (4, 16)


def test_schedule_when_the_clock_changes() -> None:
    """A block at 7 stays at 7 on the wall: one hour less to wait in the night the clock goes forward."""
    week = {"sunday": [{"from": time(7), "to": time(9)}]}
    now = datetime(2025, 3, 30, 0, 30, tzinfo=BRUSSELS)
    assert minutes_and_targets(week, now)[1] == (5.5, 20)


def test_empty_schedule_means_economy() -> None:
    now = datetime(2025, 1, 6, 6, tzinfo=BRUSSELS)
    assert minutes_and_targets({}, now) == [(pytest.approx(-30), 16)]
