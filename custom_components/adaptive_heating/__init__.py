"""Adaptive Heating: learns how a room warms up and plans when to heat it."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import PLATFORMS
from .coordinator import AdaptiveHeating, AdaptiveHeatingEntry


async def async_setup_entry(hass: HomeAssistant, entry: AdaptiveHeatingEntry) -> bool:
    """Start the loop, then the entities."""
    heating = AdaptiveHeating(hass, entry)
    entry.runtime_data = heating
    try:
        await heating.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await heating.async_stop()  # never leave a loop running that nobody can see
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AdaptiveHeatingEntry) -> bool:
    """Switch the heat source off and stop."""
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: AdaptiveHeatingEntry) -> None:
    """Delete what was learned."""
    await AdaptiveHeating(hass, entry).async_remove_store()
