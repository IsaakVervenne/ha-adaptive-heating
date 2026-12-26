"""Model against rules in several simulated rooms. Run with `python -m tests.compare [days]`."""

from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .closed_loop import COMFORT, Result, new_engine, run
from .house import House

HOUSES = {
    "ordinary room": {},
    "strong radiator": {"heater": 1.8},
    "weak radiator": {"heater": 0.45},
    "leaky and cold": {"leak": 1.8, "outdoor_mean": -2.0},
    "mild weather": {"outdoor_mean": 10.0},
}
LEARNING_DAYS = 4


def scores(result: Result, days: float) -> dict[str, float]:
    """Per day, after the learning days."""
    rows = result.between(LEARNING_DAYS, days)
    room, target = np.array(result.room)[rows], np.array(result.target)[rows]
    comfort = target == COMFORT
    per_day = 5 / 60 / (days - LEARNING_DAYS)
    first = np.flatnonzero(comfort & ~np.r_[True, comfort[:-1]])
    return {
        "cold": float(np.clip(target - 0.3 - room, 0, None)[comfort].sum() * per_day),
        "hot": float(np.clip(room - COMFORT - 0.3, 0, None).sum() * per_day),
        "start": float((room[first] - COMFORT).mean()),
        "heating": float(np.sum(np.array(result.heat)[rows]) * per_day),
        "switches": len([t for t in result.switches if t >= result.time[rows[0]]]) / 2 / (days - LEARNING_DAYS),
        "model": float(np.mean([result.source[i] == "model" for i in rows])),
        "error": float(np.mean([e for i in rows if (e := result.errors[i]) is not None] or [0])),
    }


def _case(case: tuple[str, bool, int, float]) -> tuple[str, bool, dict[str, float], list[float]]:
    name, use_model, seed, days = case
    engine = new_engine()
    engine.use_model = use_model
    result = run(engine, House(**HOUSES[name], seed=seed), days, learn_model=use_model)
    params = [] if engine.params is None else [round(float(p), 2) for p in engine.params]
    return name, use_model, scores(result, days), params


def main() -> None:
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 10
    seeds = range(1, 1 + (int(sys.argv[2]) if len(sys.argv) > 2 else 1))
    cases = [(name, use, seed, days) for name in HOUSES for seed in seeds for use in (False, True)]
    print(
        "room, control | K·h/day too cold | K·h/day too warm | K at start of comfort | hours on | burns | model steers"
    )
    with ProcessPoolExecutor(6) as pool:
        done = list(pool.map(_case, cases))
    for name in HOUSES:
        for use in (False, True):
            found = [s for n, u, s, _ in done if n == name and u == use]
            s = {key: np.mean([one[key] for one in found]) for key in found[0]}
            print(
                f"{name:16} {'model' if use else 'rules'} | {s['cold']:.2f} | {s['hot']:.2f} | {s['start']:+.2f} | "
                f"{s['heating']:.1f} | {s['switches']:.1f} | {s['model']:.0%} | error {s['error']:.2f}"
            )
    if len(seeds) == 1:
        for name, use, _, params in done:
            if use:
                print(name, params)


if __name__ == "__main__":
    main()
