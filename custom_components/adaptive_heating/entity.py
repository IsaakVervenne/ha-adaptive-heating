"""What all entities share."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import AdaptiveHeating


class AdaptiveHeatingEntity(Entity):
    """Follows the loop of one entry."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, heating: AdaptiveHeating, key: str) -> None:
        self.heating = heating
        self._attr_translation_key = key
        self._attr_unique_id = f"{heating.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, heating.entry.entry_id)},
            name=heating.entry.title,
            manufacturer="Adaptive Heating",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Write the state after every run."""
        self.async_on_remove(self.heating.async_add_listener(self.async_write_ha_state))
