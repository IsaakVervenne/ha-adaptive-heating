"""Why it heats or not, and what it learned."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .controller import Reason, Source
from .coordinator import AdaptiveHeating, AdaptiveHeatingEntry
from .entity import AdaptiveHeatingEntity


@dataclass(frozen=True, kw_only=True)
class ValueDescription(SensorEntityDescription):
    """How to read a value."""

    value: Callable[[AdaptiveHeating], str | float | datetime | None]


def _next_burn(heating: AdaptiveHeating) -> datetime | None:
    forecast = heating.engine.forecast
    if forecast is None or forecast.plan is None or forecast.plan.start is None or not heating.engine.model_trusted:
        return None
    return dt_util.utc_from_timestamp(forecast.made_at + forecast.plan.start * 60)


VALUES = (
    ValueDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(Reason),
        value=lambda h: h.status.decision.reason if h.status else None,
    ),
    ValueDescription(
        key="decided_by",
        device_class=SensorDeviceClass.ENUM,
        options=list(Source),
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda h: h.status.decision.source if h.status else None,
    ),
    ValueDescription(key="next_burn", device_class=SensorDeviceClass.TIMESTAMP, value=_next_burn),
    ValueDescription(
        key="model_error",
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda h: h.engine.forecast.error if h.engine.forecast else None,
    ),
    ValueDescription(
        key="warm_up_rate",
        native_unit_of_measurement="K/h",
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda h: h.engine.learner.learned.rate if h.engine.learner.learned.rate_count else None,
    ),
    ValueDescription(
        key="after_heat",
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda h: h.engine.learner.learned.after_heat if h.engine.learner.learned.after_heat_count else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: AdaptiveHeatingEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensors."""
    async_add_entities(Value(entry.runtime_data, description) for description in VALUES)


class Value(AdaptiveHeatingEntity, SensorEntity):
    """One value of the loop."""

    entity_description: ValueDescription

    def __init__(self, heating: AdaptiveHeating, description: ValueDescription) -> None:
        super().__init__(heating, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | float | datetime | None:
        """The value, None while unknown."""
        return self.entity_description.value(self.heating)
