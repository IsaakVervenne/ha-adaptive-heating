"""Setup and options in the UI. All temperatures here are in °C."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_NAME, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_AWAY,
    CONF_AWAY_DELAY,
    CONF_BACKUP_SENSOR,
    CONF_COMFORT,
    CONF_ECO,
    CONF_HEAT_SOURCE,
    CONF_KEEP_ALIVE,
    CONF_LIMIT_SENSORS,
    CONF_LIMIT_TEMPERATURE,
    CONF_MAX_BURN,
    CONF_MAX_MODEL_ERROR,
    CONF_MAX_PREHEAT,
    CONF_MAX_ROOM,
    CONF_MAX_SENSOR_AGE,
    CONF_MIN_OFF,
    CONF_MIN_ON,
    CONF_OFF_VALUE,
    CONF_ON_VALUE,
    CONF_OUTDOOR,
    CONF_OVERSHOOT,
    CONF_PRESENCE,
    CONF_ROOM_SENSOR,
    CONF_SCHEDULE,
    CONF_TOLERANCE,
    CONF_WINDOWS,
    DEFAULTS,
    DOMAIN,
    MAX_TARGET,
    MIN_TARGET,
    SWITCH_DOMAINS,
    VALUE_DOMAINS,
)
from .heat_source import HeatSource

_ADVANCED = "advanced"


def _entity(domain: str | list[str], device_class: str | list[str] | None = None, multiple: bool = False):
    config = EntitySelectorConfig(domain=domain, multiple=multiple)
    if device_class:
        config["device_class"] = device_class
    return EntitySelector(config)


def _number(low: float, high: float, step: float, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(min=low, max=high, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX)
    )


_TEMPERATURE = _entity("sensor", "temperature")
_TARGET = _number(MIN_TARGET, MAX_TARGET, 0.5, "°C")

ENTITIES = vol.Schema(
    {
        vol.Required(CONF_ROOM_SENSOR): _TEMPERATURE,
        vol.Required(CONF_HEAT_SOURCE): _entity([*SWITCH_DOMAINS, *VALUE_DOMAINS]),
        vol.Optional(CONF_OUTDOOR): EntitySelector(
            EntitySelectorConfig(filter=[{"domain": "weather"}, {"domain": "sensor", "device_class": "temperature"}])
        ),
        vol.Optional(CONF_SCHEDULE): _entity("schedule"),
        vol.Optional(CONF_PRESENCE): _entity(
            ["person", "device_tracker", "binary_sensor", "input_boolean", "group"], multiple=True
        ),
        vol.Optional(CONF_WINDOWS): _entity("binary_sensor", ["window", "door", "opening"], multiple=True),
        vol.Optional(CONF_BACKUP_SENSOR): _TEMPERATURE,
        vol.Optional(CONF_LIMIT_SENSORS): _entity("sensor", "temperature", multiple=True),
    }
)

ONCE = vol.Schema({vol.Required(CONF_NAME): TextSelector()}).extend(ENTITIES.schema)

SETTINGS = {
    CONF_COMFORT: _TARGET,
    CONF_ECO: _TARGET,
    CONF_AWAY: _TARGET,
    CONF_TOLERANCE: _number(0.1, 1.5, 0.1, "K"),
    CONF_OVERSHOOT: _number(0.1, 1.5, 0.1, "K"),
    CONF_MAX_PREHEAT: _number(0, 330, 5, "min"),
}
ADVANCED = {
    CONF_MAX_ROOM: _number(18, 30, 0.5, "°C"),
    CONF_LIMIT_TEMPERATURE: _number(18, 30, 0.5, "°C"),
    CONF_MAX_SENSOR_AGE: _number(10, 1440, 5, "min"),
    CONF_AWAY_DELAY: _number(0, 240, 5, "min"),
    CONF_MIN_ON: _number(0, 60, 5, "min"),
    CONF_MIN_OFF: _number(0, 60, 5, "min"),
    CONF_MAX_BURN: _number(60, 1440, 30, "min"),
    CONF_KEEP_ALIVE: _number(0, 120, 1, "min"),
    CONF_MAX_MODEL_ERROR: _number(0.1, 1, 0.05, "K"),
}


def _check_entities(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    registered = er.async_get(hass).async_get(data[CONF_HEAT_SOURCE])
    if registered and registered.platform == DOMAIN:
        return {CONF_HEAT_SOURCE: "own_entity"}
    if data.get(CONF_BACKUP_SENSOR) == data[CONF_ROOM_SENSOR]:
        return {CONF_BACKUP_SENSOR: "same_sensor"}
    return {}


def _values_schema(heat_source: str) -> vol.Schema:
    """What "on" and "off" mean: temperatures for a thermostat, anything for a number."""
    if split_entity_id(heat_source)[0] == "climate":
        field = _number(5, 35, 0.5, "°C")
    else:
        field = NumberSelector(NumberSelectorConfig(step="any", mode=NumberSelectorMode.BOX))
    return vol.Schema({vol.Required(CONF_ON_VALUE): field, vol.Required(CONF_OFF_VALUE): field})


def _refused_range(hass: HomeAssistant, heat_source: str, values: dict[str, float]) -> dict[str, str] | None:
    """The range of the heat source when a value is outside it. None when all is well or the range is unknown."""
    source = HeatSource(hass, heat_source, values[CONF_ON_VALUE], values[CONF_OFF_VALUE])
    state = hass.states.get(heat_source)
    if source.accepts_settings(state):
        return None
    limits = source.limits(state)
    if source.domain == "climate":
        unit = hass.config.units.temperature_unit
        limits = [TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS) for value in limits]
    return {name: f"{value:.4g}" for name, value in zip(("lowest", "highest"), limits, strict=True)}


class AdaptiveHeatingConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick the entities."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AdaptiveHeatingOptionsFlow:
        """Temperatures and limits."""
        return AdaptiveHeatingOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """First setup."""
        return await self._pick("user", ONCE, user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Other entities, keeping what was learned."""
        return await self._pick("reconfigure", ENTITIES, user_input, dict(self._get_reconfigure_entry().data))

    async def _pick(
        self,
        step: str,
        schema: vol.Schema,
        user_input: dict[str, Any] | None,
        current: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            # Two controllers on one burner would fight, each with its own idea of safe.
            self._async_abort_entries_match({CONF_HEAT_SOURCE: user_input[CONF_HEAT_SOURCE]})
            errors = _check_entities(self.hass, user_input)
            if not errors:
                self._data = dict(user_input)
                if split_entity_id(user_input[CONF_HEAT_SOURCE])[0] in VALUE_DOMAINS:
                    return await self.async_step_values()
                return self._finish()
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, user_input or current or {}),
            errors=errors,
        )

    async def async_step_values(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Tell what on and off mean for a thermostat or a number."""
        errors: dict[str, str] = {}
        refused: dict[str, str] | None = None
        if user_input is not None:
            if user_input[CONF_ON_VALUE] <= user_input[CONF_OFF_VALUE]:
                errors["base"] = "on_not_above_off"
            elif refused := _refused_range(self.hass, self._data[CONF_HEAT_SOURCE], user_input):
                errors["base"] = "outside_range"
            else:
                self._data |= user_input
                return self._finish()
        current = dict(self._get_reconfigure_entry().data) if self.source == "reconfigure" else {}
        return self.async_show_form(
            step_id="values",
            data_schema=self.add_suggested_values_to_schema(
                _values_schema(self._data[CONF_HEAT_SOURCE]), user_input or current
            ),
            errors=errors,
            description_placeholders=refused,
        )

    @callback
    def _finish(self) -> ConfigFlowResult:
        if self.source == "reconfigure":
            return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=self._data)
        return self.async_create_entry(title=self._data.pop(CONF_NAME), data=self._data)


class AdaptiveHeatingOptionsFlow(OptionsFlowWithReload):
    """Temperatures and limits."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One form."""
        errors: dict[str, str] = {}
        current = {**DEFAULTS, **self.config_entry.options}
        if user_input is not None:
            flat = {key: value for key, value in user_input.items() if key != _ADVANCED} | user_input[_ADVANCED]
            current |= flat
            if flat[CONF_ECO] > flat[CONF_COMFORT] or flat[CONF_AWAY] > flat[CONF_COMFORT]:
                errors["base"] = "comfort_not_highest"
            elif flat[CONF_COMFORT] >= flat[CONF_MAX_ROOM]:
                errors["base"] = "max_room_too_low"
            else:
                return self.async_create_entry(data=flat)
        return self.async_show_form(step_id="init", data_schema=_options_schema(current), errors=errors)


def _options_schema(current: dict[str, float]) -> vol.Schema:
    advanced = vol.Schema({vol.Required(key, default=current[key]): field for key, field in ADVANCED.items()})
    return vol.Schema(
        {
            **{vol.Required(key, default=current[key]): field for key, field in SETTINGS.items()},
            vol.Required(_ADVANCED): section(advanced, {"collapsed": True}),
        }
    )
