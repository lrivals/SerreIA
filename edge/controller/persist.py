"""Controller state kept across restarts (docs/18 C3).

Two files in the state directory (`python -m edge.controller --etat DIR`):

- `etat.json`: snapshot of what the controller decided and follows, written every minute
  (`PERIODE`) at the end of a tick, and at the stop (`SIGTERM`): proposals waiting for the
  user and every recent `proposee` (`issued`), validated decisions not run yet, ids already
  run (`done`), automatic stages, open alerts, latches, actuator owners and co-owners,
  pending commands, last starts and stops, temporary setpoints, spells, episodes, mildew
  infections, waterings due, DLI of the day, last readings, actuator states, node status,
  decision counters, error counters, solution temperature side, forecast residuals. It is
  written to a temporary file then `os.replace`d: a crash leaves the old snapshot or the new
  one, never half of one.
- `historique.db`: SQLite with the 26 h history of the series (`ZoneState.history`) and the
  48 h of vision results, appended at every snapshot and rotated (older rows deleted, the
  file keeps its size). At the start it fills the in-memory series again, which
  `ZoneState.recent` reads as before: no SQL at every tick.

At the start, the snapshot is read if it is less than `max_age` old (6 h by default,
`--etat-max-h`): after a longer stop, proposals, latches and pending commands no longer
mean anything. A snapshot more than 5 min in the future (clock of a Pi not yet set by NTP)
is ignored too. The history is always read back: its rows carry their time. An unreadable
snapshot or database is ignored with a warning, never fatal: the controller starts empty,
as before C3. Nothing is restored halfway: the snapshot is decoded in full before it is
applied.
"""

import json
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from common.mqtt import ActuatorState, Decision, SensorReading, VisionResult

from .state import (
    HISTORY,
    VISION_HISTORY,
    Episode,
    Infection,
    Pending,
    Series,
    Spell,
    ZoneState,
)

log = logging.getLogger("controller.persist")

VERSION = 1
SNAPSHOT = "etat.json"
HISTORY_DB = "historique.db"
PERIODE = timedelta(minutes=1)
MAX_AGE = timedelta(hours=6)
FUTURE = timedelta(minutes=5)  # tolerated advance of a snapshot on the clock


def _t(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _dump(model) -> dict:
    return model.model_dump(mode="json")


# --- snapshot -----------------------------------------------------------------------------


def _zone(zs: ZoneState) -> dict:
    return {
        "readings": [[s, e, _dump(r)] for (s, e), r in zs.readings.items()],
        "actuators": {a: _dump(s) for a, s in zs.actuators.items()},
        "pending": {a: [p.action, p.valeur, _t(p.ts)] for a, p in zs.pending.items()},
        "last_on": {a: _t(t) for a, t in zs.last_on.items()},
        "last_off": {a: _t(t) for a, t in zs.last_off.items()},
        "owner": zs.owner,
        "co_owner": {a: [rid, _t(until)] for a, (rid, until) in zs.co_owner.items()},
        "rule_fired": {r: _t(t) for r, t in zs.rule_fired.items()},
        "consignes": {n: [d, _t(until)] for n, (d, until) in zs.consignes.items()},
        "spells": [[s.seuil, _t(s.since)] for s in zs.spells.values()],
        "episodes": {k: [_t(e.vu), e.image_id] for k, e in zs.episodes.items()},
        "infections": {
            k: [_t(i.debut), i.progression, _t(i.maj), _t(i.atteinte)]
            for k, i in zs.infections.items()
        },
        "irrigation_due": {c: _t(t) for c, t in zs.irrigation_due.items()},
        "first_tick": _t(zs.first_tick),
        "heating_cut": zs.heating_cut,
        "heating_no_effect": zs.heating_no_effect,
        "t_limite": zs.t_limite,
        "dli": zs.dli,
        "dli_day": zs.dli_day.isoformat() if isinstance(zs.dli_day, date) else None,
        "last_lux": None if zs._last_lux is None else [_t(zs._last_lux[0]), zs._last_lux[1]],
    }


def _unzone(name: str, raw: dict) -> ZoneState:
    zs = ZoneState(name)
    zs.readings = {(s, e): SensorReading.model_validate(r) for s, e, r in raw["readings"]}
    zs.actuators = {a: ActuatorState.model_validate(s) for a, s in raw["actuators"].items()}
    zs.pending = {a: Pending(act, v, _dt(t)) for a, (act, v, t) in raw["pending"].items()}
    zs.last_on = {a: _dt(t) for a, t in raw["last_on"].items()}
    zs.last_off = {a: _dt(t) for a, t in raw["last_off"].items()}
    zs.owner = {str(a): str(r) for a, r in raw["owner"].items()}
    zs.co_owner = {a: (rid, _dt(t)) for a, (rid, t) in raw["co_owner"].items()}
    zs.rule_fired = {r: _dt(t) for r, t in raw["rule_fired"].items()}
    zs.consignes = {n: (float(d), _dt(t)) for n, (d, t) in raw["consignes"].items()}
    zs.spells = {float(s): Spell(float(s), _dt(t)) for s, t in raw["spells"]}
    zs.episodes = {k: Episode(_dt(vu), img) for k, (vu, img) in raw["episodes"].items()}
    zs.infections = {  # absent from a state saved before docs/22 L5
        k: Infection(_dt(debut), float(p), _dt(maj), _dt(atteinte))
        for k, (debut, p, maj, atteinte) in raw.get("infections", {}).items()
    }
    # absent from a state saved before docs/22 L15
    zs.irrigation_due = {c: _dt(t) for c, t in raw.get("irrigation_due", {}).items()}
    zs.first_tick = _dt(raw["first_tick"])
    zs.heating_cut = bool(raw["heating_cut"])
    zs.heating_no_effect = bool(raw.get("heating_no_effect"))  # absent before docs/18 S4 (2)
    zs.t_limite = raw.get("t_limite")  # absent from a state saved before docs/18 S4
    zs.dli = float(raw["dli"])
    zs.dli_day = date.fromisoformat(raw["dli_day"]) if raw["dli_day"] else None
    last = raw["last_lux"]
    zs._last_lux = None if last is None else (_dt(last[0]), float(last[1]))
    return zs


def snapshot(ctl, now: datetime) -> dict:
    """What `restore` needs, as JSON types."""
    from .rules import SolutionTemperature

    side = next((r.side for r in ctl.rules.rules if isinstance(r, SolutionTemperature)), {})
    st = ctl.state
    return {
        "version": VERSION,
        "ts": _t(now),
        "alerts": {k: [z, fin] for k, (z, fin) in ctl.alerts.items()},
        "latched": sorted(ctl.latched),
        "proposals": [_dump(d) for d in ctl.proposals.values()],
        "issued": [_dump(d) for d in ctl.issued.values()],
        "validated": [_dump(d) for d in ctl.validated],
        "done": list(ctl.done),
        "stades": ctl.stades,
        "erreurs": ctl.erreurs,
        "counters": [[m, z, n] for (m, z), n in ctl.factory.counters.items()],
        "temp_eau": side,
        "residuals": [[z, g, r.var, r.n] for (z, g), r in ctl.level2.residuals.items()],
        "nodes": st.nodes,
        "node_seen": {n: _t(t) for n, t in st.node_seen.items()},
        "zones": {name: _zone(zs) for name, zs in st.zones.items()},
    }


@dataclass
class Restored:
    """A snapshot decoded in full, applied by `apply` (which cannot fail halfway)."""

    ts: datetime
    alerts: dict[str, tuple[str, str | None]]
    latched: set[str]
    proposals: dict[str, Decision]
    issued: dict[str, Decision]
    validated: list[Decision]
    done: dict[str, None]
    erreurs: dict[str, int]
    counters: dict[tuple[str, str], int]
    temp_eau: dict[str, str]
    residuals: list[tuple[str, str, float | None, int]]
    nodes: dict[str, str]
    node_seen: dict[str, datetime]
    zones: dict[str, ZoneState] = field(default_factory=dict)
    stades: dict[str, str] = field(default_factory=dict)


def decode(raw: dict) -> Restored:
    """Raises on anything unexpected (KeyError, TypeError, ValueError…)."""
    if raw.get("version") != VERSION:
        raise ValueError(f"version {raw.get('version')!r} (attendue : {VERSION})")
    decisions = lambda items: {d.id: d for d in map(Decision.model_validate, items)}  # noqa: E731
    ts = _dt(raw["ts"])
    if ts.tzinfo is None:
        raise ValueError("ts sans fuseau")
    return Restored(
        ts=ts,
        alerts={k: (z, fin) for k, (z, fin) in raw["alerts"].items()},
        latched=set(raw["latched"]),
        proposals=decisions(raw["proposals"]),
        issued=decisions(raw["issued"]),
        validated=[Decision.model_validate(d) for d in raw["validated"]],
        done=dict.fromkeys(raw["done"]),
        erreurs={z: int(n) for z, n in raw["erreurs"].items()},
        counters={(m, z): int(n) for m, z, n in raw["counters"]},
        temp_eau={z: str(s) for z, s in raw["temp_eau"].items()},
        residuals=[(z, g, var, int(n)) for z, g, var, n in raw["residuals"]],
        nodes={n: str(s) for n, s in raw["nodes"].items()},
        node_seen={n: _dt(t) for n, t in raw["node_seen"].items()},
        zones={name: _unzone(name, z) for name, z in raw["zones"].items()},
        # absent from a state saved before docs/22 L1
        stades={p: str(s) for p, s in raw.get("stades", {}).items()},
    )


def apply(ctl, r: Restored) -> None:
    from .forecast import MIN_SIGMA, Residuals
    from .rules import SolutionTemperature

    ctl.alerts, ctl.latched = r.alerts, r.latched
    ctl.proposals, ctl.issued, ctl.validated, ctl.done = r.proposals, r.issued, r.validated, r.done
    ctl.erreurs, ctl.stades = r.erreurs, r.stades
    ctl.factory.counters.update(r.counters)
    for rule in ctl.rules.rules:
        if isinstance(rule, SolutionTemperature):
            rule.side.update(r.temp_eau)
    for z, g, var, n in r.residuals:
        if g in MIN_SIGMA:
            ctl.level2.residuals[(z, g)] = Residuals(MIN_SIGMA[g], var=var, n=n)
    st = ctl.state
    st.nodes.update(r.nodes)
    st.node_seen.update(r.node_seen)
    for name, zs in r.zones.items():
        old = st.zones.get(name)
        if old is not None:  # the history read from the database
            zs.history, zs.vision = old.history, old.vision
        st.zones[name] = zs


# --- history ------------------------------------------------------------------------------


class History:
    """26 h of series and 48 h of vision results in SQLite, appended and rotated."""

    def __init__(self, path: Path):
        self.path = path
        self.db: sqlite3.Connection | None = None
        self.saved: dict[tuple[str, str], datetime] = {}  # last row written per series
        self.saved_vision: dict[str, datetime] = {}

    def open(self) -> None:
        try:
            self._connect()
        except sqlite3.DatabaseError as e:
            bad = self.path.with_name(self.path.name + ".corrompu")
            log.warning("historique illisible %s (%s) : mis de côté (%s)", self.path, e, bad.name)
            self.close()
            os.replace(self.path, bad)
            self._connect()

    def _connect(self) -> None:
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS serie (zone TEXT, serie TEXT, ts REAL, valeur REAL);
            CREATE INDEX IF NOT EXISTS serie_ts ON serie (zone, serie, ts);
            CREATE TABLE IF NOT EXISTS vision (zone TEXT, ts REAL, message TEXT);
            CREATE INDEX IF NOT EXISTS vision_ts ON vision (zone, ts);
            """
        )
        self.db.execute("SELECT count(*) FROM serie").fetchone()  # checks the file

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def load(self, state, now: datetime) -> None:
        """Fill the series of `state` with the rows still inside their window."""
        since = (now - HISTORY).timestamp()
        rows = self.db.execute(
            "SELECT zone, serie, ts, valeur FROM serie WHERE ts >= ? ORDER BY ts", (since,)
        )
        for zone, serie, ts, valeur in rows:
            t = datetime.fromtimestamp(ts, UTC)
            state.zone(zone).history.setdefault(serie, Series()).append((t, valeur))
            self.saved[(zone, serie)] = t
        since = (now - VISION_HISTORY).timestamp()
        rows = self.db.execute(
            "SELECT zone, ts, message FROM vision WHERE ts >= ? ORDER BY ts", (since,)
        )
        for zone, ts, message in rows:
            state.zone(zone).vision.append(VisionResult.model_validate_json(message))
            self.saved_vision[zone] = datetime.fromtimestamp(ts, UTC)

    def save(self, state, now: datetime) -> None:
        """Append what came since the last save, drop what left the windows."""
        series, visions = [], []
        for name, zs in state.zones.items():
            for serie, h in zs.history.items():
                last = self.saved.get((name, serie))
                new = []
                for t, v in reversed(h):  # in time order: only the end is new
                    if last is not None and t <= last:
                        break
                    new.append((name, serie, t.timestamp(), v))
                if new:
                    self.saved[(name, serie)] = h[-1][0]
                    series += reversed(new)
            last = self.saved_vision.get(name)
            new = [r for r in zs.vision if last is None or r.ts > last]
            if new:
                self.saved_vision[name] = new[-1].ts
                visions += [(name, r.ts.timestamp(), r.model_dump_json()) for r in new]
        with self.db:
            self.db.executemany("INSERT INTO serie VALUES (?, ?, ?, ?)", series)
            self.db.executemany("INSERT INTO vision VALUES (?, ?, ?)", visions)
            self.db.execute("DELETE FROM serie WHERE ts < ?", ((now - HISTORY).timestamp(),))
            cut = (now - VISION_HISTORY).timestamp()
            self.db.execute("DELETE FROM vision WHERE ts < ?", (cut,))


# --- store --------------------------------------------------------------------------------


class Store:
    """The state directory of one controller: `load` at the start, `maybe_save` after each
    tick, `save` at the stop. Every error is logged, never raised."""

    def __init__(self, directory: Path, max_age: timedelta = MAX_AGE, period: timedelta = PERIODE):
        self.dir, self.max_age, self.period = Path(directory), max_age, period
        self.path = self.dir / SNAPSHOT
        self.history = History(self.dir / HISTORY_DB)
        self.last_save: datetime | None = None

    def load(self, ctl, now: datetime) -> bool:
        """History, then the snapshot if it is recent; True when the snapshot was applied."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.history.open()
            self.history.load(ctl.state, now)
        except Exception as e:
            log.warning("historique du contrôleur non relu (%s) : départ sans historique", e)
            self.history.close()
        self.last_save = now
        if not self.path.exists():
            log.info("pas d'instantané %s : départ à vide", self.path)
            return False
        try:
            restored = decode(json.loads(self.path.read_text()))
        except Exception as e:
            log.warning("instantané illisible %s, ignoré : %r", self.path, e)
            return False
        age = now - restored.ts
        if age > self.max_age or age < -FUTURE:
            log.warning("instantané %s de %s ignoré (âge %s, maximum %s)", self.path,
                        restored.ts.isoformat(), age, self.max_age)  # fmt: skip
            return False
        apply(ctl, restored)
        log.info("état du contrôleur relu (%s, âge %s) : %d proposition(s), %d alerte(s)",
                 self.path, age, len(ctl.proposals), len(ctl.alerts))  # fmt: skip
        return True

    def maybe_save(self, ctl, now: datetime) -> None:
        if self.last_save is None or now - self.last_save >= self.period:
            self.save(ctl, now)

    def save(self, ctl, now: datetime) -> bool:
        self.last_save = now
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            write_atomic(self.path, json.dumps(snapshot(ctl, now), ensure_ascii=False))
        except Exception as e:
            log.warning("instantané %s non écrit : %r", self.path, e)
            return False
        try:
            if self.history.db is None:  # `load` not called, or the database failed
                self.history.open()
            self.history.save(ctl.state, now)
        except Exception as e:
            log.warning("historique %s non écrit : %r", self.history.path, e)
            self.history.close()
        return True

    def close(self) -> None:
        self.history.close()


def write_atomic(path: Path, text: str) -> None:
    """`text` in `path`, through a temporary file of the same directory and `os.replace`."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
