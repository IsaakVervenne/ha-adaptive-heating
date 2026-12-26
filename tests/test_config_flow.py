"""Setup, reconfigure and options in the UI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_heating import controller, coordinator
from custom_components.adaptive_heating.config_flow import ADVANCED, SETTINGS
from custom_components.adaptive_heating.const import DEFAULTS, DOMAIN

BASIC = {"room_sensor": "sensor.room", "heat_source": "input_boolean.boiler"}


@pytest.fixture(autouse=True)
async def _boiler(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {"boiler": {}}})


async def start(hass: HomeAssistant) -> dict:
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def test_switch_needs_one_step(hass: HomeAssistant) -> None:
    form = await start(hass)
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {"name": "Study", **BASIC})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Study"
    assert result["data"] == BASIC


async def test_thermostat_needs_its_settings(hass: HomeAssistant) -> None:
    form = await start(hass)
    data = {"name": "Study", "room_sensor": "sensor.room", "heat_source": "climate.wall"}
    values = await hass.config_entries.flow.async_configure(form["flow_id"], data)
    assert values["step_id"] == "values"
    wrong = await hass.config_entries.flow.async_configure(form["flow_id"], {"on_value": 8, "off_value": 25})
    assert wrong["errors"] == {"base": "on_not_above_off"}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {"on_value": 25, "off_value": 8})
    assert result["data"] == {
        "room_sensor": "sensor.room",
        "heat_source": "climate.wall",
        "on_value": 25,
        "off_value": 8,
    }


async def test_one_controller_per_heat_source(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, data=BASIC).add_to_hass(hass)
    form = await start(hass)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {"name": "Again", **BASIC})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_mistakes_are_explained(hass: HomeAssistant) -> None:
    own = er.async_get(hass).async_get_or_create("climate", DOMAIN, "x", suggested_object_id="own")
    form = await start(hass)
    data = {"name": "Loop", "room_sensor": "sensor.room", "heat_source": own.entity_id}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], data)
    assert result["errors"] == {"heat_source": "own_entity"}
    data = {"name": "Twice", **BASIC, "backup_sensor": "sensor.room"}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], data)
    assert result["errors"] == {"backup_sensor": "same_sensor"}


async def test_reconfigure_replaces_the_entities(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={**BASIC, "schedule": "schedule.week"})
    entry.add_to_hass(hass)
    form = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {**BASIC, "room_sensor": "sensor.new"})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**BASIC, "room_sensor": "sensor.new"}


async def test_options(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=BASIC)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    simple = {key: DEFAULTS[key] for key in SETTINGS}
    advanced = {key: DEFAULTS[key] for key in ADVANCED}
    wrong = await hass.config_entries.options.async_configure(
        form["flow_id"], {**simple, "eco": 21, "advanced": advanced}
    )
    assert wrong["errors"] == {"base": "comfort_not_highest"}
    wrong = await hass.config_entries.options.async_configure(
        form["flow_id"], {**simple, "comfort": 22, "advanced": {**advanced, "max_room": 21}}
    )
    assert wrong["errors"] == {"base": "max_room_too_low"}
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {**simple, "comfort": 21, "advanced": advanced}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.options["comfort"] == 21


async def test_options_refuse_impossible_numbers(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=BASIC)
    entry.add_to_hass(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    everything = {key: DEFAULTS[key] for key in SETTINGS}
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            form["flow_id"], {**everything, "comfort": 90, "advanced": {key: DEFAULTS[key] for key in ADVANCED}}
        )


def _keys(value: object, path: str = "") -> set[str]:
    if not isinstance(value, dict):
        return {path}
    return {key for name, inner in value.items() for key in _keys(inner, f"{path}/{name}")}


def test_translations_are_complete() -> None:
    """Dutch has what English has, and everything the code can say has words."""
    folder = Path(coordinator.__file__).parent / "translations"
    english, dutch = (json.loads((folder / f"{language}.json").read_text("utf-8")) for language in ("en", "nl"))
    assert _keys(english) == _keys(dutch)
    assert set(english["issues"]) == set(coordinator.Problem)
    assert set(english["entity"]["sensor"]["status"]["state"]) == set(controller.Reason)
    assert set(english["entity"]["sensor"]["decided_by"]["state"]) == set(controller.Source)
    options = english["options"]["step"]["init"]
    assert set(options["data"]) == set(SETTINGS)
    assert set(options["sections"]["advanced"]["data"]) == set(ADVANCED)
