"""Degraded mode of the actuator nodes, ported from firmware/lib/serre_logic/src/degraded.h
(docs/18 C4, S2): hourly watering and ventilation, NFT circulation cycles, frost protection,
absent controller, values received over MQTT forgotten when too old.

Same names and integer arithmetic as the header (millis() wraps at 2**32), checked against
the vectors of the Unity tests (firmware/test/test_logic/degraded_vectors.json).
"""

import math
from dataclasses import dataclass

_U32 = 1 << 32


@dataclass(frozen=True)
class DegradedPlan:
    water_hours: tuple[int, ...]
    water_s: int
    vent_from_h: int
    vent_to_h: int
    vent_min: int
    cycle_s: int = 0  # period of the circulation cycles (0: none)
    cycle_on_s: int = 0  # on at the start of each period


def degraded_water(p: DegradedPlan, hour: int, minute: int, second: int) -> bool:
    return hour in p.water_hours and minute * 60 + second < p.water_s


def degraded_vent(p: DegradedPlan, hour: int, minute: int) -> bool:
    return p.vent_from_h <= hour < p.vent_to_h and minute < p.vent_min


def degraded_cycle(p: DegradedPlan, since_s: int) -> bool:
    return p.cycle_s > 0 and since_s % p.cycle_s < p.cycle_on_s


class ControllerWatch:
    """Absent controller: not `online` for more than `limit_ms` (offline, never heard since
    the start, or unknown because the node lost the broker), or `online` but frozen: no new
    counters on `serre/pi-controller/sante` for more than `limit_ms`, once counters were heard
    since the start of the node. `key` identifies a counters message (the firmware hashes the
    payload): the retained one given again at reconnection is not a new beat."""

    def __init__(self) -> None:
        self.online = False
        self.not_online_since_ms = 0
        self.beating = False
        self.beat_key = 0
        self.beat_ms = 0

    def begin(self, now_ms: int) -> None:
        self.online, self.not_online_since_ms = False, now_ms % _U32
        self.beating = False

    def on_status(self, is_online: bool, now_ms: int) -> None:
        if is_online:
            if not self.online:
                self.beat_ms = now_ms % _U32
            self.online = True
        elif self.online:
            self.online, self.not_online_since_ms = False, now_ms % _U32

    def on_sante(self, key: int, now_ms: int) -> None:
        if self.beating and key == self.beat_key:
            return
        self.beating, self.beat_key, self.beat_ms = True, key, now_ms % _U32

    def on_broker_lost(self, lost_at_ms: int) -> None:
        if self.online:
            self.online, self.not_online_since_ms = False, lost_at_ms % _U32

    def silent(self, now_ms: int, limit_ms: int) -> bool:
        return self.online and self.beating and (now_ms - self.beat_ms) % _U32 > limit_ms

    def lost(self, now_ms: int, limit_ms: int) -> bool:
        if not self.online:
            return (now_ms - self.not_online_since_ms) % _U32 > limit_ms
        return self.silent(now_ms, limit_ms)


@dataclass(frozen=True)
class FrostPlan:
    below_c: float
    hysteresis_c: float
    max_on_s: int
    rest_s: int


@dataclass
class FrostState:
    on: bool = False
    resting: bool = False  # forced stop after `max_on_s` of heating
    since_s: int = 0  # last change (seconds since the start of the degraded mode)


def frost_step(p: FrostPlan, s: FrostState, temp_c: float | None, now_s: int) -> bool:
    """Wanted state of the heater at `now_s`; `s` is updated (FrostState() at each entry in
    the degraded mode). `temp_c` None or NaN: unknown, heater off."""
    unknown = temp_c is None or math.isnan(temp_c)
    if s.on:
        if now_s - s.since_s >= p.max_on_s:
            s.on, s.resting, s.since_s = False, True, now_s
        elif unknown or temp_c >= p.below_c + p.hysteresis_c:
            s.on, s.resting, s.since_s = False, False, now_s
        return s.on
    if s.resting:
        if now_s - s.since_s < p.rest_s:
            return False
        s.resting = False
    if not unknown and temp_c < p.below_c:
        s.on, s.resting, s.since_s = True, False, now_s
    return s.on


def fresh_value(value: float | None, received_ms: int, now_ms: int, max_age_ms: int):
    """The value, or None when received more than `max_age_ms` ago."""
    return None if (now_ms - received_ms) % _U32 > max_age_ms else value


# --- the constants of firmware/include/node_config.h (checked by tests/test_sim_degraded.py) --

CONTROLLER_NODE = "pi-controller"  # CONTROLLER_STATUS_TOPIC = serre/<this>/status
TZ = "Europe/Paris"  # TZ_POSIX of secrets.h: local time of the hourly plan
MQTT_LOST_MS = 120_000  # MQTT_LOST_DEGRADED_MS
CONTROLLER_LOST_MS = 120_000
VALUE_MAX_AGE_MS = 300_000  # MQTT_VALUE_MAX_AGE_MS: niveau_cuve and temperature received
TANK_MIN_PCT = 10.0  # TANK_MIN_PCT: pumps off under this niveau_cuve received by MQTT
FROST = FrostPlan(below_c=5.0, hysteresis_c=1.0, max_on_s=1800, rest_s=600)  # FROST_*
PLANS = {  # DEGRADED_*, compiled with ACTUATORS_Z1 (soil) and ACTUATORS_Z2 (NFT)
    "z1": DegradedPlan((7, 13, 19), 30, 10, 18, 10),
    "z2": DegradedPlan((7, 13, 19), 0, 10, 18, 10, cycle_s=1800, cycle_on_s=900),
}
