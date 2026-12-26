"""A simulated room for the closed-loop tests. All numbers are invented.

It is deliberately not the room the model assumes: the boiler needs time to deliver, the radiator has water and metal,
the walls have two layers, clouds pass, people come and go, and the sensor is slow, noisy and rounded.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np

START = 1_736_121_600  # Monday 6 January 2025, 00:00 UTC
LATITUDE, LONGITUDE = 52.0, 5.0


@dataclass
class House:
    """Advance with `step`, read with `sensor` and `outdoor`."""

    room: float = 17.0
    heater: float = 1.0  # 1 warms the room by almost 2 K/h with 0.3 K of after-heat, 0.4 is undersized
    leak: float = 1.0
    outdoor_mean: float = 4.0
    seed: int = 1
    time: float = START
    water: float = field(init=False)
    metal: float = field(init=False)
    plaster: float = field(init=False)
    brick: float = field(init=False)
    measured: float = field(init=False)
    window_open: bool = False

    def __post_init__(self) -> None:
        self.water = self.metal = self.plaster = self.measured = self.room
        self.brick = self.room - 1
        self._random = np.random.default_rng(self.seed)
        self._cloud = 0.5
        self._gain = 0.0

    @property
    def outdoor(self) -> float:
        """A daily wave plus slow weather."""
        day = (self.time - START) / 86400
        daily = 3 * math.cos(2 * math.pi * (day - 0.625))
        return round(self.outdoor_mean + daily + 2 * math.sin(2 * math.pi * day / 5.3), 1)

    @property
    def sensor(self) -> float:
        """What a cheap sensor reports."""
        return round(float(self.measured + self._random.normal(0, 0.03)), 1)

    def step(self, heat: bool, seconds: int = 60) -> None:
        """Move on by one minute."""
        dt = seconds / 3600
        self.time += seconds
        if self._random.random() < dt * 2:
            self._cloud = self._random.uniform(0, 1)
            self._gain = self._random.choice([0.0, 0.1, 0.3])
        hour = (self.time % 86400) / 3600
        sun = max(0.0, math.sin(math.pi * (hour - 8) / 9)) * (1 - self._cloud) * 0.8 if 8 < hour < 17 else 0.0
        supply = 60.0 if heat else self.water
        self.water += dt * ((supply - self.water) * 6 - (self.water - self.metal) * 4)
        self.metal += dt * ((self.water - self.metal) * 4 - (self.metal - self.room) * 0.8)
        loss = 0.08 * self.leak + (2.5 if self.window_open else 0)
        self.room += dt * (
            self.heater * 0.15 * (self.metal - self.room)
            - 1.0 * (self.room - self.plaster)
            - loss * (self.room - self.outdoor)
            + sun
            + self._gain
        )
        self.plaster += dt * (0.3 * (self.room - self.plaster) - 0.08 * (self.plaster - self.brick))
        self.brick += dt * (0.02 * (self.plaster - self.brick) - 0.002 * (self.brick - self.outdoor))
        self.measured += dt * 8 * (self.room - self.measured)
