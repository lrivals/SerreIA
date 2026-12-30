"""Emulated ESP32 nodes (docs/06 §1.3, §3): same topics, payloads and local logic as the
firmware, so the controller cannot tell the simulator from the real greenhouse.

- sensor nodes: a reading every 30 s, sensor noise, physical range → `qualite`;
- radar (in the air node): `presence` on every change and every 30 s;
- actuator node: `serre/<zone>/cmd/#` → `etat/` (retained) on change; pump commands
  without `duree_s` or beyond the firmware maximum are refused; pumps cut at the deadline
  and forbidden when the tank is empty (local float switch, independent of the Pi); the
  heating always has a deadline, the firmware maximum at most; a command whose `ts` is more
  than 60 s old is refused as « périmée » (docs/18 M3: the simulated clock is always
  synchronised, an "off" is always applied); degraded mode of degraded.h (sim/degraded.py,
  docs/18 C4, S2) when the node has lost the broker for more than 2 min, or when the
  controller has not been `online` for more than 2 min (if `watch_controller`): hourly
  watering and ventilation, NFT cycles, frost protection on the zone temperature;
- camera (`camera_service` + classifier): a `VisionResult` every 10 min and on
  `serre/<zone>/cmd/capture`, one detection per visible emplacement, healthy unless a
  `maladie:` fault puts a class on it. No image: the classification is given.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from common.mqtt import (
    PHYSICAL_RANGE,
    Actuator,
    ActuatorState,
    Command,
    Detection,
    SensorReading,
    SensorType,
    VisionResult,
    decode,
    parse_topic,
    quality,
    sensor_topic,
    state_topic,
    vision_topic,
)

from . import degraded as dg
from .faults import Faults

log = logging.getLogger(__name__)

PERIOD_S = 30.0
NOISE = {
    SensorType.TEMPERATURE: 0.1,
    SensorType.TEMPERATURE_EXT: 0.1,
    SensorType.HUMIDITE: 0.8,
    SensorType.CO2: 10.0,
    SensorType.LUX: 0.02,
    SensorType.PRESSION: 0.1,
    SensorType.PH: 0.01,
    SensorType.EC: 0.01,
    SensorType.TEMP_EAU: 0.1,
    SensorType.NIVEAU_CUVE: 0.5,
    SensorType.HUMIDITE_SOL: 0.5,
    SensorType.PRESENCE: 0.0,
}
RELATIVE = {SensorType.LUX}
CLAMPED = {
    SensorType.HUMIDITE,
    SensorType.HUMIDITE_SOL,
    SensorType.NIVEAU_CUVE,
    SensorType.LUX,
    SensorType.CO2,
}
FLOAT_SWITCH_MIN = 5.0  # % : the float switch of the actuator node opens below
PUMP_MAX_S = 1800.0  # firmware limit (MAX_PUMP_S in firmware/include/node_config.h)
DOSE_MAX_S = 30.0  # same for the dosing pumps (MAX_DOSE_S)
HEAT_MAX_S = 7200.0  # longest heating without a new order (MAX_HEAT_S, idem)
CMD_MAX_AGE_S = 60.0  # older commands are refused (kMaxCommandAgeS in serre_logic/command.h)
DIGITS = {SensorType.PH: 2, SensorType.EC: 2, SensorType.PRESENCE: 0}


@dataclass
class SensorNode:
    id: str
    zone: str
    sensors: list[tuple[SensorType, str | None]]
    period_s: float = PERIOD_S
    radar: bool = False
    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(0))
    _next: datetime | None = None
    _presence: float | None = None

    def poll(self, t: datetime, truth: dict, faults: Faults) -> list[tuple[str, SensorReading]]:
        if faults.disconnected(self.id, t):
            self._next = None
            return []
        out = []
        due = self._next is None or t >= self._next
        if due:
            self._next = t + timedelta(seconds=self.period_s)
        for sensor, emp in self.sensors:
            if (sensor, emp) not in truth:
                continue
            value = truth[(sensor, emp)]
            if sensor == SensorType.PRESENCE:
                if not due and value == self._presence:
                    continue
                self._presence = value
            elif not due:
                continue
            out.append(
                (sensor_topic(self.zone, sensor), self.reading(t, sensor, emp, value, faults))
            )
        return out

    def reading(self, t, sensor, emp, value, faults: Faults) -> SensorReading:
        rng = PHYSICAL_RANGE[sensor]
        sigma = NOISE[sensor] * (abs(value) if sensor in RELATIVE else 1.0)
        v = value + sigma * self.rng.standard_normal()
        if sensor in CLAMPED:  # a saturated sensor reads its bound, noise does not leave it
            v = min(rng.max, max(rng.min, v))
        v = round(faults.apply(self.zone, sensor, v, t), DIGITS.get(sensor, 1))
        return SensorReading(
            ts=t,
            noeud=self.id,
            valeur=v,
            unite=rng.unite,
            qualite=quality(sensor, v),
            emplacement=emp,
        )


@dataclass
class _Running:
    state: ActuatorState
    until: datetime | None = None


class ActuatorNode:
    """Actuators of one or several zones on one node (esp32-04 for z1, esp32-06 for z2)."""

    def __init__(
        self,
        id: str,
        zones: dict[str, list[Actuator]],
        pump_max_s: float = PUMP_MAX_S,
        watch_controller: bool = True,
    ):
        self.id, self.zones, self.pump_max_s = id, zones, pump_max_s
        self.running: dict[tuple[str, Actuator], _Running] = {}
        self.outbox: list[tuple[str, ActuatorState]] = []
        self.refused: list[tuple[str, str]] = []
        self.tank: dict[str, float] = {}  # zone -> tank level seen by the local float switch
        # zone -> (niveau_cuve %, reception ms): backup of the float switch (tankEmpty())
        self.tank_mqtt: dict[str, tuple[float, int]] = {}
        # degraded mode (degraded.h): the plan compiled for the node of the first zone
        self.plan = dg.PLANS.get(next(iter(zones), "z1"), dg.PLANS["z1"])
        self.tz = ZoneInfo(dg.TZ)
        self.watch_controller = watch_controller
        self.watch = dg.ControllerWatch()
        self.connected = True  # to the broker (sim.faults `deconnexion:<id>`)
        self.t0: datetime | None = None  # boot: origin of millis()
        self.last_connected: datetime | None = None
        self.degraded_since: datetime | None = None
        self.temp: dict[str, tuple[float, int]] = {}  # zone -> (T°, reception ms)
        self.frost: dict[str, dg.FrostState] = {}
        self.degraded_log: list[tuple[datetime, str]] = []  # (t, "entree: cause" / "sortie")

    def _ms(self, t: datetime) -> int:
        return int((t - self.t0).total_seconds() * 1000)

    def topics(self) -> list[str]:
        return [f"serre/{z}/cmd/#" for z in self.zones]

    def level(self, zone: str, actuator: Actuator) -> float:
        r = self.running.get((zone, actuator))
        if r is None or r.state.action == "off":
            return 0.0
        return 1.0 if r.state.action == "on" else (r.state.valeur or 0) / 100

    def levels(self, zone: str) -> dict[str, float]:
        return {a: self.level(zone, a) for a in self.zones.get(zone, [])}

    def _set(self, zone: str, a: Actuator, state: ActuatorState, until: datetime | None) -> None:
        prev = self.running.get((zone, a))
        self.running[(zone, a)] = _Running(state, until)
        if prev is None or (prev.state.action, prev.state.valeur) != (state.action, state.valeur):
            self.outbox.append((state_topic(zone, a), state))

    def start(self, t: datetime) -> None:
        """Boot: every actuator off (retained etat/)."""
        self.t0 = self.last_connected = t
        self.watch.begin(0)
        for zone, acts in self.zones.items():
            for a in acts:
                self._set(zone, a, ActuatorState(ts=t, action="off"), None)

    def on_status(self, online: bool, t: datetime) -> None:
        """`serre/pi-controller/status` (retained, LWT `offline`)."""
        if self.connected:
            self.watch.on_status(online, self._ms(t))

    def on_sante(self, key: int, t: datetime) -> None:
        """onControllerSante(): counters of the controller, its beat (docs/18 C4); `key`
        identifies the message, as the hash of the payload does in the firmware."""
        if self.connected:
            self.watch.on_sante(key, self._ms(t))

    def on_reading(self, zone: str, sensor: SensorType, r: SensorReading, t: datetime) -> None:
        """onReading(): temperature of a zone of the node (frost protection of the degraded
        mode) and its niveau_cuve (backup of the float switch); readings in error ignored."""
        if not self.connected or zone not in self.zones or r.qualite == "erreur":
            return
        if sensor == SensorType.TEMPERATURE:
            self.temp[zone] = (r.valeur, self._ms(t))
        elif sensor == SensorType.NIVEAU_CUVE:
            self.tank_mqtt[zone] = (r.valeur, self._ms(t))

    def tank_empty(self, zone: str, t: datetime) -> bool:
        """tankEmpty() of the firmware: the local float switch open, or a niveau_cuve received
        less than VALUE_MAX_AGE_MS ago under TANK_MIN_PCT (an old one is forgotten)."""
        if self.tank.get(zone, 100.0) < FLOAT_SWITCH_MIN:
            return True
        if zone not in self.tank_mqtt:  # never received (also before start())
            return False
        value, at = self.tank_mqtt[zone]
        pct = dg.fresh_value(value, at, self._ms(t), dg.VALUE_MAX_AGE_MS)
        return pct is not None and pct < dg.TANK_MIN_PCT

    def on_command(self, topic: str, payload: bytes, t: datetime) -> None:
        parsed = parse_topic(topic)
        if parsed.subject == "capture" or not self.connected:
            return
        zone, a = parsed.scope, Actuator(parsed.subject)
        if a not in self.zones.get(zone, []):
            return
        try:
            cmd: Command = decode(topic, payload)
        except ValueError as e:  # e.g. a pump without duree_s: refused, as the firmware does
            self.refused.append((topic, str(e)))
            log.warning("%s : commande refusée %s (%s)", self.id, topic, e)
            return
        if self.degraded_since is not None:  # the `online` status precedes the commands
            return
        if cmd.action == "off":
            self._set(zone, a, ActuatorState(ts=t, action="off"), None)
            return
        age_s = (t - cmd.ts).total_seconds()
        if age_s > CMD_MAX_AGE_S:
            self.refused.append((topic, "périmée"))
            log.warning("%s : commande refusée %s (périmée de %.0f s)", self.id, topic, age_s)
            return
        if a.is_pump:
            max_s = min(self.pump_max_s, DOSE_MAX_S) if a.is_dosing else self.pump_max_s
            if cmd.duree_s > max_s:
                self.refused.append((topic, f"duree_s > {max_s:g}"))
                return
            if self.tank_empty(zone, t):
                self.refused.append((topic, "cuve vide"))
                return
        duree_s = cmd.duree_s
        if a == Actuator.CHAUFFAGE:
            duree_s = min(duree_s or HEAT_MAX_S, HEAT_MAX_S)
        until = t + timedelta(seconds=duree_s) if duree_s else None
        self._set(zone, a, ActuatorState(ts=t, action=cmd.action, valeur=cmd.valeur), until)

    def step(self, t: datetime) -> None:
        for (zone, a), r in list(self.running.items()):
            if r.state.action == "off":
                continue
            empty = a.is_pump and self.tank_empty(zone, t)
            if (r.until is not None and t >= r.until) or empty:
                self._set(zone, a, ActuatorState(ts=t, action="off"), None)
        self._degraded(t)

    def _all_off(self, t: datetime) -> None:
        for zone, acts in self.zones.items():
            for a in acts:
                self._set(zone, a, ActuatorState(ts=t, action="off"), None)

    def _degraded(self, t: datetime) -> None:
        """degradedMode() of firmware/src/actionneurs/main.cpp."""
        now = self._ms(t)
        if self.connected:
            self.last_connected = t
        else:
            self.watch.on_broker_lost(self._ms(self.last_connected))
        mqtt_lost = self._ms(t) - self._ms(self.last_connected) > dg.MQTT_LOST_MS
        ctl_lost = self.watch_controller and self.watch.lost(now, dg.CONTROLLER_LOST_MS)
        if (mqtt_lost or ctl_lost) and self.degraded_since is None:
            self.degraded_since = t
            if mqtt_lost:
                cause = "perte MQTT"
            elif self.watch.silent(now, dg.CONTROLLER_LOST_MS):
                cause = "contrôleur muet"
            else:
                cause = "contrôleur absent"
            self.degraded_log.append((t, f"entree: {cause}"))
            log.warning("%s : %s > 2 min, mode dégradé", self.id, cause)
            self._all_off(t)
            self.frost = {}
        elif not (mqtt_lost or ctl_lost) and self.degraded_since is not None:
            self.degraded_since = None
            self.degraded_log.append((t, "sortie"))
            log.info("%s : fin du mode dégradé", self.id)
            self._all_off(t)
        if self.degraded_since is None:
            return
        since_s = int((t - self.degraded_since).total_seconds())
        local = t.astimezone(self.tz)
        water = dg.degraded_cycle(self.plan, since_s) or dg.degraded_water(
            self.plan, local.hour, local.minute, local.second
        )
        vent = dg.degraded_vent(self.plan, local.hour, local.minute)
        for zone, acts in self.zones.items():
            for a in acts:
                until = None
                if a == Actuator.POMPE_NUTRI:
                    want = water and not self.tank_empty(zone, t)
                elif a == Actuator.VENTILO:
                    want = vent
                elif a == Actuator.CHAUFFAGE:
                    value, at = self.temp.get(zone, (None, 0))
                    temp = dg.fresh_value(value, at, now, dg.VALUE_MAX_AGE_MS)
                    want = dg.frost_step(
                        dg.FROST, self.frost.setdefault(zone, dg.FrostState()), temp, since_s
                    )
                    until = t + timedelta(seconds=dg.FROST.max_on_s + 5)
                else:
                    want = False
                on = self.level(zone, a) > 0
                if want and not on:
                    pwm = a in (Actuator.VENTILO, Actuator.LED)
                    state = ActuatorState(
                        ts=t, action="pwm" if pwm else "on", valeur=100.0 if pwm else None
                    )
                    self._set(zone, a, state, until)
                elif not want and on:
                    self._set(zone, a, ActuatorState(ts=t, action="off"), None)

    def drain(self) -> list[tuple[str, ActuatorState]]:
        out, self.outbox = self.outbox, []
        return out


CAPTURE_PERIOD_S = 600.0
SURFACE_PX = 50_000


@dataclass
class SimCamera:
    """`regions`: emplacement -> its [x, y, w, h] region (None: the whole image);
    `especes`: species of the plant of each emplacement."""

    id: str
    zone: str
    regions: dict[str, tuple[float, float, float, float] | None]
    especes: dict[str, str]
    period_s: float = CAPTURE_PERIOD_S
    modele: str = "sim-clf"
    _next: datetime | None = None
    requested: bool = False

    def poll(self, t: datetime, faults: Faults) -> list[tuple[str, VisionResult]]:
        if not self.requested and self._next is not None and t < self._next:
            return []
        self.requested = False
        self._next = t + timedelta(seconds=self.period_s)
        return [(vision_topic(self.zone, self.id), self.capture(t, faults))]

    def capture(self, t: datetime, faults: Faults) -> VisionResult:
        detections, anomaly, surface = [], 0.1, SURFACE_PX * len(self.regions)
        for emp, region in self.regions.items():
            bbox = None
            if region is not None:
                x, y, w, h = region
                bbox = (x + w / 4, y + h / 4, w / 2, h / 2)
            classe = faults.disease(emp, t)
            espece = self.especes.get(emp, "inconnu")
            if classe is None:
                d = Detection(
                    bbox=bbox,
                    espece=espece,
                    espece_conf=0.95,
                    sante="sain",
                    sante_conf=0.95,
                    classe=f"{espece}/sain/sain",
                    classe_conf=0.93,
                )
            else:
                d = Detection(
                    bbox=bbox,
                    espece=classe.split("/")[0],
                    espece_conf=0.95,
                    sante="anormal",
                    sante_conf=0.9,
                    classe=classe,
                    classe_conf=0.85,
                )
                anomaly, surface = 0.6, surface - SURFACE_PX // 10
            detections.append(d)
        return VisionResult(
            ts=t,
            camera=self.id,
            image_id=f"{self.id}-{t:%Y%m%dT%H%M%S}",
            modele=self.modele,
            detections=detections,
            score_anomalie=anomaly,
            surface_verte_px=surface,
        )
