# Design note

## Where this comes from

It started as the heating of a student room, where one on/off boiler warms more than one room and a stepper motor turns
the knob of its wall thermostat. That control grew in Home Assistant automations, templates and a Python script, and
ended up with four parts:

1. **What is wanted:** a week schedule, who is home, manual changes, one-off changes for a day, and which room counts.
2. **When to burn:** a small thermal model per room, fitted every night on the last ten days. Every five minutes a
   planner tries a few hundred burns (start time and length) on that model and picks the cheapest one.
3. **A fallback:** if the plan is missing, or the model predicted the last hours badly, simple rules take over. Those
   rules learn too: how fast the room warms up, and how far it keeps rising after the boiler stops.
4. **Safety that always wins:** no usable sensor, another room too hot, a sudden temperature drop, minimum on and off
   times, and a watchdog.

## What was specific to that house and is left out

| In the original | Here |
|---|---|
| Stepper on a thermostat knob, fixed setpoints | Any `switch`, `input_boolean`, `number`, `input_number` or `climate` |
| Weighted mix of several cheap sensors | One room sensor and an optional backup. Combine sensors with a Home Assistant helper |
| Settings per person | A list of people or presence sensors, one away temperature |
| Choosing which of two rooms controls the boiler | One control room per entry, plus optional rooms that may not get too hot |
| Which radiators are open and other extra model inputs | Left out. A slow correction term absorbs heat the model cannot explain |
| Evening mode, one-off day changes, radiator planning | Left out. The schedule helper and a manual target cover most of it |

## Form: a custom integration

A blueprint cannot fit a model or keep state. A package of YAML helpers is what the original was: the main automation had
more than a hundred template variables and could only be tested on the real heating. An integration gives a setup dialog,
stored state, translations, and code that can be tested without a house.

## Parts

| File | Task | Knows Home Assistant? |
|---|---|---|
| `model.py` | Thermal model: simulate, fit, judge its own forecasts | no |
| `planner.py` | Choose the cheapest burn on the model | no |
| `rules.py` | Fallback rules and what they learn | no |
| `controller.py` | One decision per run, safety checks last | no |
| `sample_log.py` | Five-minute log of room, outdoor and heating | no |
| `schedule.py` | Turn the schedule helper into targets for the next hours | no |
| `engine.py` | Ties the parts above together. The coordinator and the simulation both drive it | no |
| `coordinator.py` | Reads entities every minute, runs the engine, switches the heat source, stores state | yes |
| `history.py` | Fills the log from the recorder at first setup | yes |
| `climate.py`, `sensor.py`, `binary_sensor.py`, `switch.py` | Entities | yes |

The parts above `coordinator.py` take numbers and return numbers. That is what makes the closed-loop test possible: a simulated room, with
other physics than the model assumes, runs for days in seconds.

## The model

Three states on a five-minute grid: radiator charge `R` (0 to 1), room air `T`, walls and furniture `M`.

```
R' = (heat - R) / tau        tau is shorter while charging than while cooling down
T' = a*R - b*(T - M) - c*(T - T_outdoor) + s*sun + f + D
M' = g*(T - M)
```

`D` is a slowly changing correction for heat the model does not know about (people, cooking, a door left open). `R` is
why the plan can stop early: a warm radiator keeps heating the room after the boiler stops.

The fit minimises the error of two-hour forecasts, because that is what the planner needs. It is pulled gently towards
ordinary starting values, so with little data the model stays close to an average room.

Gaps of up to 30 minutes in the log, for example after a restart, are bridged with a straight line. The forecast can start
from such rows, but the fit and the judgement skip them.

## Decisions

- **The model has to earn control.** It steers only while its one-hour forecasts over the last 18 hours are good enough.
- **Observe first.** A new entry switches nothing until its `Control heating` switch is turned on. In the meantime it learns from
  whatever controls the heating now.
- **Its own log, not the recorder.** The recorder may exclude entities or keep only a few days. It is used once, at setup,
  to start from existing history.
- **Off is the safe state**, because the heat source is assumed to be a burner. Frost protection must come from the
  heating system itself. The README says so.
