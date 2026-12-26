"""Everything between measurements and a decision, without Home Assistant.

The coordinator and the closed-loop test both drive this class, so the test exercises what really runs.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace

import numpy as np

from . import model
from .controller import Controller, ControllerState, Decision, Inputs, Settings
from .planner import STEP, Plan, Targets, horizon_minutes, make_plan
from .rules import Learned, RuleLearner
from .sample_log import SampleLog

_PLAN_VALID = 600  # seconds
_JUDGE_EVERY = 1800  # seconds; the model's error changes slowly and is the most expensive part of a forecast


@dataclass(frozen=True)
class Forecast:
    """Result of one planning run."""

    made_at: float
    targets: Targets
    plan: Plan | None
    error: float | None  # RMSE of the model's recent one-hour forecasts, in K
    judged_at: float = 0


class Engine:
    """Holds what was measured and learned for one room."""

    def __init__(self, latitude: float, longitude: float, settings: Settings, max_model_error: float) -> None:
        self.settings = settings
        self.max_model_error = max_model_error
        self.use_model = True
        self.log = SampleLog()
        self.learner = RuleLearner()
        self.controller = Controller()
        self.params: np.ndarray | None = None
        self.forecast: Forecast | None = None
        self.plan: Plan | None = None  # the plan behind the last decision, None when the rules decided
        self._place = (latitude, longitude)

    # Called every five minutes ------------------------------------------------------------------------------------

    def record(self, now: float, room: float | None, outdoor: float | None, heat: float, disturbed: bool) -> None:
        """Add a measurement and let the rules learn from it."""
        self.log.add(now, room, outdoor, heat, disturbed)
        self.learner.update(now, room, heat >= 0.5, disturbed or self.log.dropping())

    def start_from_history(self, first: int, room: np.ndarray, outdoor: np.ndarray, heat: np.ndarray) -> None:
        """Fill an empty log from columns on the grid, and let the rules learn from them."""
        self.log.fill(first, room, outdoor, heat)
        for index, (value, share) in enumerate(zip(room, heat, strict=True)):
            known = not (np.isnan(value) or np.isnan(share))
            self.learner.update((first + index) * model.STEP_SECONDS, float(value) if known else None, share >= 0.5)

    def series(self) -> model.Series:
        """Snapshot of the log. Take it on the event loop, use it in a worker thread."""
        return self.log.series(*self._place)

    # Heavy, meant for a worker thread -----------------------------------------------------------------------------

    def fit(self, series: model.Series) -> np.ndarray | None:
        """Fit the model. The caller stores the result in `params`."""
        return model.fit(series, self.params)

    def make_forecast(
        self,
        series: model.Series,
        params: np.ndarray,
        now: float,
        targets: Targets,
        heating: bool,
        since_minutes: float,
    ) -> Forecast:
        """Judge the model on the last hours and plan the next burn."""
        newest = len(series.time) - 1
        if not model.can_forecast(series, newest):
            return Forecast(now, targets, None, None)
        settings = self.settings
        steps = horizon_minutes(targets, settings.max_preheat) // STEP
        future = series.time[newest] + np.arange(1, steps + 1) * model.STEP_SECONDS
        future_sun = model.sun_height(future, *self._place)
        plan = make_plan(
            targets,
            lambda heat: model.forecast_plans(series, params, newest, heat, future_sun),
            heating=heating,
            since_minutes=since_minutes,
            tolerance=settings.tolerance,
            max_overshoot=settings.max_overshoot,
            min_on=settings.min_on,
            min_off=settings.min_off,
            max_preheat=settings.max_preheat,
        )
        last = self.forecast
        if last and last.error is not None and 0 <= now - last.judged_at < _JUDGE_EVERY:
            return Forecast(now, targets, plan, last.error, last.judged_at)
        return Forecast(now, targets, plan, model.recent_error(series, params, newest), now)

    # The decision -------------------------------------------------------------------------------------------------

    @property
    def model_trusted(self) -> bool:
        """True while the model's recent forecasts were good enough to steer on."""
        error = self.forecast.error if self.forecast else None
        return error is not None and error <= self.max_model_error

    def planned_for(self, targets: Targets) -> bool:
        """True when the last forecast was made for these targets."""
        return self.forecast is not None and [t for _, t in self.forecast.targets] == [t for _, t in targets]

    def decide(self, inputs: Inputs) -> Decision:
        """Decide on the plan when it is fresh, belongs to these targets and the model is trusted; else on the rules."""
        usable = (
            self.use_model
            and self.model_trusted
            and 0 <= inputs.now - self.forecast.made_at < _PLAN_VALID
            and self.planned_for(inputs.targets)
        )
        self.plan = self.forecast.plan if usable else None
        return self.controller.decide(
            replace(inputs, plan=self.plan, charge=self.learner.charge), self.settings, self.learner.learned
        )

    # Storage ------------------------------------------------------------------------------------------------------

    def as_dict(self) -> dict:
        """State to store."""
        return {
            "log": self.log.as_dict(),
            "learned": self.learner.as_dict(),
            "controller": asdict(self.controller.state),
            "params": None if self.params is None else [float(p) for p in self.params],
            "use_model": self.use_model,
        }

    def restore(self, data: dict) -> None:
        """Read what `as_dict` wrote."""
        self.log = SampleLog.from_dict(data["log"])
        self.learner = RuleLearner(Learned(**data["learned"]))
        self.controller = Controller(ControllerState(**data["controller"]))
        self.params = None if data["params"] is None else np.array(data["params"], float)
        self.use_model = data["use_model"]
