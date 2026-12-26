"""Names and defaults."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "adaptive_heating"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR, Platform.SWITCH]

CONF_HEAT_SOURCE = "heat_source"
CONF_ON_VALUE = "on_value"
CONF_OFF_VALUE = "off_value"
CONF_ROOM_SENSOR = "room_sensor"
CONF_BACKUP_SENSOR = "backup_sensor"
CONF_OUTDOOR = "outdoor"
CONF_SCHEDULE = "schedule"
CONF_PRESENCE = "presence"
CONF_WINDOWS = "windows"
CONF_LIMIT_SENSORS = "limit_sensors"

CONF_COMFORT = "comfort"
CONF_ECO = "eco"
CONF_AWAY = "away"
CONF_TOLERANCE = "tolerance"
CONF_OVERSHOOT = "overshoot"
CONF_MAX_PREHEAT = "max_preheat"
CONF_LIMIT_TEMPERATURE = "limit_temperature"
CONF_MAX_ROOM = "max_room"
CONF_MAX_SENSOR_AGE = "max_sensor_age"
CONF_AWAY_DELAY = "away_delay"
CONF_MIN_ON = "min_on"
CONF_MIN_OFF = "min_off"
CONF_MAX_BURN = "max_burn"
CONF_KEEP_ALIVE = "keep_alive"
CONF_MAX_MODEL_ERROR = "max_model_error"

# Entities that need to be told what "on" and "off" mean.
VALUE_DOMAINS = ("climate", "number", "input_number")
SWITCH_DOMAINS = ("switch", "input_boolean")

DEFAULTS: dict[str, float] = {
    CONF_COMFORT: 20.0,
    CONF_ECO: 17.0,
    CONF_AWAY: 15.0,
    CONF_TOLERANCE: 0.3,
    CONF_OVERSHOOT: 0.3,
    CONF_MAX_PREHEAT: 180,
    CONF_LIMIT_TEMPERATURE: 24.0,
    CONF_MAX_ROOM: 25.0,
    CONF_MAX_SENSOR_AGE: 120,
    CONF_AWAY_DELAY: 20,
    CONF_MIN_ON: 10,
    CONF_MIN_OFF: 10,
    CONF_MAX_BURN: 360,
    CONF_KEEP_ALIVE: 0,
    CONF_MAX_MODEL_ERROR: 0.35,
}

MIN_TARGET = 7.0
MAX_TARGET = 25.0
