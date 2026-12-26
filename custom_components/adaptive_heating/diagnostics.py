"""Diagnostics to attach to an issue: no names, places, entity ids or temperature history."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, split_entity_id

from .const import CONF_HEAT_SOURCE, CONF_OFF_VALUE, CONF_ON_VALUE
from .coordinator import AdaptiveHeatingEntry
from .model import NAMES


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: AdaptiveHeatingEntry) -> dict[str, Any]:
    """Only what is listed here is shared."""
    heating = entry.runtime_data
    engine = heating.engine
    status = heating.status
    forecast = engine.forecast
    return {
        "configured": {
            key: value if key in (CONF_ON_VALUE, CONF_OFF_VALUE) else len(value) if isinstance(value, list) else True
            for key, value in entry.data.items()
            if value
        },
        "heat_source_domain": split_entity_id(entry.data[CONF_HEAT_SOURCE])[0],
        "options": heating.options,
        "control": heating.control,
        "enabled": heating.enabled,
        "manual": heating.manual is not None,
        "problems": sorted(heating.problems),
        "decision": None if status is None else [status.decision.heat, status.decision.reason, status.decision.source],
        "samples": len(engine.log),
        "learned": engine.learner.as_dict(),
        "model": None
        if engine.params is None
        else dict(zip(NAMES, (round(float(p), 3) for p in engine.params), strict=True)),
        "model_error": forecast.error if forecast else None,
    }
