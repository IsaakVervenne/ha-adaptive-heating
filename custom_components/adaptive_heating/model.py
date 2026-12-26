"""Thermal model of one room, heated by a radiator that is either being charged or not.

Three states on a five-minute grid: R (radiator charge, 0..1), T (room air) and M (walls and furniture).

    R' = (heat - R) / tau                 with tau * rho while charging: hot water goes in faster than it cools down
    T' = a*R - b*(T - M) - c*(T - Tout) + s*sun + f + D
    M' = g*(T - M)

D is heat the model cannot explain (people, cooking, an open door). It is estimated from the recent past and fades out
in the forecast. Plain numpy, no Home Assistant.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

STEP_SECONDS = 300
DT = STEP_SECONDS / 3600
WARMUP_STEPS = 72  # 6 h with T held to the measurements, so R, M and D follow from what really happened
FIT_STEPS = 24  # fit and correct on forecasts up to 2 h ahead: what the planner needs
JUDGE_STEPS = 12  # judge on 1 h ahead

NAMES = ("tau", "rho", "a", "b", "c", "g", "s", "f")
_POSITIVE = np.array([True] * 7 + [False])
# Ordinary starting values for a room with a radiator. The fit is pulled gently towards them.
PRIOR = np.array([0.5, 0.3, 4.0, 1.0, 0.03, 0.3, 0.2, 0.0])
_LOW = np.array([0.1, 0.05, 0.3, 0.05, 0.003, 0.02, 0.001, -0.6])
_HIGH = np.array([3.0, 1.0, 20.0, 6.0, 0.4, 2.0, 4.0, 0.6])
_PRIOR_WEIGHT = 0.001

_D_GAIN = 1 - math.exp(-DT / 0.75)  # follows the unexplained part with about 45 min of memory
_D_FADE = math.exp(-DT / 3.0)  # and fades with about 3 h in the forecast
_D_MAX = 1.5  # K/h

_BIAS_HOURS = 3.0
_BIAS_HALF_LIFE = 0.75  # h
_BIAS_MAX = 0.4  # K
_MIN_JUDGED = 8
_MIN_FIT_STARTS = 30


@dataclass
class Series:
    """Measurements on the five-minute grid. NaN means missing."""

    time: np.ndarray  # unix time of each step
    room: np.ndarray
    outdoor: np.ndarray
    heat: np.ndarray  # share of the step starting here that the heat source was on, 0..1
    disturbed: np.ndarray  # bool: open window, other sensor; not used to fit or judge
    sun: np.ndarray  # sine of the sun's height, 0 at night


def sun_height(time: np.ndarray, latitude: float, longitude: float) -> np.ndarray:
    """Sine of the sun's elevation, 0 below the horizon. Clouds are left to the correction term D."""
    time = np.asarray(time, float)
    day = (time / 86400) % 365.2425
    declination = np.radians(-23.44) * np.cos(2 * np.pi * (day + 10) / 365.2425)
    hour_angle = np.radians(15 * ((time % 86400) / 3600 + longitude / 15 - 12))
    lat = math.radians(latitude)
    height = np.sin(lat) * np.sin(declination) + np.cos(lat) * np.cos(declination) * np.cos(hour_angle)
    return np.clip(height, 0, None)


def _pack(params: np.ndarray) -> np.ndarray:
    z = np.array(params, float)
    z[_POSITIVE] = np.log(z[_POSITIVE])
    return z


def _unpack(z: np.ndarray) -> np.ndarray:
    params = np.array(z, float)
    params[_POSITIVE] = np.exp(params[_POSITIVE])
    return params


def simulate(
    params: np.ndarray, series: Series, starts: np.ndarray, steps: int, heat: np.ndarray | None = None
) -> np.ndarray:
    """Forecast `steps` steps from every index in `starts` at once. Returns (len(starts), steps).

    With `heat` (n, steps) there is one start, and every row is another heating plan instead of what was measured.
    """
    tau, rho, a, b, c, g, s, f = params
    starts = np.asarray(starts, int)
    room, outdoor, sun, measured = series.room, series.outdoor, series.sun, series.heat
    T = room[starts - WARMUP_STEPS].copy()
    M = T.copy()
    R = np.zeros(len(starts))
    D = np.zeros(len(starts))
    out = np.empty((len(starts) if heat is None else len(heat), steps))
    for k in range(-WARMUP_STEPS, steps):
        i = starts + k
        if k <= 0:
            T = room[i]
        if k == 0 and heat is not None:  # the past is the same for every plan
            T, M, R, D = (np.repeat(x, len(heat)) for x in (T, M, R, D))
        h = measured[i] if k < 0 or heat is None else heat[:, k]
        R = R + DT / np.where(h > R, tau * rho, tau) * (h - R)
        slope = a * R - b * (T - M) - c * (T - outdoor[i]) + s * sun[i] + f
        following = T + DT * (slope + D)
        M = M + DT * g * (T - M)
        if k < 0:
            # minimum and maximum: np.clip takes several times longer on arrays this small
            unexplained = np.minimum(np.maximum((room[i + 1] - following) / DT, -4 * _D_MAX), 4 * _D_MAX)
            D = np.minimum(np.maximum(D + _D_GAIN * (unexplained - D), -_D_MAX), _D_MAX)
        else:
            D = D * _D_FADE
            out[:, k] = following
        T = following
    return out


def usable_starts(series: Series, first: int, last: int, every: int, steps: int) -> np.ndarray:
    """Indices in [first, last] with complete data before and after, and no disturbance in the forecast."""
    first = max(first, WARMUP_STEPS)
    last = min(last, len(series.time) - steps - 1)
    if last < first:
        return np.empty(0, int)
    starts = np.arange(first, last + 1, every)
    missing = np.isnan(series.room) | np.isnan(series.outdoor) | np.isnan(series.heat)
    gaps = np.r_[0, np.cumsum(missing)]
    disturbed = np.r_[0, np.cumsum(series.disturbed)]
    complete = gaps[starts + steps + 1] == gaps[starts - WARMUP_STEPS]
    quiet = disturbed[starts + steps + 1] == disturbed[starts]
    return starts[complete & quiet]


def _measured(series: Series, starts: np.ndarray, steps: int) -> np.ndarray:
    return series.room[starts[:, None] + np.arange(1, steps + 1)[None, :]]


def fit(series: Series, start_from: np.ndarray | None = None, half_life_days: float = 4.0) -> np.ndarray | None:
    """Fit the parameters on all usable data, recent data counting more. None when there is too little."""
    starts = usable_starts(series, 0, len(series.time), every=6, steps=FIT_STEPS)
    if len(starts) < _MIN_FIT_STARTS or np.nansum(series.heat) * STEP_SECONDS < 3600:
        return None
    real = _measured(series, starts, FIT_STEPS)
    age_days = (series.time[starts[-1]] - series.time[starts]) / 86400
    weight = 0.5 ** (age_days / half_life_days)
    weight = np.sqrt(weight / weight.sum() / FIT_STEPS)[:, None]
    low, high, prior = _pack(_LOW), _pack(_HIGH), _pack(PRIOR)

    def residuals(z: np.ndarray) -> np.ndarray:
        error = (simulate(_unpack(z), series, starts, FIT_STEPS) - real) * weight
        return np.r_[error.ravel(), math.sqrt(_PRIOR_WEIGHT) * (z - prior)]

    best: tuple[float, np.ndarray] | None = None
    for seed in [prior] if start_from is None else [prior, _pack(start_from)]:
        z, cost = _least_squares(residuals, np.clip(seed, low, high), low, high)
        if best is None or cost < best[0]:
            best = (cost, z)
    return _unpack(best[1]) if best and math.isfinite(best[0]) else None


def _least_squares(residuals, z, low, high, iterations: int = 25) -> tuple[np.ndarray, float]:
    """Levenberg-Marquardt with bounds. Small enough to avoid a scipy dependency."""
    r = residuals(z)
    cost = float(r @ r)
    damping = 1e-2
    for _ in range(iterations):
        jacobian = np.empty((len(r), len(z)))
        for j in range(len(z)):
            step = 1e-4 if z[j] + 1e-4 <= high[j] else -1e-4
            moved = z.copy()
            moved[j] += step
            jacobian[:, j] = (residuals(moved) - r) / step
        normal, gradient = jacobian.T @ jacobian, jacobian.T @ r
        improved = False
        for _ in range(6):
            delta = np.linalg.solve(normal + damping * np.diag(np.diag(normal) + 1e-9), -gradient)
            candidate = np.clip(z + np.clip(delta, -1, 1), low, high)
            r_new = residuals(candidate)
            cost_new = float(r_new @ r_new)
            if cost_new < cost:
                gain = (cost - cost_new) / cost
                z, r, cost = candidate, r_new, cost_new
                damping = max(damping / 4, 1e-6)
                improved = gain > 1e-4
                break
            damping *= 5
        if not improved:
            break
    return z, cost


def recent_error(series: Series, params: np.ndarray, now: int, hours: float = 18) -> float | None:
    """RMSE of forecasts one hour ahead over the last hours. None when too few can be judged."""
    first = now - int(hours * 12)
    starts = usable_starts(series, first, now - JUDGE_STEPS, every=3, steps=JUDGE_STEPS)
    if len(starts) < _MIN_JUDGED:
        return None
    error = simulate(params, series, starts, JUDGE_STEPS) - _measured(series, starts, JUDGE_STEPS)
    return float(np.sqrt(np.mean(error**2)))


def recent_bias(series: Series, params: np.ndarray, now: int) -> np.ndarray:
    """Signed error (measured minus forecast) per step ahead over the last hours, added to new forecasts."""
    judged_from = now - int(_BIAS_HOURS * 12)
    first = max(WARMUP_STEPS, judged_from - FIT_STEPS)
    bias = np.zeros(FIT_STEPS)
    missing = np.isnan(series.room) | np.isnan(series.outdoor) | np.isnan(series.heat) | series.disturbed
    gaps = np.r_[0, np.cumsum(missing)]
    starts = np.arange(first, now, 2)
    starts = starts[gaps[now + 1] == gaps[starts - WARMUP_STEPS]]
    if len(starts) < _MIN_JUDGED:
        return bias
    future = np.zeros(FIT_STEPS)  # simulated along with the rest, never used: only known outcomes are judged below
    padded = replace(
        series,
        room=np.r_[series.room[: now + 1], future],
        outdoor=np.r_[series.outdoor[: now + 1], future],
        heat=np.r_[series.heat[: now + 1], future],
        sun=np.r_[series.sun[: now + 1], future],
    )
    forecast = simulate(params, padded, starts, FIT_STEPS)
    for h in range(FIT_STEPS):
        target = starts + h + 1
        known = (target <= now) & (target >= judged_from)
        if known.sum() >= _MIN_JUDGED:
            error = series.room[target[known]] - forecast[known, h]
            weight = 0.5 ** ((now - target[known]) * DT / _BIAS_HALF_LIFE)
            bias[h] = float(np.sum(error * weight) / np.sum(weight))
        elif h:
            bias[h] = bias[h - 1]
    return np.clip(bias, -_BIAS_MAX, _BIAS_MAX)


def forecast_plans(
    series: Series, params: np.ndarray, now: int, plans: np.ndarray, future_sun: np.ndarray
) -> np.ndarray:
    """Room temperature for every heating plan (n, steps), as (n, steps + 1) starting with the temperature now."""
    n, steps = plans.shape
    lo = now - WARMUP_STEPS
    window = Series(
        time=np.zeros(WARMUP_STEPS + 1 + steps),
        room=np.r_[series.room[lo : now + 1], np.full(steps, np.nan)],
        outdoor=np.r_[series.outdoor[lo : now + 1], np.full(steps, series.outdoor[now])],
        heat=np.r_[series.heat[lo : now + 1], np.zeros(steps)],
        disturbed=np.zeros(WARMUP_STEPS + 1 + steps, bool),
        sun=np.r_[series.sun[lo : now + 1], future_sun],
    )
    forecast = simulate(params, window, np.array([WARMUP_STEPS]), steps, plans)
    bias = recent_bias(series, params, now)
    correction = np.r_[bias, np.full(max(0, steps - FIT_STEPS), bias[-1])][:steps]
    return np.hstack([np.full((n, 1), series.room[now]), forecast + correction])


def can_forecast(series: Series, now: int) -> bool:
    """True when the last six hours are complete enough to start a forecast."""
    if now < WARMUP_STEPS:
        return False
    part = slice(now - WARMUP_STEPS, now + 1)
    return not (
        np.isnan(series.room[part]).any() or np.isnan(series.outdoor[part]).any() or np.isnan(series.heat[part]).any()
    )
