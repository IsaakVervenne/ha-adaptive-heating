"""What it wants, and whether something is wrong."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AdaptiveHeating, AdaptiveHeatingEntry
from .entity import AdaptiveHeatingEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: AdaptiveHeatingEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensors."""
    async_add_entities([HeatDemand(entry.runtime_data), Problems(entry.runtime_data)])


class HeatDemand(AdaptiveHeatingEntity, BinarySensorEntity):
    """The decision. While observing, this is what it would have done."""

    def __init__(self, heating: AdaptiveHeating) -> None:
        super().__init__(heating, "heat_demand")

    @property
    def is_on(self) -> bool | None:
        """True when the heat source should be on."""
        return self.heating.status.decision.heat if self.heating.status else None


class Problems(AdaptiveHeatingEntity, BinarySensorEntity):
    """On when something needs attention."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, heating: AdaptiveHeating) -> None:
        super().__init__(heating, "problem")

    @property
    def is_on(self) -> bool:
        """True with at least one problem."""
        return bool(self.heating.problems)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which problems."""
        return {"problems": sorted(self.heating.problems)}
