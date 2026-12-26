"""Safety first, then the plan or the rules, then the minimum times."""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.adaptive_heating.controller import (
    Controller,
    ControllerState,
    Decision,
    Inputs,
    Reason,
    Settings,
    Source,
)
from custom_components.adaptive_heating.planner import Plan
from custom_components.adaptive_heating.rules import Learned

NOW = 1_000_000.0
COLD = Inputs(now=NOW, room=17.0, targets=[(0, 20.0)], heating=False, since_minutes=60)
ON = replace(COLD, heating=True)
BURN = Plan(heat_now=True, start=0, length=60, lowest=18, highest=20)
WAIT = Plan(heat_now=False, start=30, length=60, lowest=18, highest=20)


def decide(inputs: Inputs, controller: Controller | None = None, **settings: float) -> Decision:
    return (controller or Controller()).decide(inputs, Settings(**settings), Learned())


def test_heats_a_cold_room() -> None:
    assert decide(COLD) == Decision(True, Reason.TOO_COLD, Source.RULES)


@pytest.mark.parametrize("plan", [None, BURN])
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"enabled": False}, Reason.SWITCHED_OFF),
        ({"room": 25.0}, Reason.ROOM_TOO_HOT),
        ({"window_open": True}, Reason.WINDOW_OPEN),
        ({"other_room_too_hot": True}, Reason.OTHER_ROOM_TOO_HOT),
        ({"since_minutes": 360}, Reason.LONGEST_BURN),
    ],
)
def test_safety_beats_everything(plan: Plan | None, change: dict, reason: Reason) -> None:
    """Also a plan that wants to heat, and also within the shortest burn."""
    since = change.get("since_minutes", 1)
    assert decide(replace(ON, plan=plan, **change | {"since_minutes": since})) == Decision(False, reason, Source.SAFETY)


def test_missing_sensor_gets_a_short_grace_and_then_goes_off() -> None:
    controller = Controller()
    assert decide(ON, controller).heat
    gone = replace(ON, room=None)
    assert decide(replace(gone, now=NOW + 240), controller) == Decision(True, Reason.SENSOR_WAIT, Source.SAFETY)
    assert decide(replace(gone, now=NOW + 300), controller) == Decision(False, Reason.NO_SENSOR, Source.SAFETY)
    assert decide(replace(ON, now=NOW + 360), controller).heat


def test_missing_sensor_never_starts_a_burn() -> None:
    assert not decide(replace(COLD, room=None)).heat


def test_sensor_gone_since_before_a_restart_goes_off_at_once() -> None:
    controller = Controller(ControllerState(room_seen=NOW - 3600))
    assert decide(replace(ON, room=None), controller).reason is Reason.NO_SENSOR


def test_stuck_sensor_goes_off_and_stays_off_until_it_moves() -> None:
    controller = Controller()
    for minute in range(0, 121, 5):
        decision = decide(replace(ON, now=NOW + minute * 60, since_minutes=minute), controller)
    assert decision == Decision(False, Reason.SENSOR_STUCK, Source.SAFETY)
    later = replace(COLD, now=NOW + 4 * 3600)
    assert decide(later, controller).reason is Reason.SENSOR_STUCK
    assert decide(replace(later, room=16.9), controller).heat


def test_stuck_sensor_is_found_over_several_short_burns() -> None:
    """With a longest burn of an hour, no single burn is long enough to notice it."""
    controller, heating, since = Controller(), True, 0
    for minute in range(400):
        inputs = replace(COLD, now=NOW + minute * 60, heating=heating, since_minutes=minute - since)
        decision = decide(inputs, controller, max_burn=60)
        if decision.heat != heating:
            heating, since = decision.heat, minute
    assert decision.reason is Reason.SENSOR_STUCK
    assert controller.state.heated <= 125


def test_grace_period_when_the_clock_goes_back() -> None:
    controller = Controller()
    decide(ON, controller)
    gone = replace(ON, room=None)
    assert decide(replace(gone, now=NOW - 10_000), controller).reason is Reason.SENSOR_WAIT
    assert decide(replace(gone, now=NOW - 9_600), controller).reason is Reason.NO_SENSOR


def test_steady_room_without_heating_is_not_stuck() -> None:
    controller = Controller()
    steady = replace(COLD, room=20.0, since_minutes=600)
    for hour in range(8):
        decision = decide(replace(steady, now=NOW + hour * 3600), controller)
    assert decision.reason is Reason.WARM_ENOUGH


def test_longest_burn_is_followed_by_a_rest() -> None:
    controller = Controller()
    assert not decide(replace(ON, since_minutes=360), controller).heat
    assert not decide(replace(COLD, since_minutes=29), controller).heat
    assert decide(replace(COLD, since_minutes=30), controller).heat


def test_frost_floor_heats_with_a_window_open_but_not_without_a_sensor() -> None:
    freezing = replace(COLD, room=6.0, window_open=True)
    assert decide(freezing) == Decision(True, Reason.FLOOR, Source.SAFETY)
    assert not decide(replace(freezing, enabled=False)).heat
    assert decide(replace(freezing, other_room_too_hot=True)).reason is Reason.OTHER_ROOM_TOO_HOT


def test_sudden_drop_waits_but_not_in_a_really_cold_room() -> None:
    dropped = replace(COLD, room=19.0, sudden_drop=True)
    assert decide(dropped).reason is Reason.SUDDEN_DROP
    assert decide(replace(dropped, room=17.0)).heat


def test_shortest_burn_and_pause() -> None:
    assert decide(replace(ON, room=20.5, since_minutes=5)).reason is Reason.MIN_ON
    assert not decide(replace(ON, room=21.5, since_minutes=5)).heat  # far too warm: stop anyway
    assert decide(replace(COLD, since_minutes=5)).reason is Reason.MIN_OFF


def test_plan_is_followed() -> None:
    mild = replace(COLD, room=19.8)
    assert decide(replace(mild, plan=BURN)) == Decision(True, Reason.PLANNED_BURN, Source.MODEL)
    assert decide(replace(mild, plan=WAIT)) == Decision(False, Reason.PLANNED_LATER, Source.MODEL)


def test_rules_overrule_a_plan_that_lets_the_room_get_too_cold_or_warm() -> None:
    assert decide(replace(COLD, room=19.3, plan=WAIT)) == Decision(True, Reason.TOO_COLD, Source.RULES)
    assert decide(replace(COLD, room=20.4, plan=BURN)) == Decision(False, Reason.WARM_ENOUGH, Source.RULES)


def test_rules_preheat_in_time_and_stop_early() -> None:
    """2 K at 1.5 K/h plus the dead time is 95 minutes."""
    evening = replace(COLD, room=18.0)
    assert not decide(replace(evening, targets=[(0, 16.0), (100, 20.0)])).heat
    controller = Controller()
    assert decide(replace(evening, targets=[(0, 16.0), (90, 20.0)]), controller).reason is Reason.PREHEATING
    almost = replace(ON, room=19.75, charge=1.0, targets=[(0, 16.0), (20, 20.0)])
    assert not decide(almost, controller).heat


def test_rules_count_the_heat_left_in_the_radiator() -> None:
    """Shortly after a burn the room still warms up: no new burn for a small shortage."""
    after = replace(COLD, room=19.6, charge=0.9)
    assert not decide(after).heat
    assert decide(replace(after, charge=0.0)).heat
