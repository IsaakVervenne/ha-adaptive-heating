# Adaptive Heating

A Home Assistant integration that heats one room with one on/off heat source, such as a boiler relay, a smart plug or
the setpoint of a wall thermostat. It learns how fast the room warms up and how long the radiator keeps giving off heat
after the burner stops. With that it plans each burn, so that the room is warm when your schedule says so and does not
overshoot afterwards.

It is for people with a single heat source and one room that decides, for example a student room, a studio or a small
flat with an old thermostat.

![Dashboard with the thermostat, the status "Burn planned later", the next burn in 45 minutes and a day of room temperature](docs/images/dashboard.png)

*Invented data from the simulated room in this repository.*

> [!WARNING]
> This is a first version. It is tested in simulation and in a test installation of Home Assistant, and has not yet
> controlled a real heating system. It does not replace the safety devices of a heating system. Read
> [Safety](#safety) before you let it switch anything.

## Other integrations to consider first

Several integrations learn how a room heats up, and most people are better served by one of these:

- [RoomMind](https://github.com/snazzybean/roommind) has a learned model per room, preheating, residual heat, solar
  gain, cooling, a shared boiler and its own panel. Choose it for several rooms, radiator valves or air conditioning.
- [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat) is a mature thermostat with many options
  for presence, windows and power limits.
- [Better Thermostat](https://github.com/KartoffelToby/better_thermostat) improves smart radiator valves with an
  external sensor.
- [Intelligent Heating Pilot](https://github.com/RastaChaum/Intelligent-Heating-Pilot) starts the thermostat and
  scheduler you already have at the right time.
- [Thermocast](https://github.com/drumtorben/thermocast) plans heating blocks for boilers that are too large.

Adaptive Heating does less than RoomMind. It is a small setup for one on/off source: you pick a sensor, a source and a
schedule. Like Thermocast, it only observes until you give it control. The model steers only while its recent forecasts
were good, and one sensor tells in plain words why it heats or waits.

## Installation

You need Home Assistant 2026.10 or newer.

**Home Assistant 2026.11 and newer:** go to **Settings > Marketplace**, select **Add from link**, enter
`https://github.com/IsaakVervenne/ha-adaptive-heating` and install it.

**Home Assistant 2026.10 with HACS:** open the three-dot menu in HACS, select **Custom repositories**, add the same link
with type **Integration**, download it and restart Home Assistant.

**By hand:** copy `custom_components/adaptive_heating` to the `custom_components` folder of your configuration and restart
Home Assistant.

## First use

1. Make a schedule helper under **Settings > Devices & services > Helpers**. Its blocks are the hours in which you want
   comfort. A block can have its own temperature in °C: put `temperature: 21` in its additional data. Values outside 7 to
   25 are ignored.
2. Add **Adaptive Heating** under **Settings > Devices & services**. Pick the room sensor, the heat source, the schedule
   and an outdoor sensor or weather entity. For a thermostat or a number, also tell what "on" and "off" mean, for
   example 28 °C and 8 °C. Both must lie within the range that the entity accepts. Many thermostats start at 7 °C.
3. Set your temperatures with the gear icon of the integration. The defaults are 20 °C comfort, 17 °C economy and 15 °C
   away.
4. Watch the **Heat demand** and **Status** entities for a few days. Nothing is switched yet, and your present control
   keeps working. If the recorder has a history of these entities, the integration learns from the last ten days at once.
5. Turn off your old heating automation and turn on **Control heating**.

The status says **Decided by: Rules** at first. It changes to **Model** when there is a model whose forecasts of the
last 18 hours were good enough. With some days of history this can happen within minutes. Otherwise it takes at least a
day of normal heating.

### Entities

| Entity | Meaning |
|---|---|
| Thermostat | Target and room temperature. A target set by hand holds until the next change of the schedule, or until everybody has left |
| Control heating | Off means observe only |
| Status | Why it heats or not: preheating, burn planned later, window open, sensor is stuck and so on |
| Next burn | Planned start, when the model decides |
| Heat demand | What it wants, also while observing |
| Problem | On when a sensor, the heat source or the schedule needs attention. After 15 minutes it also appears under repairs |
| Use the model | Off means rules only |
| Decided by, Model error, Warm-up rate, After-heat | Diagnostics |

### Settings

Everything is set in the UI, in °C and minutes. The entities can be changed later with **Reconfigure**.

| Setting | Default | Meaning |
|---|---|---|
| Allowed below and above target | 0.3 K | Smaller means more starts of the burner |
| Longest preheating | 180 min | How long before a block it may start |
| Always off from | 25 °C | Limit for the room, whatever is wanted |
| Too hot in another room | 24 °C | For the optional sensors of other rooms on the same boiler |
| Oldest usable measurement | 120 min | A sensor that is silent for longer counts as missing |
| Shortest burn, shortest pause | 10 min | Protects the burner |
| Longest burn | 360 min | A pause of 30 minutes follows |
| Repeat the on command | never | For a device with its own auto-off timer |
| Largest model error | 0.35 K | Above this the rules take over |

## Safety

The integration treats "off" as the safe state. It turns the heat source off in these cases:

- The room sensor has been unavailable for five minutes. A sensor that goes silent without becoming unavailable, for
  example with an empty battery, counts as missing only after the **Oldest usable measurement**, which is 120 minutes by
  default. Lower it if your sensor reports often.
- The room temperature does not change during two hours of heating, added up over the burns.
- The room or another chosen room is too hot, a window is open, or a burn has lasted too long.
- An error occurs in the integration, you turn off **Control heating**, or the integration is unloaded.
- Home Assistant shuts down normally. The command is sent before other integrations disconnect, but a slow device can
  still miss it.

If the heat source does not follow a command, the command is repeated every minute and reported as a problem. This goes on
after you turn off **Control heating**, until the source reports that it is off. When the integration is unloaded it tries
three times and leaves a warning under repairs if the source still seems on. The same happens when its start fails. After
a command for off that failed, it does not ask for heat again until the source is off. When a device returns after an
outage, it is corrected immediately. A missing sensor in another room is reported, but does not stop the heating.

A thermostat or number refuses a setting outside its own range. The setup dialog does not accept such a setting. The range
is also checked before every command for on, because it can change or be unknown during setup. If the setting for on or off
is not possible, heating is not turned on, the source gets the nearest setting it accepts for off, and **Problem** reports
it. Choose other settings with **Reconfigure**. If a thermostat refuses the setting for off for another reason, its mode is
set to off when it has one. It then gives no frost protection until the next burn.

Some risks remain that software in Home Assistant cannot cover:

- If Home Assistant crashes or loses its connection during a burn, a plain switch stays on. Use a device with an auto-off
  timer, set it to for example 30 minutes, and let the integration repeat the on command every 10 minutes. Or keep a
  thermostat in series that limits the temperature.
- Frost protection must come from the heating system itself. The integration does heat a room below 7 °C, also with a window
  open, but only while it is in control, turned on and has a working sensor. If you control the setpoint of a thermostat, choose
  a low value that still protects against frost.
- Never use it to bypass the limiter, flame protection or pressure protection of a boiler. Leave work on a gas boiler or
  mains voltage to a professional.

## How it works

Every five minutes the integration stores the room temperature, the outdoor temperature and the share of time that the
heat was on. Every night it fits a small thermal model to the last two weeks, with the radiator, the air and the walls as
separate stores of heat. Before each decision, the model forecasts a few hundred possible burns and the cheapest one wins.
Being too cold, being too warm, heating time and starts of the burner all have a cost.

Simple rules take over while the model is missing or inaccurate. They learn the warm-up rate and the after-heat from
ordinary burns. The [design note](docs/design.md) has the equations and the reasons behind these choices.

### Results in simulation

`tests/house.py` simulates a room with other physics than the model assumes, including clouds, visitors and a noisy
sensor. The table gives the average of two simulated weather series over days 5 to 8. "Too cold" counts during comfort
hours, more than 0.3 K below the target. "Too warm" counts the whole day, more than 0.3 K above the comfort temperature.

| Simulated room | Too cold, rules | Too cold, model | Too warm, rules | Too warm, model |
|---|---|---|---|---|
| Ordinary | 0.04 | 0.01 | 0.16 | 0.11 |
| Strong radiator | 0.00 | 0.14 | 5.5 | 1.9 |
| Radiator too small | 1.7 | 2.1 | 0 | 0 |
| Leaky house in frost | 1.9 | 2.0 | 0 | 0 |
| Mild weather | 0.02 | 0.01 | 0.6 | 0.4 |

All values are in K·h per day. The model helps most when a strong radiator keeps heating after the burner stops. In an
ordinary room the rules are almost as good. Where the radiator is too small, the model leaves the room slightly colder
than the rules do, with about 4 % less heating time. These numbers compare two parts of this integration with each other.
They say nothing about other integrations or about energy savings in a real house.

## Limits

- It handles one room and one on/off source per entry. It has no cooling, no modulating control and no radiator valves.
- Two entries cannot share a heat source.
- Heat pumps and underfloor heating are too slow for its planning horizon of a few hours.
- A sensor that reports in coarse steps, such as 0.5 °C, can look stuck when the room warms up very slowly. Heating then
  stops until the value changes.
- It does not know the weather forecast. The outdoor temperature is assumed to stay the same for the next hours.
- Settings are in °C. Sensors in °F are converted. A thermostat in °F gets whole degrees: on is rounded down, off is
  rounded up.
- The automated tests run on Home Assistant 2026.10.4. Setup, options, a restart, the start of a burn and a failing
  sensor were also tried in a test installation of 2026.12.3 with a simulated room.

## Development

With [uv](https://docs.astral.sh/uv/) (checked on Linux):

```sh
git clone https://github.com/IsaakVervenne/ha-adaptive-heating
cd ha-adaptive-heating
uv run pytest -n auto
```

The first run downloads Python 3.14 and Home Assistant. `uv run python -m tests.compare 8 1 2` reproduces the table above.

Suggestions and bugs are welcome as [issues](https://github.com/IsaakVervenne/ha-adaptive-heating/issues), see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Background

Isaak Vervenne and Tobe Thieren made this. It started as the heating control of a student room, where a stepper motor
turns the knob of the wall thermostat. This repository is a new and more general version of that control, written with AI
coding agents (Claude Code). Isaak set the goals and limits and decides on the direction. A second agent reviewed the code
and the safety claims before publication.

[MIT licence](LICENSE)
