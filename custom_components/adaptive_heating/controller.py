"""One decision per run: heat or not, and why. Pure logic; the safety checks come before everything else.

Order: is there a trustworthy temperature, is anything too hot, is a window open, then the plan or the rules, and last
the minimum on and off times.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .planner import Plan, Targets, next_rise
from .rules import DEAD_TIME, Learned

FLOOR = 7.0  # below this the room is heated even with a window open
_SENSOR_GRACE = 300  # seconds a sensor may be missing before the heating goes off
_MAX_STEP = 10  # minutes between two runs that still count as heated: a longer gap says nothing
_REST = 30  # minutes off after the longest allowed burn
_MODEL_NET = 0.3  # K below the tolerance at which the rules overrule the model


class Reason(StrEnum):
    """Why it heats or not. Also the states of the status sensor, so each one has a translation."""

    SWITCHED_OFF = "switched_off"
    SENSOR_WAIT = "sensor_wait"
    NO_SENSOR = "no_sensor"
    SENSOR_STUCK = "sensor_stuck"
    ROOM_TOO_HOT = "room_too_hot"
    OTHER_ROOM_TOO_HOT = "other_room_too_hot"
    LONGEST_BURN = "longest_burn"
    FLOOR = "floor"
    WINDOW_OPEN = "window_open"
    SUDDEN_DROP = "sudden_drop"
    MIN_ON = "min_on"
    MIN_OFF = "min_off"
    TOO_COLD = "too_cold"
    WARM_ENOUGH = "warm_enough"
    PREHEATING = "preheating"
    PLANNED_BURN = "planned_burn"
    PLANNED_LATER = "planned_later"
    NOT_NEEDED = "not_needed"


class Source(StrEnum):
    """Who made the decision."""

    MODEL = "model"
    RULES = "rules"
    SAFETY = "safety"


@dataclass(frozen=True)
class Settings:
    """Limits and margins, in °C and minutes."""

    tolerance: float = 0.3
    max_overshoot: float = 0.3
    min_on: float = 10
    min_off: float = 10
    max_preheat: float = 180
    max_burn: float = 360
    max_room: float = 25
    stuck_after: float = 120


@dataclass(frozen=True)
class Inputs:
    """What is known at the moment of the decision."""

    now: float
    room: float | None
    targets: Targets
    heating: bool
    since_minutes: float  # how long the heat source has been in its current state
    enabled: bool = True
    charge: float = 0.0  # how warm the radiator is, 0 to 1
    plan: Plan | None = None  # only when it is fresh and the model may steer
    window_open: bool = False
    sudden_drop: bool = False
    other_room_too_hot: bool = False


@dataclass(frozen=True)
class Decision:
    """The outcome."""

    heat: bool
    reason: Reason
    source: Source


@dataclass
class ControllerState:
    """Memory between runs. Stored, so that a restart does not reset the safety checks."""

    room_seen: float | None = None  # when a usable temperature was last seen
    value: float | None = None  # last temperature, and how many minutes were heated since it last changed
    heated: float = 0
    last_run: float | None = None
    stuck: bool = False
    resting: bool = False  # after the longest allowed burn
    preheating: bool = False


class Controller:
    """Decides, remembering only what `ControllerState` holds."""

    def __init__(self, state: ControllerState | None = None) -> None:
        self.state = state or ControllerState()

    def decide(self, inputs: Inputs, settings: Settings, learned: Learned) -> Decision:
        """Return what the heat source should do now."""
        self._follow_sensor(inputs, settings)
        unsafe = self._safety(inputs, settings)
        if unsafe:
            if not unsafe.heat and unsafe.reason is not Reason.SENSOR_WAIT:
                self.state.preheating = False
            return unsafe
        wanted = self._regulate(inputs, settings, learned)
        return self._respect_minimum_times(wanted, inputs, settings)

    def _follow_sensor(self, inputs: Inputs, settings: Settings) -> None:
        state, now = self.state, inputs.now
        passed = 0.0 if state.last_run is None else min(_MAX_STEP, max(0.0, (now - state.last_run) / 60))
        state.last_run = now
        # The grace period starts at the first run. The clock may have gone back since the last one.
        state.room_seen = now if state.room_seen is None else min(state.room_seen, now)
        if inputs.room is None:
            return
        state.room_seen = now
        if inputs.room != state.value:
            state.value, state.heated, state.stuck = inputs.room, 0, False
        elif inputs.heating:
            # Added up over burns: with a short longest burn, one burn alone would never be long enough.
            state.heated += min(passed, inputs.since_minutes)
            if state.heated >= settings.stuck_after:
                state.stuck = True

    def _safety(self, inputs: Inputs, settings: Settings) -> Decision | None:
        def off(reason: Reason) -> Decision:
            return Decision(False, reason, Source.SAFETY)

        state = self.state
        if not inputs.enabled:
            return off(Reason.SWITCHED_OFF)
        if inputs.room is None:
            if inputs.now - state.room_seen < _SENSOR_GRACE:
                return Decision(inputs.heating, Reason.SENSOR_WAIT, Source.SAFETY)
            return off(Reason.NO_SENSOR)
        if state.stuck:
            return off(Reason.SENSOR_STUCK)
        if inputs.room >= settings.max_room:
            return off(Reason.ROOM_TOO_HOT)
        if inputs.heating and inputs.since_minutes >= settings.max_burn:
            state.resting = True
        elif not inputs.heating and inputs.since_minutes >= _REST:
            state.resting = False
        if state.resting:
            return off(Reason.LONGEST_BURN)
        if inputs.other_room_too_hot:
            return off(Reason.OTHER_ROOM_TOO_HOT)
        if inputs.room < FLOOR:
            return Decision(True, Reason.FLOOR, Source.SAFETY)
        if inputs.window_open:
            return off(Reason.WINDOW_OPEN)
        if inputs.sudden_drop and not inputs.heating and inputs.room > inputs.targets[0][1] - settings.tolerance - 1:
            return off(Reason.SUDDEN_DROP)
        return None

    def _regulate(self, inputs: Inputs, settings: Settings, learned: Learned) -> Decision:
        target = inputs.targets[0][1]
        rise = next_rise(inputs.targets)
        if rise and rise[0] > settings.max_preheat:
            rise = None
        if inputs.plan:
            self.state.preheating = False
            return self._follow_plan(inputs, settings, target, rise)
        return self._follow_rules(inputs, settings, learned, target, rise)

    @staticmethod
    def _follow_plan(inputs: Inputs, settings: Settings, target: float, rise: tuple[float, float] | None) -> Decision:
        plan, room = inputs.plan, inputs.room
        if plan.heat_now:
            if room >= max(target, rise[1] if rise else target) + settings.max_overshoot:
                return Decision(False, Reason.WARM_ENOUGH, Source.RULES)
            warming_up = rise is not None and room >= target
            return Decision(True, Reason.PREHEATING if warming_up else Reason.PLANNED_BURN, Source.MODEL)
        if room < target - settings.tolerance - _MODEL_NET:
            return Decision(True, Reason.TOO_COLD, Source.RULES)
        return Decision(False, Reason.NOT_NEEDED if plan.start is None else Reason.PLANNED_LATER, Source.MODEL)

    def _follow_rules(
        self,
        inputs: Inputs,
        settings: Settings,
        learned: Learned,
        target: float,
        rise: tuple[float, float] | None,
    ) -> Decision:
        room = inputs.room
        coming = room + learned.expected_rise(inputs.charge)
        if rise is None:
            self.state.preheating = False
        else:
            minutes, goal = rise
            if learned.preheat_minutes(room, goal) >= minutes and coming < goal - 0.1:
                self.state.preheating = True
            if self.state.preheating:
                if minutes > DEAD_TIME and coming < goal:
                    return Decision(True, Reason.PREHEATING, Source.RULES)
                if inputs.heating and coming < goal:
                    return Decision(True, Reason.PREHEATING, Source.RULES)
        if inputs.heating:
            if coming >= target + 0.1:
                return Decision(False, Reason.WARM_ENOUGH, Source.RULES)
            return Decision(True, Reason.TOO_COLD, Source.RULES)
        if coming < target - settings.tolerance:
            return Decision(True, Reason.TOO_COLD, Source.RULES)
        return Decision(False, Reason.WARM_ENOUGH, Source.RULES)

    @staticmethod
    def _respect_minimum_times(wanted: Decision, inputs: Inputs, settings: Settings) -> Decision:
        if wanted.heat == inputs.heating:
            return wanted
        if inputs.heating and inputs.since_minutes < settings.min_on:
            warmest = max(target for minutes, target in inputs.targets if minutes <= settings.max_preheat)
            if inputs.room < warmest + 1:
                return Decision(True, Reason.MIN_ON, wanted.source)
        if not inputs.heating and inputs.since_minutes < settings.min_off:
            return Decision(False, Reason.MIN_OFF, wanted.source)
        return wanted
