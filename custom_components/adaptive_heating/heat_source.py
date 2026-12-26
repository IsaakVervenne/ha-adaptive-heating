"""The entity that makes heat: a switch, or something with a high and a low setting."""

from __future__ import annotations

import logging
import math

import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import Context, HomeAssistant, State, split_entity_id
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import VALUE_DOMAINS

_LOGGER = logging.getLogger(__name__)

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
            if unit == UnitOfTemperature.FAHRENHEIT:  # limits are shown in whole degrees, so stay on the inner side
                on_whole, off_whole = math.floor(round(on_value, 6)), math.ceil(round(off_value, 6))
                if on_whole > off_whole:
                    on_value, off_value = on_whole, off_whole
        self._on_value = on_value
        self._off_value = off_value
        self._margin = _MARGIN * (on_value - off_value) if self.domain in VALUE_DOMAINS else 0

    def limits(self, state: State | None) -> tuple[float, float]:
        """The lowest and highest setting that the entity accepts now, infinite where it does not tell."""
        names = ("min_temp", "max_temp") if self.domain == "climate" else ("min", "max")
        low, high = (None if state is None else state.attributes.get(name) for name in names)
        return low if isinstance(low, int | float) else -math.inf, high if isinstance(high, int | float) else math.inf

    def accepts_settings(self, state: State | None) -> bool:
        """False when it is known that Home Assistant will refuse the setting for on or for off."""
        if self.domain not in VALUE_DOMAINS:
            return True
        low, high = self.limits(state)
        return low <= self._off_value < self._on_value <= high

    def _off_for(self, state: State | None) -> float:
        """The setting for off, or the nearest one that is accepted if that is still clearly lower than on."""
        low, high = self.limits(state)
        nearest = min(max(self._off_value, low), high)
        return nearest if nearest < self._on_value - 2 * self._margin else self._off_value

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
        if value <= self._off_for(state) + self._margin:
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
        return value >= self._on_value - self._margin if heat else value <= self._off_for(state) + self._margin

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
        if self.domain not in VALUE_DOMAINS:
            await self._call("turn_on" if heat else "turn_off", context)
            return
        state = self._hass.states.get(self.entity_id)
        value = self._on_value if heat else self._off_for(state)
        if self.domain != "climate":
            await self._call("set_value", context, value=value)
            return
        if heat and state is not None and state.state == "off":
            await self._call("set_hvac_mode", context, hvac_mode="heat")
        try:
            await self._call("set_temperature", context, temperature=value)
        except (ServiceValidationError, vol.Invalid) as err:
            if heat or state is None or "off" not in (state.attributes.get("hvac_modes") or ()):
                raise
            _LOGGER.warning("%s refused the setting for off, turning it off completely: %s", self.entity_id, err)
            await self._call("set_hvac_mode", context, hvac_mode="off")

    async def _call(self, service: str, context: Context | None, **data: str | float) -> None:
        await self._hass.services.async_call(
            self.domain, service, {ATTR_ENTITY_ID: self.entity_id, **data}, blocking=True, context=context
        )
