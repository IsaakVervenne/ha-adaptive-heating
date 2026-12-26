"""Reads the entities, runs the engine every minute and switches the heat source.

A plain loop and not a DataUpdateCoordinator: that one stops when no entity listens, and this must keep running.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, State, callback, split_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_AWAY,
    CONF_AWAY_DELAY,
    CONF_BACKUP_SENSOR,
    CONF_COMFORT,
    CONF_ECO,
    CONF_HEAT_SOURCE,
    CONF_KEEP_ALIVE,
    CONF_LIMIT_SENSORS,
    CONF_LIMIT_TEMPERATURE,
    CONF_MAX_BURN,
    CONF_MAX_MODEL_ERROR,
    CONF_MAX_PREHEAT,
    CONF_MAX_ROOM,
    CONF_MAX_SENSOR_AGE,
    CONF_MIN_OFF,
    CONF_MIN_ON,
    CONF_OFF_VALUE,
    CONF_ON_VALUE,
    CONF_OUTDOOR,
    CONF_OVERSHOOT,
    CONF_PRESENCE,
    CONF_ROOM_SENSOR,
    CONF_SCHEDULE,
    CONF_TOLERANCE,
    CONF_WINDOWS,
    DEFAULTS,
    DOMAIN,
)
from .controller import Decision, Inputs, Reason, Settings
from .engine import Engine
from .heat_source import HeatSource
from .history import async_read_history
from .model import STEP_SECONDS
from .planner import Targets
from .schedule import changes_from_week

_LOGGER = logging.getLogger(__name__)

_INTERVAL = timedelta(minutes=1)
_SEND_TIMEOUT = 20  # seconds
_STOP_TRIES = 3  # Home Assistant gives all integrations together 20 s to stop
_STOP_SEND_TIMEOUT = 5  # seconds
_STOP_WAIT = 1.0  # seconds
_LATE_ANSWER = 300  # seconds in which a device that is read out now and then may still report an earlier command
_ANSWER_TIME = 50  # seconds the heat source gets to follow a command before it is repeated
_MAX_ATTEMPTS = 3  # unanswered commands before it counts as a problem
_FIT_EVERY = 20 * 3600  # seconds; with the hour below this means once a night
_FIT_HOUR = 3
_FIT_RETRY = 3 * 3600  # seconds between attempts while there is no model yet
_SAVE_EVERY = 3600  # seconds; the log is about 100 kB, and many systems run from an SD card
_WEEK_VALID = 3600  # seconds
_ISSUE_AFTER = 900  # seconds a problem lasts before it becomes a repair issue: start-up is always a bit messy

type AdaptiveHeatingEntry = ConfigEntry[AdaptiveHeating]


class Problem(StrEnum):
    """What needs attention. Each has a repair issue in the translations."""

    NO_SENSOR = "no_sensor"
    SENSOR_STUCK = "sensor_stuck"
    SOURCE_UNAVAILABLE = "source_unavailable"
    SOURCE_NOT_FOLLOWING = "source_not_following"
    SETTING_OUT_OF_RANGE = "setting_out_of_range"
    LEFT_ON = "left_on"
    OTHER_ROOM_UNKNOWN = "other_room_unknown"
    SCHEDULE_UNAVAILABLE = "schedule_unavailable"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class Status:
    """Outcome of one run, for the entities."""

    decision: Decision
    room: float | None
    targets: Targets
    heating: bool | None  # what the heat source does, None when unknown


class AdaptiveHeating:
    """One room and its heat source."""

    def __init__(self, hass: HomeAssistant, entry: AdaptiveHeatingEntry) -> None:
        self.hass = hass
        self.entry = entry
        config = entry.data
        self.options: dict[str, float] = {**DEFAULTS, **entry.options}
        self.source = HeatSource(hass, config[CONF_HEAT_SOURCE], config.get(CONF_ON_VALUE), config.get(CONF_OFF_VALUE))
        o = self.options
        self.engine = Engine(
            hass.config.latitude,
            hass.config.longitude,
            Settings(
                tolerance=o[CONF_TOLERANCE],
                max_overshoot=o[CONF_OVERSHOOT],
                min_on=o[CONF_MIN_ON],
                min_off=o[CONF_MIN_OFF],
                max_preheat=o[CONF_MAX_PREHEAT],
                max_burn=o[CONF_MAX_BURN],
                max_room=o[CONF_MAX_ROOM],
            ),
            o[CONF_MAX_MODEL_ERROR],
        )
        # Chosen by the user, stored
        self.control = False  # observe until the user turns this on
        self.enabled = True
        self.manual: tuple[float, float | None] | None = None  # target and until when

        self.status: Status | None = None
        self.problems: dict[Problem, float] = {}  # and since when
        self._issues: set[Problem] = set()
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._saved_at = 0.0
        self._lock = asyncio.Lock()
        self._loaded = False
        self._closed = False
        self._listeners: set[CALLBACK_TYPE] = set()
        self._removers: list[CALLBACK_TYPE] = []

        self._told: bool | None = None  # last known setting of the heat source, and since when
        self._told_since = 0.0
        self._sent: bool | None = None  # last command, when, and how often without result
        self._sent_at = 0.0
        self._sent_since = 0.0  # when the command last changed
        self._letting_go: float | None = None  # not in control any more, but not off yet; checked until at least then
        self._ahead: dict[str, tuple[float, float]] = {}  # sensors with a time stamp in the future
        self._attempts = 0
        self._send_failed = False
        self._away_since: float | None = None
        self._was_away = False
        self._week: dict[str, list] | None = None
        self._week_at = 0.0

        self._slot: int | None = None
        self._sampled_at = 0.0
        self._measured_at = 0.0
        self._was_heating = False
        self._heat_seconds = 0.0
        self._fit_at = 0.0
        self._fit_tried_at = 0.0
        self._fitting = False

    # Life cycle ---------------------------------------------------------------------------------------------------

    async def async_start(self) -> None:
        """Load what was learned, decide once and keep going."""
        stored = await self._store.async_load()
        if stored:
            try:
                self._restore(stored)
            except KeyError, TypeError, ValueError:
                _LOGGER.warning("Stored data of %s is not readable, starting to learn again", self.entry.title)
                self.engine = Engine(
                    self.hass.config.latitude,
                    self.hass.config.longitude,
                    self.engine.settings,
                    self.engine.max_model_error,
                )
        else:
            await self._load_history()
        self._loaded = True
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id(Problem.LEFT_ON))
        config = self.entry.data
        watched = [config[CONF_HEAT_SOURCE], *config.get(CONF_WINDOWS, []), *config.get(CONF_PRESENCE, [])]
        if config.get(CONF_SCHEDULE):
            watched.append(config[CONF_SCHEDULE])
        self._removers = [
            async_track_time_interval(self.hass, self._on_time, _INTERVAL, name=f"{DOMAIN} {self.entry.title}"),
            async_track_state_change_event(self.hass, watched, self._on_change),
            # Before the stop event: on that event other integrations close the connection to the heat source.
            self.hass.async_add_shutdown_job(HassJob(self.async_stop, f"{DOMAIN} off", cancel_on_shutdown=False)),
        ]
        await self.async_run()

    async def async_stop(self) -> None:
        """Leave the heat source off: nobody watches it any more."""
        if self._closed:
            return
        for remove in self._removers:
            remove()
        async with self._lock:
            self._closed = True
            if self._loaded:  # after a failed start, do not write over what could not be read
                await self._store.async_save(self._as_dict())
            is_off = await self._off_for_good() if self.control or self._letting_go is not None else True
        for problem in list(self._issues):
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id(problem))
        if not is_off:
            self._create_issue(Problem.LEFT_ON)

    async def _off_for_good(self) -> bool:
        """Say off even when it seems off already: a device that answers late may still be about to report on."""
        for _ in range(_STOP_TRIES):
            sent = await self._send(False, _STOP_SEND_TIMEOUT)
            if sent and self.source.follows(self.hass.states.get(self.source.entity_id), False):
                return True
            await asyncio.sleep(_STOP_WAIT)
        return bool(self.source.follows(self.hass.states.get(self.source.entity_id), False)) and not self._send_failed

    async def async_remove_store(self) -> None:
        """Forget everything."""
        await self._store.async_remove()

    async def _on_time(self, _: datetime) -> None:
        if not self._lock.locked():  # a slow run is still busy: the next minute comes soon enough
            await self.async_run()

    async def _on_change(self, event) -> None:
        if event.data["entity_id"] == self.entry.data.get(CONF_SCHEDULE):
            self._week_at = 0.0
        await self.async_run()

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call `listener` after every run."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    # Commands from the entities -----------------------------------------------------------------------------------

    async def async_set_control(self, control: bool) -> None:
        """Start or stop switching the heat source. It is left off when we let go."""
        async with self._lock:
            now = dt_util.utcnow().timestamp()
            if self.control and not control:
                pending = self._sent is True and self._told is not True
                self._letting_go = now + _LATE_ANSWER if pending else now
                await self._send(False)
            elif control and not self.control:
                self._letting_go = None
                if not self._off_failed:  # that one still has to succeed before heat is asked again
                    self._sent = None
            self.control = control
            self._attempts = 0
        await self._changed_by_user()

    async def async_set_enabled(self, enabled: bool) -> None:
        """Turn the heating of this room on or off."""
        self.enabled = enabled
        await self._changed_by_user()

    async def async_set_use_model(self, use_model: bool) -> None:
        """Allow the model to steer, or keep to the rules."""
        self.engine.use_model = use_model
        await self._changed_by_user()

    async def async_set_manual(self, target: float | None) -> None:
        """Hold a target until the schedule changes. None goes back to the schedule."""
        if target is None:
            self.manual = None
        else:
            changes = await self._changes(dt_util.now())
            self.manual = (target, changes[1][0].timestamp() if len(changes) > 1 else None)
        await self._changed_by_user()

    async def _changed_by_user(self) -> None:
        await self.async_run()
        self._store.async_delay_save(self._as_dict, 5)

    # The loop -----------------------------------------------------------------------------------------------------

    async def async_run(self) -> None:
        """Measure, decide and act. Any error here ends with the heat source off."""
        async with self._lock:
            if self._closed:
                return
            now = dt_util.utcnow().timestamp()
            try:
                await self._run(now)
                self._set_problem(Problem.INTERNAL_ERROR, False, now)
            except Exception:
                _LOGGER.exception("Run failed for %s, heat source goes off", self.entry.title)
                self._set_problem(Problem.INTERNAL_ERROR, True, now)
                if (self.control or self._letting_go is not None) and not await self._send(False):
                    self._set_problem(Problem.SOURCE_NOT_FOLLOWING, True, now)
            self._update_issues(now)
        for listener in list(self._listeners):
            listener()

    async def _run(self, now: float) -> None:
        source_state = self.hass.states.get(self.source.entity_id)
        self._clamp_clock(now)
        self._follow_source(source_state, now)
        room, from_backup = self._read_room(now)
        window_open = any(self._is_on(entity_id) for entity_id in self.entry.data.get(CONF_WINDOWS, []))

        slot = int(now // STEP_SECONDS)
        if new_sample := slot != self._slot:
            passed = now - self._sampled_at
            share = self._heat_seconds / passed if self._slot is not None and passed > 0 else float(self._was_heating)
            self.engine.record(now, room, self._read_outdoor(), min(1.0, share), from_backup or window_open)
            self._slot, self._sampled_at, self._heat_seconds = slot, now, 0.0

        targets = await self._targets(now)
        heating = self._told if self._told is not None else bool(self._sent)
        since_minutes = (now - (self._told_since if self._told is not None else self._sent_since)) / 60
        if new_sample or not self.engine.planned_for(targets):
            await self._forecast(now, targets, heating, since_minutes)
        if new_sample:
            self._start_fit(now)

        decision = self.engine.decide(
            Inputs(
                now=now,
                room=room,
                targets=targets,
                heating=heating,
                since_minutes=since_minutes,
                enabled=self.enabled,
                window_open=window_open,
                sudden_drop=self.engine.log.dropping(),
                other_room_too_hot=self._other_room_too_hot(now),
            )
        )
        accepted = self.source.accepts_settings(source_state)
        if self.control:
            # Never on without a way back: off must be possible, and an off that failed comes first.
            stuck = self._off_failed and not self.source.follows(source_state, False)
            await self._steer(decision.heat and accepted and not stuck, source_state, now)
        elif self._letting_go is not None:
            await self._steer(False, source_state, now)
            if self.source.follows(source_state, False) and now >= self._letting_go:
                self._letting_go = None

        self.status = Status(
            decision, room, targets, self.source.is_heating(self.hass.states.get(self.source.entity_id))
        )
        self._set_problem(Problem.NO_SENSOR, decision.reason is Reason.NO_SENSOR, now)
        self._set_problem(Problem.SENSOR_STUCK, decision.reason is Reason.SENSOR_STUCK, now)
        self._set_problem(Problem.SOURCE_UNAVAILABLE, _missing(source_state), now)
        self._set_problem(Problem.SOURCE_NOT_FOLLOWING, self._attempts > _MAX_ATTEMPTS, now)
        self._set_problem(Problem.SETTING_OUT_OF_RANGE, not accepted, now)
        if now - self._saved_at >= _SAVE_EVERY:
            self._saved_at = now
            self._store.async_delay_save(self._as_dict, 1)

    # Reading ------------------------------------------------------------------------------------------------------

    def _clamp_clock(self, now: float) -> None:
        """The clock can go back, for example when a computer without a battery finds the network. Forget the future."""
        self._told_since = min(self._told_since, now)
        self._sent_at = min(self._sent_at, now)
        self._sent_since = min(self._sent_since, now)
        self._fit_at = min(self._fit_at, now)
        self._fit_tried_at = min(self._fit_tried_at, now)
        self._saved_at = min(self._saved_at, now)
        self._week_at = min(self._week_at, now)
        self._sampled_at = min(self._sampled_at, now)
        if self._away_since is not None:
            self._away_since = min(self._away_since, now)
        if self._letting_go is not None:
            self._letting_go = min(self._letting_go, now + _LATE_ANSWER)
        self.problems = {problem: min(since, now) for problem, since in self.problems.items()}

    def _read_fresh(self, entity_id: str, now: float) -> float | None:
        """Temperature of a sensor that reported recently enough."""
        state = self.hass.states.get(entity_id)
        value = read_temperature(self.hass, state)
        if value is None:
            return None
        reported = state.last_reported.timestamp()
        if reported > now:  # the clock went back: count from when we first saw this report
            stamp, seen = self._ahead.get(entity_id, (0.0, 0.0))
            seen = min(seen, now) if stamp == reported else now
            self._ahead[entity_id] = (reported, seen)
            reported = seen
        return value if now - reported <= self.options[CONF_MAX_SENSOR_AGE] * 60 else None

    def _follow_source(self, state: State | None, now: float) -> None:
        """Keep track of how long the heat source has been on, whoever switched it."""
        if self._was_heating:
            self._heat_seconds += max(0.0, now - self._measured_at)
        self._measured_at = now
        self._was_heating = bool(self.source.is_heating(state))
        told = self.source.is_set(state)
        if told is None or told == self._told:
            return
        self._told_since = now if self._told is not None else min(now, state.last_changed.timestamp())
        self._told = told

    def _read_room(self, now: float) -> tuple[float | None, bool]:
        """Return the temperature and whether it comes from the backup sensor."""
        config = self.entry.data
        for key in (CONF_ROOM_SENSOR, CONF_BACKUP_SENSOR):
            if config.get(key) and (value := self._read_fresh(config[key], now)) is not None:
                return value, key == CONF_BACKUP_SENSOR
        return None, False

    def _read_outdoor(self) -> float | None:
        entity_id = self.entry.data.get(CONF_OUTDOOR)
        return read_temperature(self.hass, self.hass.states.get(entity_id)) if entity_id else None

    def _other_room_too_hot(self, now: float) -> bool:
        rooms = [self._read_fresh(entity_id, now) for entity_id in self.entry.data.get(CONF_LIMIT_SENSORS, [])]
        self._set_problem(Problem.OTHER_ROOM_UNKNOWN, None in rooms, now)
        return any(value is not None and value >= self.options[CONF_LIMIT_TEMPERATURE] for value in rooms)

    def _is_on(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and state.state == "on"

    def _nobody_home(self) -> bool:
        """True when every person or sensor clearly says away. Unknown counts as home."""
        entity_ids = self.entry.data.get(CONF_PRESENCE, [])
        states = [self.hass.states.get(entity_id) for entity_id in entity_ids]
        at_home = ("home", "on", STATE_UNKNOWN, STATE_UNAVAILABLE)
        return bool(states) and all(state is not None and state.state not in at_home for state in states)

    # What is wanted -----------------------------------------------------------------------------------------------

    async def _targets(self, now: float) -> Targets:
        self._away_since = (self._away_since or now) if self._nobody_home() else None
        away = self._away_since is not None and now - self._away_since >= self.options[CONF_AWAY_DELAY] * 60
        if away and not self._was_away:
            self.manual = None  # a target set by hand does not outlive the people who set it
        self._was_away = away
        if self.manual and self.manual[1] is not None and now >= self.manual[1]:
            self.manual = None

        changes = [(moment.timestamp(), target) for moment, target in await self._changes(dt_util.now())]
        if away:
            coldest = min(self.options[CONF_AWAY], self.options[CONF_ECO])
            changes = [(moment, min(target, coldest)) for moment, target in changes]
        if self.manual:
            target, until = self.manual
            later = [] if until is None else [change for change in changes if change[0] >= until]
            changes = [(now, target), *later]
        first, *later = changes
        return [(0.0, first[1]), *(((moment - now) / 60, target) for moment, target in later)]

    async def _changes(self, now: datetime) -> list[tuple[datetime, float]]:
        """Return the target now and its coming changes."""
        comfort, eco = self.options[CONF_COMFORT], self.options[CONF_ECO]
        entity_id = self.entry.data.get(CONF_SCHEDULE)
        if not entity_id:
            return [(now, comfort)]
        week = await self._read_week(entity_id, now.timestamp())
        if week is None:
            return [(now, comfort if self._is_on(entity_id) else eco)]
        return changes_from_week(week, now, comfort, eco)

    async def _read_week(self, entity_id: str, now: float) -> dict[str, list] | None:
        """The week of the schedule helper. When it cannot be read, the last known one stays in use."""
        if self._week is None or now - self._week_at >= _WEEK_VALID:
            try:
                answer = await self.hass.services.async_call(
                    "schedule", "get_schedule", {ATTR_ENTITY_ID: entity_id}, blocking=True, return_response=True
                )
                self._week = answer[entity_id]
                self._week_at = now
            except (HomeAssistantError, KeyError, TypeError, vol.Invalid) as err:
                _LOGGER.debug("Schedule %s cannot be read: %s", entity_id, err)
                self._set_problem(Problem.SCHEDULE_UNAVAILABLE, True, now)
                return self._week
        self._set_problem(Problem.SCHEDULE_UNAVAILABLE, False, now)
        return self._week

    # Learning -----------------------------------------------------------------------------------------------------

    async def _forecast(self, now: float, targets: Targets, heating: bool, since_minutes: float) -> None:
        engine = self.engine
        if engine.params is None or not engine.use_model:
            engine.forecast = None
            return
        try:
            engine.forecast = await self.hass.async_add_executor_job(
                engine.make_forecast, engine.series(), engine.params, now, targets, heating, since_minutes
            )
        except Exception:  # the rules work without it
            _LOGGER.exception("Forecast failed for %s, using the rules", self.entry.title)
            engine.forecast = None

    def _start_fit(self, now: float) -> None:
        """Fit once a night, or as soon as there is enough data for a first model."""
        if self._fitting or now - self._fit_tried_at < _FIT_RETRY:
            return
        nightly = dt_util.now().hour == _FIT_HOUR and now - self._fit_at >= _FIT_EVERY
        if nightly or self.engine.params is None:
            self._fitting, self._fit_tried_at = True, now
            self.entry.async_create_background_task(self.hass, self._fit(now), f"{DOMAIN} fit")

    async def _fit(self, now: float) -> None:
        """Runs beside the loop: on a small computer this can take a while."""
        try:
            params = await self.hass.async_add_executor_job(self.engine.fit, self.engine.series())
        except Exception:
            _LOGGER.exception("Fitting the model failed for %s", self.entry.title)
            params = None
        finally:
            self._fitting = False
        if params is not None and not self._closed:
            self.engine.params = params
            self._fit_at = now
            self._store.async_delay_save(self._as_dict, 5)

    async def _load_history(self) -> None:
        """Start from what the recorder already knows. Learning still works without it."""
        config = self.entry.data

        def temperature(state: State) -> float | None:
            return read_temperature(self.hass, state)

        def heating(state: State) -> float | None:
            value = self.source.is_heating(state)
            return None if value is None else float(value)

        wanted = [
            (config[CONF_ROOM_SENSOR], temperature),
            (config.get(CONF_OUTDOOR), temperature),
            (self.source.entity_id, heating),
        ]
        try:
            history = await async_read_history(self.hass, dt_util.utcnow(), wanted)
        except Exception:
            _LOGGER.exception("Reading history failed for %s, starting empty", self.entry.title)
            return
        if history is None:
            return
        first, columns = history
        self.engine.start_from_history(first, *columns)

    # Acting -------------------------------------------------------------------------------------------------------

    async def _steer(self, heat: bool, state: State | None, now: float) -> None:
        if _missing(state):
            return  # commands would get lost; it is told as soon as it is back
        if self.source.follows(state, heat) and self._sent in (None, heat):
            self._attempts = 0
            keep_alive = self.options[CONF_KEEP_ALIVE] * 60
            if heat and keep_alive and now - self._sent_at >= keep_alive:
                await self._send(True)
            return
        if self._sent == heat and 0 <= now - self._sent_at < _ANSWER_TIME:
            return
        self._attempts = self._attempts + 1 if self._sent == heat else 1
        await self._send(heat)

    @property
    def _off_failed(self) -> bool:
        """The last command was off, and it was not accepted."""
        return self._sent is False and self._send_failed

    async def _send(self, heat: bool, within: float = _SEND_TIMEOUT) -> bool:
        """Give the command. False when it was not accepted; the next run tries again."""
        now = dt_util.utcnow().timestamp()
        if self._sent != heat:
            self._sent_since = now
        self._sent, self._sent_at = heat, now
        try:
            async with asyncio.timeout(within):
                await self.source.async_set(heat)
        except Exception as err:  # the integration of the device can raise anything, for example an OSError
            if not self._send_failed:
                reason = str(err) if isinstance(err, HomeAssistantError) else repr(err)
                _LOGGER.warning("%s did not accept a command: %s", self.source.entity_id, reason)
            self._send_failed = True
        else:
            self._send_failed = False
        return not self._send_failed

    # Problems and storage -----------------------------------------------------------------------------------------

    def _set_problem(self, problem: Problem, present: bool, now: float) -> None:
        if present:
            self.problems.setdefault(problem, now)
        else:
            self.problems.pop(problem, None)

    def _issue_id(self, problem: Problem) -> str:
        return f"{problem}_{self.entry.entry_id}"

    def _create_issue(self, problem: Problem) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id(problem),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=problem,
            translation_placeholders={"name": self.entry.title, "source": self.source.entity_id},
        )

    def _update_issues(self, now: float) -> None:
        lasting = {problem for problem, since in self.problems.items() if now - since >= _ISSUE_AFTER}
        for problem in lasting - self._issues:
            self._create_issue(problem)
        for problem in self._issues - lasting:
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id(problem))
        self._issues = lasting

    def _as_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine.as_dict(),
            "control": self.control,
            "enabled": self.enabled,
            "letting_go": self._letting_go,
            "manual": self.manual,
            "away_since": self._away_since,
            "was_away": self._was_away,
            "told": self._told,
            "told_since": self._told_since,
            "fit_at": self._fit_at,
        }

    def _restore(self, data: dict[str, Any]) -> None:
        self.control = bool(data["control"])
        self.enabled = bool(data["enabled"])
        self._letting_go = data["letting_go"]
        self.manual = tuple(data["manual"]) if data["manual"] else None
        self._away_since = data["away_since"]
        self._was_away = data["was_away"]
        self._told, self._told_since = data["told"], data["told_since"]
        self._fit_at = data["fit_at"]
        self.engine.restore(data["engine"])


def _missing(state: State | None) -> bool:
    return state is None or state.state == STATE_UNAVAILABLE


def read_temperature(hass: HomeAssistant, state: State | None) -> float | None:
    """Return the temperature of a sensor, a number, a thermostat or the weather in °C. None when there is none."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    domain = split_entity_id(state.entity_id)[0]
    if domain == "climate":
        value, unit = state.attributes.get("current_temperature"), hass.config.units.temperature_unit
    elif domain == "weather":
        value, unit = state.attributes.get("temperature"), state.attributes.get("temperature_unit")
    else:
        value, unit = state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    try:
        celsius = TemperatureConverter.convert(
            float(value), unit or UnitOfTemperature.CELSIUS, UnitOfTemperature.CELSIUS
        )
    except HomeAssistantError, TypeError, ValueError:
        return None
    return celsius if math.isfinite(celsius) and -60 < celsius < 60 else None
