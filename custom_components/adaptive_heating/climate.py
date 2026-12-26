"""The thermostat."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import MAX_TARGET, MIN_TARGET
from .controller import Reason
from .coordinator import AdaptiveHeating, AdaptiveHeatingEntry
from .entity import AdaptiveHeatingEntity

PRESET_SCHEDULE = "schedule"
PRESET_MANUAL = "manual"


async def async_setup_entry(
    hass: HomeAssistant, entry: AdaptiveHeatingEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the thermostat."""
    async_add_entities([Thermostat(entry.runtime_data)])


class Thermostat(AdaptiveHeatingEntity, ClimateEntity):
    """Shows and changes what is wanted."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]  # noqa: RUF012
    _attr_preset_modes = [PRESET_SCHEDULE, PRESET_MANUAL]  # noqa: RUF012
    _attr_min_temp = MIN_TARGET
    _attr_max_temp = MAX_TARGET
    _attr_target_temperature_step = 0.5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, heating: AdaptiveHeating) -> None:
        super().__init__(heating, "thermostat")

    @property
    def native_current_temperature(self) -> float | None:
        """The room, or None when no sensor can be trusted."""
        return self.heating.status.room if self.heating.status else None

    @property
    def native_target_temperature(self) -> float | None:
        """The target in force now."""
        return self.heating.status.targets[0][1] if self.heating.status else None

    @property
    def hvac_mode(self) -> HVACMode:
        """Heating allowed or not."""
        return HVACMode.HEAT if self.heating.enabled else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        """What the heat source really does, not what was decided."""
        status = self.heating.status
        if status is None or status.heating is None:
            return None
        if status.heating:
            return HVACAction.PREHEATING if status.decision.reason is Reason.PREHEATING else HVACAction.HEATING
        return HVACAction.IDLE if self.heating.enabled else HVACAction.OFF

    @property
    def preset_mode(self) -> str:
        """Schedule, or a target set by hand."""
        return PRESET_MANUAL if self.heating.manual else PRESET_SCHEDULE

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Hold this until the schedule changes."""
        if (mode := kwargs.get("hvac_mode")) is not None:
            await self.async_set_hvac_mode(mode)
        if (target := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self.heating.async_set_manual(float(target))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Back to the schedule, or hold what is wanted now."""
        await self.heating.async_set_manual(self.native_target_temperature if preset_mode == PRESET_MANUAL else None)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Allow heating or not."""
        await self.heating.async_set_enabled(hvac_mode != HVACMode.OFF)

    async def async_turn_on(self) -> None:
        """Allow heating."""
        await self.heating.async_set_enabled(True)

    async def async_turn_off(self) -> None:
        """No heating, also not when it freezes."""
        await self.heating.async_set_enabled(False)


if not hasattr(ClimateEntity, "native_current_temperature"):  # Home Assistant 2026.10
    Thermostat._attr_temperature_unit = UnitOfTemperature.CELSIUS
    Thermostat.current_temperature = Thermostat.native_current_temperature
    Thermostat.target_temperature = Thermostat.native_target_temperature
