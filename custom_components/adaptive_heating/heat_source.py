"""The entity that makes heat: a switch, or something with a high and a low setting."""

from __future__ import annotations

from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import Context, HomeAssistant, State, split_entity_id
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import VALUE_DOMAINS

_MARGIN = 0.05  # share of the distance between on and off that a device may round or clamp


class HeatSource:
    """Reads and switches the heat source. `on_value` and `off_value` are for climate and number entities."""

    def __init__(
        self, hass: HomeAssistant, entity_id: str, on_value: float | None = None, off_value: float | None = None
    ) -> None:
        self._hass = hass
        self.entity_id = entity_id
        self.domain = split_entity_id(entity_id)[0]
        if self.domain in VALUE_DOMAINS and (on_value is None or off_value is None):
            raise ValueError("on_value and off_value are needed")
        if self.domain == "climate":  # configured in °C, but services take the unit of the system
            unit = hass.config.units.temperature_unit
            on_value, off_value = (
                TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, unit) for value in (on_value, off_value)
            )
        self._on_value = on_value
        self._off_value = off_value
        self._margin = _MARGIN * (on_value - off_value) if self.domain in VALUE_DOMAINS else 0

    def is_set(self, state: State | None) -> bool | None:
        """Whether it is told to heat, or may be. None when that cannot be known."""
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        if self.domain not in VALUE_DOMAINS:
            return state.state == "on"
        if self.domain == "climate":
            if state.state == "off":
                return False
            value = state.attributes.get("temperature")
        else:
            value = state.state
        try:
            value = float(value)
        except TypeError, ValueError:
            return None
        if value <= self._off_value + self._margin:
            return False
        if value < self._on_value - self._margin and state.attributes.get("hvac_action") is not None:
            return self._acts(state)  # somebody chose a setting in between: see what it does with it
        return True  # it may be heating, so it counts as on

    def follows(self, state: State | None, heat: bool) -> bool | None:
        """Whether it is set to what we want. A setting in between is neither on nor off. None when unknown."""
        told = self.is_set(state)
        if told is None or self.domain not in VALUE_DOMAINS or state.state == "off":
            return None if told is None else told == heat
        value = float(state.attributes["temperature"] if self.domain == "climate" else state.state)
        return value >= self._on_value - self._margin if heat else value <= self._off_value + self._margin

    @staticmethod
    def _acts(state: State) -> bool:
        return state.attributes["hvac_action"] in ("heating", "preheating")

    def is_heating(self, state: State | None) -> bool | None:
        """Whether heat is really being made, as far as the entity tells."""
        told = self.is_set(state)
        if told is None or self.domain != "climate" or state.attributes.get("hvac_action") is None:
            return told
        return self._acts(state)

    async def async_set(self, heat: bool, context: Context | None = None) -> None:
        """Switch it. Raises when the service call fails."""
        value = self._on_value if heat else self._off_value
        data = {ATTR_ENTITY_ID: self.entity_id}
        if self.domain == "climate":
            state = self._hass.states.get(self.entity_id)
            if heat and state is not None and state.state == "off":
                await self._hass.services.async_call(
                    "climate", "set_hvac_mode", {**data, "hvac_mode": "heat"}, blocking=True, context=context
                )
            service, data = "set_temperature", {**data, "temperature": value}
        elif self.domain in VALUE_DOMAINS:
            service, data = "set_value", {**data, "value": value}
        else:
            service = "turn_on" if heat else "turn_off"
        await self._hass.services.async_call(self.domain, service, data, blocking=True, context=context)
