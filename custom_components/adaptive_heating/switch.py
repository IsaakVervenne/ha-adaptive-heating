"""Two choices for the user: may it switch the heat source, and may the model steer."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AdaptiveHeating, AdaptiveHeatingEntry
from .entity import AdaptiveHeatingEntity


@dataclass(frozen=True, kw_only=True)
class ChoiceDescription(SwitchEntityDescription):
    """How to read and change a choice."""

    value: Callable[[AdaptiveHeating], bool]
    change: Callable[[AdaptiveHeating, bool], Awaitable[None]]


CHOICES = (
    ChoiceDescription(key="control", value=lambda h: h.control, change=lambda h, on: h.async_set_control(on)),
    ChoiceDescription(
        key="use_model",
        entity_category=EntityCategory.CONFIG,
        value=lambda h: h.engine.use_model,
        change=lambda h, on: h.async_set_use_model(on),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: AdaptiveHeatingEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the switches."""
    async_add_entities(Choice(entry.runtime_data, description) for description in CHOICES)


class Choice(AdaptiveHeatingEntity, SwitchEntity):
    """One stored choice."""

    entity_description: ChoiceDescription

    def __init__(self, heating: AdaptiveHeating, description: ChoiceDescription) -> None:
        super().__init__(heating, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        """The choice."""
        return self.entity_description.value(self.heating)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Yes."""
        await self.entity_description.change(self.heating, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """No."""
        await self.entity_description.change(self.heating, False)
