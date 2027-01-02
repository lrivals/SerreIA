"""What the controller knows of the greenhouse, built from the MQTT stream.

Latest readings (per emplacement for soil probes), real actuator states (`etat/`,
retained), node status, recent vision results and the rolling aggregates the rules use:
time above a humidity threshold, 12 h mean temperature, natural DLI of the day…

Node clocks (docs/18 M3): with a `clock`, the `ts` of every message of a node is compared to
the time the controller receives it. The node status (`online` / `offline`, the LWT) carries
no time, so the readings give the clock of the sensor nodes, and the `etat/` of the actuator
nodes give theirs; an `etat/` is retained, so an old one only tells that the node is not
ahead, and only an advance is kept from it.

Jump filter (docs/24 P5, L5-a): with `saut_max` (sensor -> largest plausible change in 30 s,
`securite.saut_max`), a reading that moves from the last accepted one by more than that,
scaled with the gap between them, is held in `suspects`: it is neither the latest value
nor in the history, so no rule uses it. The next reading confirms it when it stays near it
(both enter then), or drops it when it is back near the accepted value. Every held jump is
noted in `sauts`, for the alert of `safety.watch_zone`.
"""

from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from common.mqtt import (
    ActuatorState,
    SensorReading,
    SensorType,
    TopicKind,
    VisionResult,
    decode,
    parse_topic,
)

JUMP_PERIOD_S = 30.0  # `saut_max` is given for readings this far apart
HISTORY = timedelta(hours=26)  # forecast window (24 h) + margin
VISION_HISTORY = timedelta(hours=48)
Key = tuple[str, str | None]  # (sensor type, emplacement)


class Series:
    """History of one measure: (ts, value) points in the order they came.

    Only what the history needs (append, drop the oldest, read from either end), so that the
    three lists cannot get out of step. A late reading is not in time order: `_floor[i]` is the
    oldest ts from the point i on, sorted whatever the order of arrival, so `since` finds its
    start by bisection instead of reading the window at every call."""

    __slots__ = ("_ts", "_values", "_floor")

    def __init__(self):
        self._ts: list[datetime] = []
        self._values: list[float] = []
        self._floor: list[datetime] = []

    def append(self, point: tuple[datetime, float]) -> None:
        ts, value = point
        i = len(self._floor)
        while i and self._floor[i - 1] > ts:  # late: only the points stamped after it
            i -= 1
            self._floor[i] = ts
        self._floor.append(ts)
        self._ts.append(ts)
        self._values.append(value)

    def popleft(self) -> None:
        del self._ts[0], self._values[0], self._floor[0]

    def __len__(self) -> int:
        return len(self._ts)

    def __getitem__(self, i: int) -> tuple[datetime, float]:
        return self._ts[i], self._values[i]

    def __iter__(self) -> Iterator[tuple[datetime, float]]:
        return zip(self._ts, self._values, strict=True)

    def __reversed__(self) -> Iterator[tuple[datetime, float]]:
        return zip(reversed(self._ts), reversed(self._values), strict=True)

    def since(self, now: datetime, window: timedelta) -> list[float]:
        """Values after the last point older than `window`, latest first."""
        out = self._values[bisect_left(self._floor, True, key=lambda t: now - t <= window) :]
        out.reverse()
        return out


@dataclass
class Spell:
    """Start of the current spell above a threshold (humidity, leaf wetness)."""

    seuil: float
    since: datetime | None = None

    def update(self, reading: SensorReading) -> None:
        if reading.qualite == "erreur":
            return
        if reading.valeur > self.seuil:
            if self.since is None:
                self.since = reading.ts
        else:
            self.since = None

    def hours(self, now: datetime) -> float:
        return (now - self.since).total_seconds() / 3600 if self.since else 0.0


@dataclass(frozen=True)
class Jump:
    """A held jump of a measure: from the accepted value to the reading held."""

    avant: float
    lecture: SensorReading


@dataclass
class Infection:
    """Mildew infection of one species of a zone (docs/22 L5): declared at `debut`, then
    incubation progress 0 → 1 (symptoms expected) when the parameters give a rate."""

    debut: datetime
    progression: float = 0.0
    maj: datetime | None = None  # last integration time
    atteinte: datetime | None = None  # when the progress reached 1 (symptoms expected)


@dataclass
class Pending:
    """Last command sent to an actuator, until `etat/` confirms it."""

    action: str
    valeur: float | None
    ts: datetime


@dataclass
class Episode:
    """A cause followed over time (docs/18 C5): it starts on the entry threshold, holds
    on a wider one and only ends after a delay without the cause."""

    vu: datetime  # last time the cause was there
    image_id: str | None = None  # last confirming capture already decided


@dataclass
class ZoneState:
    zone: str
    readings: dict[Key, SensorReading] = field(default_factory=dict)
    history: dict[str, Series] = field(default_factory=dict)
    actuators: dict[str, ActuatorState] = field(default_factory=dict)
    pending: dict[str, Pending] = field(default_factory=dict)
    last_on: dict[str, datetime] = field(default_factory=dict)  # last "on" sent per actuator
    last_off: dict[str, datetime] = field(default_factory=dict)  # last on → off (`etat/`)
    owner: dict[str, str] = field(default_factory=dict)  # rule that switched an actuator on
    # Another rule that needs the actuator on as it is: actuator -> (rule id, until).
    co_owner: dict[str, tuple[str, datetime]] = field(default_factory=dict)
    rule_fired: dict[str, datetime] = field(default_factory=dict)  # last decision per rule id
    # Temporary setpoint changes decided by a rule: name -> (delta, until), docs/10 §5.
    consignes: dict[str, tuple[float, datetime]] = field(default_factory=dict)
    vision: deque[VisionResult] = field(default_factory=deque)
    spells: dict[float, Spell] = field(default_factory=dict)  # humidity threshold -> spell
    episodes: dict[str, Episode] = field(default_factory=dict)  # see `follow`
    first_tick: datetime | None = None  # first time the safety level watched the zone
    heating_cut: bool = False  # heating cut on a muted temperature, until it comes back
    heating_no_effect: bool = False  # alert held until the T° is back at its min (docs/18 S4)
    t_limite: str | None = None  # "min" / "max": T° safety alert held (hysteresis)
    # Watering due and not seen since (docs/22 L15): cause (cycle, sec, muet) -> start
    irrigation_due: dict[str, datetime] = field(default_factory=dict)
    infections: dict[str, Infection] = field(default_factory=dict)  # "mildiou/<espece>"
    accepted: dict[Key, tuple[datetime, float]] = field(default_factory=dict)  # last used
    suspects: dict[Key, SensorReading] = field(default_factory=dict)  # held jump (L5-a)
    sauts: dict[str, Jump] = field(default_factory=dict)  # sensor -> last held jump
    dli: float = 0.0  # mol/m², measured light of the current local day
    dli_day: object = None
    _last_lux: tuple[datetime, float] | None = None

    # --- updates ------------------------------------------------------------------------

    def on_reading(
        self,
        sensor: str,
        r: SensorReading,
        lux_to_ppfd: float = 0.0185,
        tz=None,
        saut_max: dict[str, float] | None = None,
    ) -> None:
        key = (sensor, r.emplacement)
        if r.qualite != "erreur" and saut_max and sensor in saut_max:
            confirmed = self._screen(key, r, saut_max[sensor])
            if confirmed is None:
                return
            if confirmed is not r:  # the held reading was right: it enters first
                self._accept(sensor, confirmed, lux_to_ppfd, tz)
        self._accept(sensor, r, lux_to_ppfd, tz)

    def _screen(self, key: Key, r: SensorReading, lim: float) -> SensorReading | None:
        """`r` when it can be used, the held reading it confirms, or None (held)."""
        held = self.suspects.pop(key, None)
        last = self.accepted.get(key)

        def near(t: datetime, v: float) -> bool:
            gap = max(JUMP_PERIOD_S, (r.ts - t).total_seconds())
            return abs(r.valeur - v) <= lim * gap / JUMP_PERIOD_S

        if last is None or near(*last):
            return r
        if held is not None and near(held.ts, held.valeur):
            return held
        self.suspects[key] = r
        self.sauts[key[0]] = Jump(last[1], r)
        return None

    def _accept(self, sensor: str, r: SensorReading, lux_to_ppfd: float, tz) -> None:
        self.readings[(sensor, r.emplacement)] = r
        if r.qualite == "erreur":
            return
        self.accepted[(sensor, r.emplacement)] = (r.ts, r.valeur)
        h = self.history.setdefault(sensor, Series())
        h.append((r.ts, r.valeur))
        while h and r.ts - h[0][0] > HISTORY:
            h.popleft()
        if sensor == SensorType.HUMIDITE:
            for spell in self.spells.values():
                spell.update(r)
        if sensor == SensorType.LUX:
            self._integrate_light(r, lux_to_ppfd, tz)

    def _integrate_light(self, r: SensorReading, k: float, tz) -> None:
        day = r.ts.astimezone(tz).date() if tz else r.ts.date()
        if day != self.dli_day:
            self.dli_day, self.dli, self._last_lux = day, 0.0, None
        if self._last_lux is not None:
            t0, lux0 = self._last_lux
            dt = (r.ts - t0).total_seconds()
            if 0 < dt <= 1800:  # ignore gaps: a dead sensor must not count as daylight
                self.dli += k * (lux0 + r.valeur) / 2 * dt / 1e6
        self._last_lux = (r.ts, r.valeur)

    def on_state(self, actuator: str, s: ActuatorState) -> None:
        if s.action == "off" and self.actuator_on(actuator):
            self.last_off[actuator] = s.ts
        self.actuators[actuator] = s
        h = self.history.setdefault(f"etat_{actuator}", Series())  # forecast input
        if not h or s.ts >= h[-1][0]:  # a retained `etat/` replayed after a restart is in it
            h.append((s.ts, self.actuator_level(actuator)))
        while h and s.ts - h[0][0] > HISTORY:
            h.popleft()
        p = self.pending.get(actuator)
        if p is not None and p.action == s.action and p.valeur == s.valeur:
            del self.pending[actuator]
        if s.action == "off":
            self.owner.pop(actuator, None)
            self.co_owner.pop(actuator, None)

    def on_vision(self, r: VisionResult) -> None:
        self.vision.append(r)
        while self.vision and r.ts - self.vision[0].ts > VISION_HISTORY:
            self.vision.popleft()

    # --- queries ------------------------------------------------------------------------

    def value(
        self,
        sensor: str,
        now: datetime | None = None,
        max_age: timedelta | None = None,
        emplacement: str | None = None,
    ) -> float | None:
        """Latest usable value (not `erreur`, not older than max_age)."""
        r = self.readings.get((sensor, emplacement))
        if r is None or r.qualite == "erreur":
            return None
        if now is not None and max_age is not None and now - r.ts > max_age:
            return None
        return r.valeur

    def reading(self, sensor: str, emplacement: str | None = None) -> SensorReading | None:
        return self.readings.get((sensor, emplacement))

    def emplacements(self, sensor: str) -> list[str]:
        return sorted(e for s, e in self.readings if s == sensor and e is not None)

    def recent(self, sensor: str, now: datetime, window: timedelta) -> list[float]:
        """Values of the last `window` (latest first), from the last older reading on."""
        h = self.history.get(sensor)
        return h.since(now, window) if h else []

    def mean(self, sensor: str, now: datetime, window: timedelta) -> float | None:
        values = self.recent(sensor, now, window)
        return sum(values) / len(values) if values else None

    def last_usable(self, sensor: str) -> datetime | None:
        """Time of the last reading of the zone that was not an `erreur`."""
        h = self.history.get(sensor)
        return h[-1][0] if h else None

    def episode_open(self, key: str, now: datetime, fin_s: float) -> bool:
        ep = self.episodes.get(key)
        return ep is not None and (now - ep.vu).total_seconds() <= fin_s

    def follow(
        self, key: str, now: datetime, cause: bool, fin_s: float, image_id: str | None = None
    ) -> Literal["cause", "maintien", "traite"] | None:
        """Follow the episode `key`. `cause`: the condition, evaluated by the caller with
        its holding threshold while `episode_open`, its entry one otherwise.

        "cause": the condition holds; "maintien": it ended less than `fin_s` ago, the
        episode (alert, latch) goes on; "traite": the episode is over, and either nothing
        new was seen since (same last capture) or its cause did not come back; None: no
        episode."""
        ep, is_open = self.episodes.get(key), self.episode_open(key, now, fin_s)
        if ep is not None and not is_open and now - ep.vu > VISION_HISTORY:
            del self.episodes[key]
            ep = None
        if cause and (is_open or ep is None or image_id is None or image_id != ep.image_id):
            self.episodes[key] = Episode(now, image_id)
            return "cause"
        if is_open:
            ep.image_id = image_id or ep.image_id
            return "maintien"
        return "traite" if ep is not None else None

    def spell(self, seuil: float) -> Spell:
        """Spell above `seuil` % humidity; created on first use and fed from the history."""
        if seuil not in self.spells:
            sp = self.spells[seuil] = Spell(seuil)
            for t, v in self.history.get(SensorType.HUMIDITE, ()):
                sp.since = (sp.since or t) if v > seuil else None
        return self.spells[seuil]

    def actuator_on(self, actuator: str) -> bool:
        s = self.actuators.get(actuator)
        return s is not None and s.action != "off"

    def running_since(self, actuator: str) -> datetime | None:
        """Start of the current run of the actuator, by its `etat/` (renewals included);
        None when it is off."""
        since = None
        for t, level in reversed(self.history.get(f"etat_{actuator}", ())):
            if level <= 0:
                break
            since = t
        return since

    def ran_within(self, actuator: str, now: datetime, window: timedelta) -> bool:
        """The actuator was on at some time of the last `window`, by its `etat/`."""
        for t, level in reversed(self.history.get(f"etat_{actuator}", ())):
            if level > 0:
                return True
            if now - t >= window:
                break
        return False

    def actuator_level(self, actuator: str) -> float:
        """0..1 (on = 1, pwm = valeur / 100), for energy and forecast inputs."""
        s = self.actuators.get(actuator)
        if s is None or s.action == "off":
            return 0.0
        return 1.0 if s.action == "on" else (s.valeur or 0.0) / 100


@dataclass
class GreenhouseState:
    zones: dict[str, ZoneState] = field(default_factory=dict)
    nodes: dict[str, str] = field(default_factory=dict)  # node -> online | offline
    node_seen: dict[str, datetime] = field(default_factory=dict)
    lux_to_ppfd: float = 0.0185
    tz: object = None
    saut_max: dict[str, float] = field(default_factory=dict)  # jump filter; {}: none
    # Receive time of the messages, for the node clocks; None: clocks not compared.
    clock: Callable[[], datetime] | None = None
    clock_offset: dict[str, float] = field(default_factory=dict)  # node -> s, its ts - clock
    # (zone, actuator) -> advance (s, >= 0) of the clock of the node behind its `etat/`
    state_offset: dict[tuple[str, str], float] = field(default_factory=dict)

    def zone(self, zone: str) -> ZoneState:
        return self.zones.setdefault(zone, ZoneState(zone))

    def on_message(self, topic: str, payload: bytes | str):
        """Update from a contract message; returns (parsed topic, message)."""
        parsed = parse_topic(topic)
        message = decode(topic, payload)
        match parsed.kind:
            case TopicKind.CAPTEUR:
                self.zone(parsed.scope).on_reading(
                    parsed.subject, message, self.lux_to_ppfd, self.tz, self.saut_max
                )
                self.node_seen[message.noeud] = message.ts
                if self.clock is not None:
                    self.clock_offset[message.noeud] = self._offset(message.ts)
            case TopicKind.ETAT:
                self.zone(parsed.scope).on_state(parsed.subject, message)
                if self.clock is not None:
                    key = (parsed.scope, parsed.subject)
                    self.state_offset[key] = max(0.0, self._offset(message.ts))
            case TopicKind.VISION:
                self.zone(parsed.scope).on_vision(message)
            case TopicKind.STATUS:
                self.nodes[parsed.scope] = message
        return parsed, message

    def _offset(self, ts: datetime) -> float:
        return (ts - self.clock()).total_seconds()
