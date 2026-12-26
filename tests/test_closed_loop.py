"""The engine heating a simulated room that differs from its model."""

from __future__ import annotations

import copy
import functools
import json

import pytest

from custom_components.adaptive_heating.controller import Reason, Source
from custom_components.adaptive_heating.engine import Engine

from .closed_loop import DAY, new_engine, run
from .compare import HOUSES, scores
from .house import START, House

DAYS = 8


@functools.cache
def _after_five_days(use_model: bool, outdoor_mean: float) -> tuple[Engine, House]:
    engine, house = new_engine(), House(outdoor_mean=outdoor_mean)
    run(engine, house, 5, learn_model=use_model)
    return engine, house


def learned(use_model: bool = True, outdoor_mean: float = 4) -> tuple[Engine, House]:
    """A room that has been heated for five days, so the learning is done."""
    return copy.deepcopy(_after_five_days(use_model, outdoor_mean))


@pytest.mark.parametrize("use_model", [False, True], ids=["rules", "model"])
def test_ordinary_room_stays_comfortable(use_model: bool) -> None:
    engine = new_engine()
    result = run(engine, House(), DAYS, learn_model=use_model)
    s = scores(result, DAYS)
    assert s["cold"] < 0.15
    assert s["hot"] < 0.4
    assert -0.4 < s["start"] < 0.4
    assert (s["model"] > 0.3) == use_model


def test_model_overheats_less_with_a_strong_radiator() -> None:
    """This is what the model is for: a radiator that stays hot long after the burner stops."""
    hot = {}
    for use_model in (False, True):
        result = run(new_engine(), House(**HOUSES["strong radiator"]), DAYS, learn_model=use_model)
        hot[use_model] = scores(result, DAYS)["hot"]
    assert hot[True] < 0.6 * hot[False]


def test_undersized_radiator_is_not_given_up() -> None:
    """The room cannot get warm in time. It must keep trying, not learn to stay cold."""
    result = run(new_engine(), House(**HOUSES["weak radiator"]), DAYS)
    s = scores(result, DAYS)
    assert s["heating"] > 8
    assert s["cold"] < 3


@pytest.mark.parametrize("use_model", [False, True], ids=["rules", "model"])
def test_sensor_that_disappears(use_model: bool) -> None:
    """Off within ten minutes, off while it is away, and heating again afterwards."""
    gone = (START + 5.3 * DAY, START + 5.8 * DAY)

    def read(house: House) -> float | None:
        return None if gone[0] <= house.time < gone[1] else house.sensor

    engine, house = learned(use_model, outdoor_mean=-3)
    result = run(engine, house, 2, read=read, learn_model=use_model)
    away = [i for i, t in enumerate(result.time) if gone[0] + 600 <= t < gone[1]]
    assert not any(result.heat[i] for i in away)
    assert {result.reason[i] for i in away} == {Reason.NO_SENSOR}
    assert any(result.heat[i] for i in result.between(5.8, 7))


@pytest.mark.parametrize("use_model", [False, True], ids=["rules", "model"])
def test_sensor_that_gets_stuck_cold(use_model: bool) -> None:
    """The dangerous case: it keeps saying 17 while the room heats up. The burn must end."""
    stuck_from = START + 5.25 * DAY

    def read(house: House) -> float | None:
        return 17.0 if house.time >= stuck_from else house.sensor

    engine, house = learned(use_model)
    house.heater = 1.5
    result = run(engine, house, 2, read=read, learn_model=use_model)
    after = [i for i, t in enumerate(result.time) if t >= stuck_from + 6 * 3600]
    assert not any(result.heat[i] for i in after)
    assert result.reason[-1] == Reason.SENSOR_STUCK
    assert max(result.room[i] for i in result.between(5.25, 7)) < 26


@pytest.mark.parametrize(("max_burn", "heater"), [(60, 1.0), (90, 1.8)])
def test_sensor_that_is_stuck_with_a_short_longest_burn(max_burn: float, heater: float) -> None:
    """No single burn is long enough to notice it, so the burns are added up."""
    result = run(new_engine(max_burn=max_burn), House(heater=heater), 2, read=lambda _: 17.0, learn_model=False)
    assert result.reason[-1] == Reason.SENSOR_STUCK
    assert sum(result.heat) / 12 < 2.5
    assert max(result.room) < 25


def test_model_steers_again_soon_after_a_short_outage() -> None:
    engine, house = learned()
    for _ in range(20):
        house.step(False)
    result = run(engine, house, 0.25)
    assert Source.MODEL in result.source[:2]


def test_window_left_open() -> None:
    """The drop pauses the heating, and the model is not taught that the room leaks."""
    engine, house = learned()
    house.window_open = True
    result = run(engine, house, 1 / 48)
    assert Reason.SUDDEN_DROP in result.reason or not any(result.heat)
    house.window_open = False
    later = run(engine, house, 2)
    assert later.room[-1] > 16


def test_restart_continues_where_it_was() -> None:
    """Everything needed survives storage as JSON, and the model still steers afterwards."""
    engine, house = learned()
    restarted = new_engine()
    restarted.restore(json.loads(json.dumps(engine.as_dict())))
    assert restarted.as_dict() == engine.as_dict()
    after = run(restarted, house, 1)
    assert Source.MODEL in after.source
