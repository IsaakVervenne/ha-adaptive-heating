"""The integration in a real Home Assistant core: setup, switching, and every failure it must survive."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import numpy as np
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.adaptive_heating import coordinator
from custom_components.adaptive_heating.const import DOMAIN
from custom_components.adaptive_heating.coordinator import AdaptiveHeating, Problem
from custom_components.adaptive_heating.diagnostics import async_get_config_entry_diagnostics
from custom_components.adaptive_heating.model import PRIOR

ROOM = "sensor.room"
BACKUP = "sensor.backup"
BOILER = "input_boolean.boiler"
THERMOSTAT = "climate.my_room"
CONTROL = "switch.my_room_control_heating"
STATUS = "sensor.my_room_status"
CELSIUS = {"unit_of_measurement": "°C", "device_class": "temperature"}


@pytest.fixture(autouse=True)
async def _start(hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Monday morning at six, with a cold room and a boiler that is off."""
    monkeypatch.setattr(coordinator, "_STOP_WAIT", 0)  # the clock stands still in these tests
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2025-01-06 06:00:00+00:00")
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {"boiler": {}, "other": {}}})
    set_room(hass, 17.0)


def set_room(hass: HomeAssistant, value: float | str, entity_id: str = ROOM) -> None:
    hass.states.async_set(entity_id, str(value), CELSIUS)


async def pass_time(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int, room: Any = None) -> None:
    """Go on minute by minute. `room` is reported every minute; it wobbles, so that it does not look stuck."""
    for minute in range(minutes):
        freezer.tick(timedelta(minutes=1))
        if room is not None:
            set_room(hass, room if isinstance(room, str) else room + 0.1 * (minute // 10 % 2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)  # timers run in the background


async def set_up(
    hass: HomeAssistant, control: bool = True, options: dict | None = None, **data: Any
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title="My room", data={"room_sensor": ROOM, "heat_source": BOILER} | data, options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if control:
        await call(hass, "switch", "turn_on", CONTROL)
    return entry


async def call(hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: Any) -> None:
    await hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)
    await hass.async_block_till_done()


def state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


def fake_boiler(
    hass: HomeAssistant, entity_id: str = "switch.fake", follows: bool = True, now: str = "off"
) -> list[ServiceCall]:
    """A switch that can be made to ignore commands."""
    calls: list[ServiceCall] = []
    hass.states.async_set(entity_id, now)

    async def handle(service_call: ServiceCall) -> None:
        if entity_id not in service_call.data["entity_id"]:
            return
        calls.append(service_call)
        if follows:
            hass.states.async_set(entity_id, service_call.service.removeprefix("turn_"))

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("switch", service, handle)
    return calls


def fail_with(hass: HomeAssistant, error: BaseException, *services: str) -> list[ServiceCall]:
    """Let the services of a switch raise this."""
    calls: list[ServiceCall] = []

    async def fail(service_call: ServiceCall) -> None:
        calls.append(service_call)
        raise error

    for service in services:
        hass.services.async_register("switch", service, fail)
    return calls


async def set_up_burning(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> MockConfigEntry:
    """The switch is on because the room is cold."""
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    fake_boiler(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    await entry.runtime_data.async_set_control(True)
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, "switch.fake") == "on"
    return entry


def fake_thermostat(hass: HomeAssistant, now: str = "heat", **attributes: Any) -> list[tuple[str, Any]]:
    """`climate.wall`, which refuses a temperature outside its range like Home Assistant does."""
    calls: list[tuple[str, Any]] = []

    async def set_temperature(service_call: ServiceCall) -> None:
        value = service_call.data["temperature"]
        calls.append(("set_temperature", value))
        wall = hass.states.get("climate.wall")
        if not wall.attributes["min_temp"] <= value <= wall.attributes["max_temp"]:
            raise ServiceValidationError("out of range")
        hass.states.async_set("climate.wall", wall.state, {**wall.attributes, "temperature": value})

    async def set_hvac_mode(service_call: ServiceCall) -> None:
        calls.append(("set_hvac_mode", service_call.data["hvac_mode"]))
        wall = hass.states.get("climate.wall")
        hass.states.async_set("climate.wall", service_call.data["hvac_mode"], wall.attributes)

    hass.services.async_register("climate", "set_temperature", set_temperature)
    hass.services.async_register("climate", "set_hvac_mode", set_hvac_mode)
    hass.states.async_set("climate.wall", now, {"min_temp": 7, "max_temp": 35, "temperature": 7} | attributes)
    return calls


WALL = {"heat_source": "climate.wall", "on_value": 28.0}


# Observing and switching ------------------------------------------------------------------------------------------


async def test_observes_until_control_is_turned_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await set_up(hass, control=False)
    await pass_time(hass, freezer, 15, room=17.0)
    assert state(hass, "binary_sensor.my_room_heat_demand") == "on"
    assert state(hass, BOILER) == "off"
    await call(hass, "switch", "turn_on", CONTROL)
    assert state(hass, BOILER) == "on"
    await call(hass, "switch", "turn_off", CONTROL)
    assert state(hass, BOILER) == "off"


async def test_letting_go_while_observing_leaves_the_boiler_alone(hass: HomeAssistant) -> None:
    """Somebody else controls it then."""
    await call(hass, "input_boolean", "turn_on", BOILER)
    entry = await set_up(hass, control=False)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, BOILER) == "on"


async def test_heats_until_warm(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    assert state(hass, STATUS) == "too_cold"
    assert hass.states.get(THERMOSTAT).attributes["hvac_action"] == "heating"
    await pass_time(hass, freezer, 11, room=20.5)
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "warm_enough"


async def test_every_kind_of_heat_source(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A number gets its high and low setting."""
    knob = {"knob": {"min": 0, "max": 30, "initial": 5}}
    assert await async_setup_component(hass, "input_number", {"input_number": knob})
    await set_up(hass, heat_source="input_number.knob", on_value=28.0, off_value=8.0)
    await pass_time(hass, freezer, 11, room=17.0)
    assert float(state(hass, "input_number.knob")) == 28
    await pass_time(hass, freezer, 11, room=20.5)
    assert float(state(hass, "input_number.knob")) == 8


async def test_thermostat_as_heat_source(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """It is woken up first, then set high. `hvac_action` tells whether it really heats."""
    calls = []

    async def handle(service_call: ServiceCall) -> None:
        calls.append((service_call.service, service_call.data.get("temperature")))
        attributes = {"temperature": service_call.data.get("temperature", 5), "hvac_action": "idle"}
        hass.states.async_set("climate.wall", "heat", attributes)

    hass.states.async_set("climate.wall", "off", {"temperature": 5, "hvac_action": "off"})
    entry = await set_up(hass, control=False, heat_source="climate.wall", on_value=30.0, off_value=7.0)
    hass.services.async_register("climate", "set_hvac_mode", handle)
    hass.services.async_register("climate", "set_temperature", handle)
    await call(hass, "switch", "turn_on", CONTROL)
    await pass_time(hass, freezer, 11, room=17.0)
    assert calls[:2] == [("set_hvac_mode", None), ("set_temperature", 30)]
    assert entry.runtime_data.status.heating is False  # told to heat, but idle


# Failures ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["unavailable", "unknown", "nonsense", "200"])
async def test_room_sensor_fails(hass: HomeAssistant, freezer: FrozenDateTimeFactory, missing: str) -> None:
    await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    await pass_time(hass, freezer, 7, room=missing)
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "no_sensor"
    assert state(hass, "binary_sensor.my_room_problem") == "on"
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"


async def test_silent_room_sensor_counts_as_missing(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A dead battery leaves the last value standing."""
    await set_up(hass, options={"max_sensor_age": 30})
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    await pass_time(hass, freezer, 40)
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "no_sensor"


async def test_stuck_room_sensor(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """It keeps reporting, but always the same."""
    entry = await set_up(hass)
    for _ in range(140):
        set_room(hass, 17.0)
        await pass_time(hass, freezer, 1)
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "sensor_stuck"
    for _ in range(20):
        set_room(hass, 17.0)
        await pass_time(hass, freezer, 1)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"sensor_stuck_{entry.entry_id}")


async def test_backup_sensor_takes_over(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_room(hass, 20.5, BACKUP)
    await set_up(hass, backup_sensor=BACKUP)
    await pass_time(hass, freezer, 22, room=17.0)
    assert state(hass, BOILER) == "on"
    await pass_time(hass, freezer, 3, room="unavailable")
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "warm_enough"


async def test_heat_source_disappears_and_comes_back_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """It was on when it dropped out. On its return it is told to stop at once."""
    entry = await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    hass.states.async_set(BOILER, "unavailable")
    await pass_time(hass, freezer, 20, room=21.0)
    assert Problem.SOURCE_UNAVAILABLE in entry.runtime_data.problems
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"source_unavailable_{entry.entry_id}")
    hass.states.async_set(BOILER, "on")
    await hass.async_block_till_done()
    assert state(hass, BOILER) == "off"
    assert Problem.SOURCE_UNAVAILABLE not in entry.runtime_data.problems
    assert not ir.async_get(hass).async_get_issue(DOMAIN, f"source_unavailable_{entry.entry_id}")


async def test_heat_source_ignores_commands(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The command is repeated, and it is reported."""
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    heating: AdaptiveHeating = entry.runtime_data
    calls = fake_boiler(hass, follows=False)
    await heating.async_set_control(True)
    await pass_time(hass, freezer, 16, room=17.0)
    assert len(calls) >= 4
    assert Problem.SOURCE_NOT_FOLLOWING in heating.problems


@pytest.mark.parametrize("error", [HomeAssistantError("no connection"), OSError("no connection")], ids=repr)
async def test_heat_source_raises_errors(hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception) -> None:
    """The loop goes on."""
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    heating: AdaptiveHeating = entry.runtime_data
    hass.states.async_set("switch.fake", "off")
    fail_with(hass, error, "turn_on", "turn_off")
    await heating.async_set_control(True)
    await pass_time(hass, freezer, 20, room=17.0)
    assert heating.status.decision.heat
    assert Problem.SOURCE_NOT_FOLLOWING in heating.problems


async def test_keep_alive_repeats_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await set_up(hass, control=False, heat_source="switch.fake", options={"keep_alive": 5})
    calls = fake_boiler(hass)
    await entry.runtime_data.async_set_control(True)
    await pass_time(hass, freezer, 32, room=17.0)
    assert 4 <= len(calls) <= 6
    assert {c.service for c in calls} == {"turn_on"}


async def test_internal_error_ends_with_the_boiler_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"

    def broken(*_: Any) -> None:
        raise ZeroDivisionError

    with monkeypatch.context() as patch:
        patch.setattr(entry.runtime_data.engine, "decide", broken)
        await pass_time(hass, freezer, 1, room=17.0)
        assert state(hass, BOILER) == "off"
        assert Problem.INTERNAL_ERROR in entry.runtime_data.problems
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"


async def test_broken_forecast_falls_back_to_the_rules(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await set_up(hass)
    engine = entry.runtime_data.engine
    engine.params = PRIOR

    def broken(*_: Any) -> None:
        raise FloatingPointError

    monkeypatch.setattr(engine, "make_forecast", broken)
    await pass_time(hass, freezer, 11, room=17.0)
    assert engine.forecast is None
    assert state(hass, BOILER) == "on"
    assert state(hass, "sensor.my_room_decided_by") == "rules"


async def test_a_new_target_gets_a_new_plan_at_once(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A burn planned for the old target may not stay on the screen."""
    entry = await set_up(hass, control=False)
    engine = entry.runtime_data.engine
    start = int(utcnow().timestamp() // 300) - 288
    steps = np.arange(289)
    heat = (steps // 12 % 4 == 0).astype(float)
    engine.start_from_history(start, 19 + 0.5 * np.sin(steps / 24), np.full(289, 5.0), heat)
    engine.params, engine.max_model_error = PRIOR, 9.0
    await pass_time(hass, freezer, 6, room=19.0)
    assert engine.plan is not None
    assert state(hass, "sensor.my_room_next_burn") != "unknown"
    await call(hass, "climate", "set_temperature", THERMOSTAT, temperature=10)
    assert engine.planned_for([(0, 10.0)])
    assert state(hass, "sensor.my_room_next_burn") == "unknown"
    await call(hass, "switch", "turn_off", "switch.my_room_use_the_model")
    assert engine.plan is None


# Letting go ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("unload", [False, True])
async def test_letting_go_of_a_device_that_reports_late(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, unload: bool
) -> None:
    """The on command was given, the device still says off. It must be told to stop all the same."""
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    calls = fake_boiler(hass, follows=False)
    await pass_time(hass, freezer, 11, room=17.0)
    await entry.runtime_data.async_set_control(True)
    assert [c.service for c in calls] == ["turn_on"]
    if unload:
        await hass.config_entries.async_unload(entry.entry_id)
        assert calls[-1].service == "turn_off"
        return
    await entry.runtime_data.async_set_control(False)
    assert calls[-1].service == "turn_off"
    hass.states.async_set("switch.fake", "on")  # the late report of the first command
    given = len(calls)
    await pass_time(hass, freezer, 3, room=17.0)
    assert len(calls) > given
    assert {c.service for c in calls[given:]} == {"turn_off"}
    hass.states.async_set("switch.fake", "off")
    await pass_time(hass, freezer, 6, room=17.0)
    hass.states.async_set("switch.fake", "on")  # from now on it belongs to somebody else
    given = len(calls)
    await pass_time(hass, freezer, 3, room=17.0)
    assert len(calls) == given


@pytest.mark.parametrize("error", [HomeAssistantError("no connection"), OSError("no connection")], ids=repr)
async def test_off_is_repeated_when_letting_go_fails(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    heating: AdaptiveHeating = entry.runtime_data
    fake_boiler(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    await heating.async_set_control(True)
    assert state(hass, "switch.fake") == "on"
    tries = fail_with(hass, error, "turn_off")
    await heating.async_set_control(False)
    assert not heating.control
    await pass_time(hass, freezer, 6, room=17.0)
    assert len(tries) >= 5
    assert Problem.SOURCE_NOT_FOLLOWING in heating.problems
    fake_boiler(hass, now="on")
    await pass_time(hass, freezer, 2, room=17.0)
    assert state(hass, "switch.fake") == "off"


async def test_unloading_while_the_device_refuses_leaves_a_warning(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await set_up(hass, control=False, heat_source="switch.fake")
    fake_boiler(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    await entry.runtime_data.async_set_control(True)
    calls = fake_boiler(hass, follows=False, now="on")
    await hass.config_entries.async_unload(entry.entry_id)
    assert len(calls) == 3
    issue = f"left_on_{entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, issue)


@pytest.mark.parametrize("error", [HomeAssistantError("no connection"), OSError("no connection")], ids=repr)
async def test_unloading_while_off_raises(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    entry = await set_up_burning(hass, freezer)
    tries = fail_with(hass, error, "turn_off")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert len(tries) == 3
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"left_on_{entry.entry_id}")


@pytest.mark.parametrize("error", [HomeAssistantError("no connection"), OSError("no connection")], ids=repr)
async def test_off_raises_in_a_hot_room(hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception) -> None:
    """The status stays true, it is reported, and no command for on follows until the switch has been off."""
    entry = await set_up_burning(hass, freezer)
    tries = fail_with(hass, error, "turn_off")
    await pass_time(hass, freezer, 25, room=26.0)
    assert len(tries) >= 20
    assert state(hass, STATUS) == "room_too_hot"
    assert state(hass, "binary_sensor.my_room_problem") == "on"
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"source_not_following_{entry.entry_id}")
    ons = fail_with(hass, error, "turn_on")
    given = len(tries)
    await pass_time(hass, freezer, 15, room=17.0)
    assert entry.runtime_data.status.decision.heat
    assert len(tries) > given
    assert not ons
    fake_boiler(hass, now="on")
    await pass_time(hass, freezer, 1, room=17.0)
    assert state(hass, "switch.fake") == "off"
    await pass_time(hass, freezer, 15, room=17.0)
    assert state(hass, "switch.fake") == "on"


async def test_internal_error_while_off_raises_is_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await set_up_burning(hass, freezer)
    fail_with(hass, OSError("no connection"), "turn_off")
    monkeypatch.setattr(entry.runtime_data.engine, "decide", lambda *_: 1 / 0)
    await pass_time(hass, freezer, 1, room=17.0)
    assert set(entry.runtime_data.problems) == {Problem.INTERNAL_ERROR, Problem.SOURCE_NOT_FOLLOWING}


async def test_starting_while_off_raises(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The entry loads, so that the loop can go on trying and the problem is visible."""
    entry = await set_up_burning(hass, freezer)
    await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_set("switch.fake", "on")
    set_room(hass, 26.0)
    tries = fail_with(hass, OSError("no connection"), "turn_off")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await pass_time(hass, freezer, 5, room=26.0)
    assert len(tries) >= 5
    assert Problem.SOURCE_NOT_FOLLOWING in entry.runtime_data.problems


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_a_failed_start_leaves_no_loop_and_no_heat(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    entry = await set_up_burning(hass, freezer)
    await hass.config_entries.async_unload(entry.entry_id)
    calls = fake_boiler(hass, now="on")

    async def broken(_: AdaptiveHeating) -> None:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(AdaptiveHeating, "async_run", broken)
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert state(hass, "switch.fake") == "off"
    given = len(calls)
    await pass_time(hass, freezer, 15, room=17.0)
    assert len(calls) == given


async def test_a_start_that_cannot_read_the_storage_keeps_it(
    hass: HomeAssistant, hass_storage: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await set_up(hass)
    await hass.config_entries.async_unload(entry.entry_id)

    async def broken(_: Any) -> None:
        raise OSError("disk")

    with monkeypatch.context() as patch:
        patch.setattr(coordinator.Store, "async_load", broken)
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["control"] is True


async def test_cancelling_is_not_a_refused_command(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await set_up_burning(hass, freezer)
    fail_with(hass, asyncio.CancelledError(), "turn_off")
    with pytest.raises(asyncio.CancelledError):
        await entry.runtime_data.async_set_control(False)
    fake_boiler(hass, now="on")


# Settings that the heat source refuses ------------------------------------------------------------------------------


@pytest.mark.parametrize("fahrenheit", [False, True])
@pytest.mark.parametrize(("off", "possible"), [(5.0, False), (7.0, True)])
async def test_real_thermostat_with_a_minimum(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, off: float, possible: bool, fahrenheit: bool
) -> None:
    """An existing entry can have 5 as its setting for off, while the thermostat starts at 7 and stands at on."""
    if fahrenheit:
        hass.config.units = US_CUSTOMARY_SYSTEM
    high = 82 if fahrenheit else 28
    assert await async_setup_component(hass, "homeassistant", {})
    cold = 62 if fahrenheit else 17  # this thermostat takes the number of its sensor as it is
    set_room(hass, cold, "sensor.wall")
    wall = {"platform": "generic_thermostat", "name": "Wall", "heater": "input_boolean.other"}
    wall |= {"target_sensor": "sensor.wall", "initial_hvac_mode": "heat", "target_temp": high}
    assert await async_setup_component(hass, "climate", {"climate": wall})
    await hass.async_block_till_done()
    set_room(hass, cold - 1, "sensor.wall")
    await hass.async_block_till_done()
    assert state(hass, "input_boolean.other") == "on"

    entry = await set_up(hass, **WALL, off_value=off)
    await pass_time(hass, freezer, 20, room=17.0)
    heating: AdaptiveHeating = entry.runtime_data
    assert heating.status.decision.heat
    assert state(hass, "input_boolean.other") == ("on" if possible else "off")
    assert hass.states.get("climate.wall").attributes["temperature"] == (high if possible else 45 if fahrenheit else 7)
    assert set(heating.problems) == (set() if possible else {Problem.SETTING_OUT_OF_RANGE})
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"setting_out_of_range_{entry.entry_id}")
    assert (issue is None) == possible

    await pass_time(hass, freezer, 5, room=26.0)
    assert state(hass, "input_boolean.other") == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, f"left_on_{entry.entry_id}")


async def test_number_with_a_minimum(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    knob = {"knob": {"min": 7, "max": 30, "initial": 28}}
    assert await async_setup_component(hass, "input_number", {"input_number": knob})
    entry = await set_up(hass, heat_source="input_number.knob", on_value=28.0, off_value=5.0)
    await pass_time(hass, freezer, 15, room=17.0)
    assert float(state(hass, "input_number.knob")) == 7
    assert set(entry.runtime_data.problems) == {Problem.SETTING_OUT_OF_RANGE}


async def test_the_range_changes_during_a_burn(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await set_up(hass, control=False, **WALL, off_value=8.0)
    fake_thermostat(hass)
    await entry.runtime_data.async_set_control(True)
    await pass_time(hass, freezer, 11, room=17.0)
    wall = hass.states.get("climate.wall")
    assert wall.attributes["temperature"] == 28
    calls = fake_thermostat(hass, **{**wall.attributes, "min_temp": 10})
    await pass_time(hass, freezer, 15, room=17.0)
    assert calls == [("set_temperature", 10)]
    assert set(entry.runtime_data.problems) == {Problem.SETTING_OUT_OF_RANGE}
    fake_thermostat(hass, temperature=10)
    await pass_time(hass, freezer, 15, room=17.0)
    assert hass.states.get("climate.wall").attributes["temperature"] == 28
    assert not entry.runtime_data.problems


async def test_a_thermostat_that_was_unavailable_is_checked_when_it_returns(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set("climate.wall", "unavailable")
    entry = await set_up(hass, control=False, **WALL, off_value=5.0)
    await entry.runtime_data.async_set_control(True)
    assert Problem.SETTING_OUT_OF_RANGE not in entry.runtime_data.problems
    calls = fake_thermostat(hass, temperature=28)
    await pass_time(hass, freezer, 15, room=17.0)
    assert calls == [("set_temperature", 7)]
    assert Problem.SETTING_OUT_OF_RANGE in entry.runtime_data.problems


@pytest.mark.parametrize("modes", [["heat", "off"], ["heat"]])
async def test_off_is_refused_for_an_unknown_reason(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, modes: list[str]
) -> None:
    """The shown range allows it. The mode off is the way out; without one it is repeated, and never turned on again."""
    entry = await set_up(hass, control=False, **WALL, off_value=8.0)
    fake_thermostat(hass, hvac_modes=modes)
    await entry.runtime_data.async_set_control(True)
    await pass_time(hass, freezer, 11, room=17.0)
    calls = []

    async def refuse(service_call: ServiceCall) -> None:
        calls.append(service_call.data["temperature"])
        raise ServiceValidationError("not now")

    hass.services.async_register("climate", "set_temperature", refuse)
    await pass_time(hass, freezer, 11, room=26.0)
    assert state(hass, "climate.wall") == ("off" if "off" in modes else "heat")
    assert (Problem.SOURCE_NOT_FOLLOWING in entry.runtime_data.problems) == ("off" not in modes)
    if "off" not in modes:
        await pass_time(hass, freezer, 11, room=17.0)
    assert set(calls) == {8}


# Settings between on and off, and clocks that jump --------------------------------------------------------------------


async def test_a_thermostat_in_between_is_turned_down(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """It stands at 17.5, which is nearer to off than to on, and it heats. In a hot room that must stop."""

    async def handle(service_call: ServiceCall) -> None:
        hass.states.async_set(
            "climate.wall", "heat", {"temperature": service_call.data["temperature"], "hvac_action": "idle"}
        )

    hass.states.async_set("climate.wall", "heat", {"temperature": 17.5, "hvac_action": "heating"})
    await set_up(hass, control=False, heat_source="climate.wall", on_value=28.0, off_value=8.0)
    hass.services.async_register("climate", "set_temperature", handle)
    set_room(hass, 26.0)
    await call(hass, "switch", "turn_on", CONTROL)
    await pass_time(hass, freezer, 1, room=26.0)
    assert hass.states.get("climate.wall").attributes["temperature"] == 8


async def test_a_thermostat_that_never_tells_its_setting(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The minimum times still hold, and it is reported."""
    asked = []

    async def handle(service_call: ServiceCall) -> None:
        asked.append(service_call.data["temperature"])

    hass.states.async_set("climate.wall", "heat", {"temperature": None})
    entry = await set_up(hass, control=False, heat_source="climate.wall", on_value=28.0, off_value=8.0)
    hass.services.async_register("climate", "set_temperature", handle)
    await call(hass, "switch", "turn_on", CONTROL)
    await pass_time(hass, freezer, 30, room=17.0)
    assert set(asked) == {28}
    assert Problem.SOURCE_NOT_FOLLOWING in entry.runtime_data.problems


async def test_clock_goes_back_while_the_sensor_dies(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The last report then lies in the future and would stay fresh for hours."""
    entry = await set_up(hass, options={"max_sensor_age": 30})
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    freezer.tick(timedelta(hours=-3))
    for _ in range(45):  # called directly: the timers of the test loop would wait for the old time
        freezer.tick(timedelta(minutes=1))
        await entry.runtime_data.async_run()
    assert (state(hass, BOILER), state(hass, STATUS)) == ("off", "no_sensor")


async def test_other_room_that_cannot_be_guarded_is_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_room(hass, 21, "sensor.bedroom")
    entry = await set_up(hass, limit_sensors=["sensor.bedroom"], options={"max_sensor_age": 30})
    assert not entry.runtime_data.problems
    await pass_time(hass, freezer, 35, room=17.0)
    assert Problem.OTHER_ROOM_UNKNOWN in entry.runtime_data.problems


# Stopping and restarting ------------------------------------------------------------------------------------------


async def test_unloading_turns_the_boiler_off(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert state(hass, BOILER) == "off"
    await pass_time(hass, freezer, 15, room=17.0)
    assert state(hass, BOILER) == "off"


async def test_stopping_home_assistant_turns_the_boiler_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    boiler_at_stop_event = []
    hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, lambda _: boiler_at_stop_event.append(state(hass, BOILER)))
    await hass.async_stop(force=True)
    assert boiler_at_stop_event == ["off"]  # other integrations disconnect on that event


async def test_restart_keeps_choices_and_the_burn_clock(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await set_up(hass)
    await call(hass, "climate", "set_temperature", THERMOSTAT, temperature=22)
    await pass_time(hass, freezer, 30, room=17.0)
    learned = len(entry.runtime_data.engine.log)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, CONTROL) == "on"
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 22
    assert len(entry.runtime_data.engine.log) >= learned
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"


async def test_restart_with_the_sensor_gone_stops_a_burn_left_on(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict[str, Any]
) -> None:
    """After a crash the boiler is still on and nothing is known about the room."""
    entry = await set_up(hass)
    await pass_time(hass, freezer, 11, room=17.0)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await call(hass, "input_boolean", "turn_on", BOILER)
    hass.states.async_remove(ROOM)
    freezer.tick(timedelta(minutes=30))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, CONTROL) == "on"
    assert state(hass, BOILER) == "off"
    assert state(hass, STATUS) == "no_sensor"


async def test_unreadable_storage_starts_again(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict[str, Any]
) -> None:
    """What was learned is lost, what the user chose is kept."""
    entry = await set_up(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["engine"] = {"log": "garbage"}
    entry.runtime_data = None
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.engine.log) == 1
    assert state(hass, CONTROL) == "on"


async def test_removing_deletes_what_was_learned(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    entry = await set_up(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    assert f"{DOMAIN}.{entry.entry_id}" in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


# What is wanted ---------------------------------------------------------------------------------------------------


@pytest.fixture
def expected_lingering_timers(request: pytest.FixtureRequest) -> bool:
    """The schedule helper keeps a timer that the test tooling would complain about."""
    return "schedule" in request.node.name


async def set_up_week(hass: HomeAssistant) -> None:
    day = [{"from": "07:00:00", "to": "09:00:00"}, {"from": "17:00:00", "to": "22:00:00", "data": {"temperature": 21}}]
    assert await async_setup_component(hass, "schedule", {"schedule": {"week": {"name": "Week", "monday": day}}})


async def test_schedule_and_manual_target(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await set_up_week(hass)
    entry = await set_up(hass, control=False, schedule="schedule.week")
    status = entry.runtime_data.status
    assert [target for _, target in status.targets[:5]] == [17, 20, 17, 21, 17]
    assert status.targets[1][0] == pytest.approx(60, abs=1)
    await call(hass, "climate", "set_temperature", THERMOSTAT, temperature=18.5)
    assert hass.states.get(THERMOSTAT).attributes["preset_mode"] == "manual"
    await pass_time(hass, freezer, 58, room=18.5)
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 18.5
    await pass_time(hass, freezer, 3, room=18.5)
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 20
    assert hass.states.get(THERMOSTAT).attributes["preset_mode"] == "schedule"


async def test_schedule_that_disappears(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The last known week goes on, and it is reported."""
    await set_up_week(hass)
    entry = await set_up(hass, control=False, schedule="schedule.week")
    hass.services.async_remove("schedule", "get_schedule")
    await pass_time(hass, freezer, 65, room=18.0)
    assert Problem.SCHEDULE_UNAVAILABLE in entry.runtime_data.problems
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 20


async def test_nobody_home(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    hass.states.async_set("person.one", "not_home")
    hass.states.async_set("person.two", "home")
    await set_up(hass, control=False, presence=["person.one", "person.two"])
    await call(hass, "climate", "set_temperature", THERMOSTAT, temperature=22)
    hass.states.async_set("person.two", "work")
    await pass_time(hass, freezer, 15, room=18.0)
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 22
    await pass_time(hass, freezer, 10, room=18.0)
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 15
    hass.states.async_set("person.two", "unavailable")  # better warm than wrongly cold
    await hass.async_block_till_done()
    assert hass.states.get(THERMOSTAT).attributes["temperature"] == 20


async def test_window_other_room_and_off(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    hass.states.async_set("binary_sensor.window", "off")
    set_room(hass, 21, "sensor.bedroom")
    await set_up(hass, windows=["binary_sensor.window"], limit_sensors=["sensor.bedroom"])
    await pass_time(hass, freezer, 11, room=17.0)
    assert state(hass, BOILER) == "on"
    hass.states.async_set("binary_sensor.window", "on")
    await hass.async_block_till_done()
    assert (state(hass, BOILER), state(hass, STATUS)) == ("off", "window_open")
    hass.states.async_set("binary_sensor.window", "off")
    set_room(hass, 24, "sensor.bedroom")
    await pass_time(hass, freezer, 11, room=17.0)
    assert (state(hass, BOILER), state(hass, STATUS)) == ("off", "other_room_too_hot")
    await call(hass, "climate", "turn_off", THERMOSTAT)
    assert state(hass, STATUS) == "switched_off"


async def test_fahrenheit(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    hass.states.async_set(ROOM, "62.6", {"unit_of_measurement": "°F"})
    entry = await set_up(hass, control=False)
    assert entry.runtime_data.status.room == pytest.approx(17)


async def test_diagnostics_hold_nothing_private(hass: HomeAssistant) -> None:
    entry = await set_up(hass, control=False)
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    for private in (ROOM, BOILER, "My room", str(hass.config.latitude), "17.0"):
        assert private not in text.replace("'eco': 17.0", "")
