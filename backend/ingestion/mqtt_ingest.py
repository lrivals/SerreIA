"""MQTT → database ingestion (docs/09 §7).

Subscribes to the `SUBSCRIPTIONS` of the contract, validates every message with
`common.mqtt.decode` and writes it to its table. Invalid payloads are logged and counted,
never raised: one broken node must not stop the ingestion. Rows are written in batches
(every `batch_size` rows or `flush_s` seconds, and on `flush()` / `close()`); duplicates
(QoS 1 redelivery, retained messages replayed at reconnection) are ignored, and a late
message never brings a decision back to an earlier status.

After `start()` (the service), a thread does the writing: the MQTT callback only fills the
buffers, and a slow or unreachable database no longer blocks the reception. Without it
(simulator, tests) the writing stays in the callback, in order. While the database is
unreachable at most `MAX_PENDING` rows are kept: the oldest measurements go first, never a
decision, a command or an alert; the loss is counted (`perdus`) and gives an alert.

`nouvelles_critiques` (the Web Push notifications, `backend.push`, docs/18 U6) is called after
each successful write with the `critique` alerts that were not in the database yet: an alert
delivered again (QoS 1, retained message, same hashed id) is not given twice. It must not
block: the `Pousseur` only puts them in its queue; an exception there is logged, never raised.
"""

import hashlib
import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import Table, case, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from common.mqtt import SUBSCRIPTIONS, TopicKind, decode, parse_raison, parse_topic
from common.mqtt.schemas import (
    ActuatorState,
    Alert,
    CaptureRequest,
    Command,
    Decision,
    SensorReading,
    VisionResult,
)
from edge.controller.config import capteur_id, resolve_emplacement

from .. import traceability
from ..agent import consignes
from ..db import models as m
from ..db.session import insert, utc

log = logging.getLogger(__name__)

MAX_PENDING = 200_000  # rows kept while the database is unreachable
RELOAD_S = 60.0  # the configuration edited in the UI is read again after this delay
# What can be dropped when the buffer is full, in this order.
PERDABLES = (m.Mesure, m.NoeudStatus, m.VisionResultat, m.EtatActionneur)


def alert_id(zone: str, a: Alert) -> str:
    """The same for a message delivered twice (QoS 1): no duplicate alert."""
    key = "|".join((zone, utc(a.ts).isoformat(), a.niveau, a.source, a.message))
    return hashlib.sha256(key.encode()).hexdigest()[:32]


@dataclass
class Batch:
    """Rows waiting to be written."""

    rows: dict[Table, list[dict]] = field(default_factory=lambda: defaultdict(list))
    decisions: dict[str, dict] = field(default_factory=dict)
    new_capteurs: dict[str, dict] = field(default_factory=dict)

    def __len__(self) -> int:
        return sum(map(len, self.rows.values())) + len(self.decisions) + len(self.new_capteurs)

    def add_decision(self, row: dict) -> None:
        old = self.decisions.get(row["id"])
        if old is None or _rang(row["statut"]) >= _rang(old["statut"]):
            self.decisions[row["id"]] = row

    def extend(self, newer: "Batch") -> None:
        for table, rows in newer.rows.items():
            self.rows[table].extend(rows)
        for row in newer.decisions.values():
            self.add_decision(row)
        self.new_capteurs.update(newer.new_capteurs)


def _rang(statut: str) -> int:
    return traceability.RANG_STATUT.get(statut, 0)


class Ingestor:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        batch_size: int = 500,
        flush_s: float = 1.0,
        clock: Callable[[], datetime] | None = None,
        nouvelles_critiques: Callable[[list[dict]], None] | None = None,
    ):
        self.sessions, self.batch_size, self.flush_s = sessions, batch_size, flush_s
        self.nouvelles_critiques = nouvelles_critiques
        self.clock = clock or (lambda: datetime.now(UTC))  # reception time (status)
        self.lock = threading.RLock()  # the buffers
        self.write_lock = threading.RLock()  # one write at a time
        self.batch = Batch()
        self.recus = self.rejets = self.ecrits = self.perdus = 0
        self._last_flush = self._last_reload = time.monotonic()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self.reload()

    def reload(self) -> None:
        """Re-read the configuration used to enrich the rows (after a seed / UI change)."""
        with self.sessions() as s:
            actuators = {(a.zone_id, a.type): a.id for a in s.scalars(select(m.Actionneur))}
            emplacements = set(s.scalars(select(m.Emplacement.id)))
            capteurs = set(s.scalars(select(m.Capteur.id)))
            zones = list(s.scalars(select(m.Zone.id)))
            regions: dict[str, list[tuple[str, list[float] | None]]] = defaultdict(list)
            for r in s.scalars(select(m.CameraRegion)):
                regions[r.camera_id].append((r.emplacement_id, r.bbox))
        with self.lock:
            self.actuators, self.emplacements = actuators, emplacements
            self.capteurs, self.regions, self.zones = capteurs, regions, zones
        self._last_reload = time.monotonic()

    def start(self) -> None:
        """Write from a thread of its own (the service on a broker)."""
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._writer, name="ingestion", daemon=True)
            self._thread.start()

    def _writer(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self.flush_s)
            self._wake.clear()
            try:
                if time.monotonic() - self._last_reload >= RELOAD_S:
                    self.reload()
            except SQLAlchemyError as e:
                log.warning("configuration non relue : %s", str(e).splitlines()[0])
                self._last_reload = time.monotonic()
            try:
                self.flush()
            except Exception:  # the thread must survive: the rows are back in the buffer
                log.exception("écriture de l'ingestion")

    def attach(self, bus) -> None:
        """`bus`: anything with `subscribe(pattern, handler)` (MqttPublisher, LoopbackBus…)."""
        for pattern in SUBSCRIPTIONS.values():
            bus.subscribe(pattern, self.on_message)

    # --- reception -------------------------------------------------------------------

    def on_message(self, topic: str, payload: bytes) -> None:
        try:
            parsed = parse_topic(topic)
            message = decode(topic, payload)
        except ValueError as e:  # pydantic's ValidationError is a ValueError
            with self.lock:
                self.rejets += 1
            log.warning("message rejeté sur %s : %s", topic, str(e).splitlines()[0])
            return
        with self.lock:
            self.recus += 1
            self._add(parsed.kind, parsed.scope, parsed.subject, message)
            full = len(self.batch) >= self.batch_size
            due = full or time.monotonic() - self._last_flush >= self.flush_s
        if self._thread is not None:
            if full:
                self._wake.set()
        elif due:
            self.flush()

    def _add(self, kind: TopicKind, scope: str, subject: str | None, msg) -> None:
        match kind:
            case TopicKind.CAPTEUR:
                self._sensor(scope, subject, msg)
            case TopicKind.VISION:
                self._vision(scope, msg)
            case TopicKind.ALERTE:
                self._alert(scope, msg)
            case TopicKind.CMD:
                self._command(scope, subject, msg)
            case TopicKind.ETAT:
                self._state(scope, subject, msg)
            case TopicKind.STATUS:
                row = dict(ts=utc(self.clock()), noeud=scope, status=msg)
                self.batch.rows[m.NoeudStatus.__table__].append(row)
            case TopicKind.DECISION:
                self._decision(msg)

    def _sensor(self, zone: str, sensor: str, r: SensorReading) -> None:
        cid = capteur_id(r.noeud, sensor, r.emplacement)
        if cid not in self.capteurs and cid not in self.batch.new_capteurs:
            self.batch.new_capteurs[cid] = dict(
                id=cid, noeud=r.noeud, zone=zone, type=sensor, emplacement=r.emplacement
            )
        self.batch.rows[m.Mesure.__table__].append(
            dict(
                ts=utc(r.ts),
                capteur_id=cid,
                zone=zone,
                type=sensor,
                noeud=r.noeud,
                emplacement=r.emplacement,
                valeur=r.valeur,
                unite=r.unite,
                qualite=r.qualite,
            )
        )

    def _vision(self, zone: str, v: VisionResult) -> None:
        regions = self.regions.get(v.camera, [])
        for i, d in enumerate(v.detections):
            self.batch.rows[m.VisionResultat.__table__].append(
                dict(
                    ts=utc(v.ts),
                    image_id=v.image_id,
                    idx=i,
                    zone=zone,
                    camera=v.camera,
                    emplacement_id=resolve_emplacement(d.bbox, regions),
                    modele=v.modele,
                    espece=d.espece,
                    espece_conf=d.espece_conf,
                    sante=d.sante,
                    sante_conf=d.sante_conf,
                    classe=d.classe,
                    classe_conf=d.classe_conf,
                    bbox=list(d.bbox) if d.bbox is not None else None,
                    score_anomalie=v.score_anomalie,
                    surface_verte_px=v.surface_verte_px,
                )
            )

    def _alert(self, zone: str, a: Alert) -> None:
        self.batch.rows[m.Alerte.__table__].append(
            dict(
                ts=utc(a.ts),
                id=alert_id(zone, a),
                zone=zone,
                niveau=a.niveau,
                message=a.message,
                source=a.source,
                acquittee=False,
            )
        )

    def _command(self, zone: str, subject: str, c: Command | CaptureRequest) -> None:
        if isinstance(c, CaptureRequest):
            row = dict(action="capture", valeur=None, duree_s=None, raison=None, camera=c.camera)
        else:
            row = dict(
                action=c.action, valeur=c.valeur, duree_s=c.duree_s, raison=c.raison, camera=None
            )
        row.update(
            ts=utc(c.ts),
            zone=zone,
            actionneur=subject,
            source=c.source,
            decision_id=parse_raison(row["raison"])[0],
        )
        self.batch.rows[m.Commande.__table__].append(row)

    def _state(self, zone: str, actuator: str, s: ActuatorState) -> None:
        self.batch.rows[m.EtatActionneur.__table__].append(
            dict(
                ts=utc(s.ts),
                zone=zone,
                actionneur=actuator,
                actionneur_id=self.actuators.get((zone, actuator)),
                action=s.action,
                valeur=s.valeur,
            )
        )

    def _decision(self, d: Decision) -> None:
        self.batch.add_decision(traceability.stored_row(d))

    # --- writing ---------------------------------------------------------------------

    @property
    def pending(self) -> int:
        return len(self.batch)

    def compteurs(self) -> dict[str, int]:
        """Counters since the start (docs/18 A5): `GET /api/health`, `serre/<noeud>/sante`."""
        with self.lock:
            return dict(recus=self.recus, rejets=self.rejets, ecrits=self.ecrits,
                        perdus=self.perdus, file=len(self.batch))  # fmt: skip

    def flush(self) -> None:
        """Write everything received so far. The buffers are only locked to be taken."""
        with self.write_lock:
            with self.lock:
                self._last_flush = time.monotonic()
                batch, self.batch = self.batch, Batch()
            if not len(batch):
                return
            try:
                with self.sessions.begin() as s:
                    nouvelles = self._write(s, batch)
            except Exception as e:
                with self.lock:  # back in front of what arrived meanwhile
                    batch.extend(self.batch)
                    self.batch = batch
                    self._trim()
                    n = len(self.batch)
                if not isinstance(e, SQLAlchemyError):
                    raise
                log.exception("écriture en base impossible, %d lignes en attente", n)
                return
            with self.lock:
                self.ecrits += len(batch)
                self.capteurs |= set(batch.new_capteurs)
        if nouvelles:
            try:
                self.nouvelles_critiques(nouvelles)
            except Exception:  # the notifications never stop the ingestion
                log.exception("notification des alertes critiques")

    def _trim(self) -> None:
        """Buffer full: drop the oldest measurements, then the other series."""
        excess, lost, zone = len(self.batch) - MAX_PENDING, 0, None
        for model in PERDABLES:
            rows = self.batch.rows.get(model.__table__)
            if excess <= 0 or not rows:
                continue
            n = min(excess, len(rows))
            zone = zone or rows[0].get("zone")
            del rows[:n]
            excess, lost = excess - n, lost + n
        if not lost:
            return
        log.error("tampon plein : %d lignes abandonnées", lost)
        if not self.perdus:  # one alert, written with the rest once the database is back
            a = Alert(
                ts=self.clock(),
                niveau="warning",
                source="ingestion",
                message="base injoignable, tampon plein : des mesures sont perdues",
            )
            self._alert(zone or "z1", a)
        self.perdus += lost

    def _new_critical(self, s: Session, batch: Batch) -> list[dict]:
        """The critical alerts of `batch` not in the database yet (before their insert)."""
        rows = batch.rows.get(m.Alerte.__table__)
        if self.nouvelles_critiques is None or not rows:
            return []
        critiques = {r["id"]: r for r in rows if r["niveau"] == "critique"}
        if not critiques:
            return []
        known = set(s.scalars(select(m.Alerte.id).where(m.Alerte.id.in_(list(critiques)))))
        return [r for i, r in critiques.items() if i not in known]

    def _write(self, s: Session, batch: Batch) -> list[dict]:
        """Write `batch`; the new critical alerts (`nouvelles_critiques`)."""
        nouvelles = self._new_critical(s, batch)
        if batch.new_capteurs:
            caps = list(batch.new_capteurs.values())
            s.execute(insert(s, m.Capteur.__table__).on_conflict_do_nothing(), caps)
            links = [
                dict(capteur_id=c["id"], emplacement_id=c["emplacement"])
                for c in caps
                if c["emplacement"] in self.emplacements
            ]
            if links:
                table = m.CapteurEmplacement.__table__
                s.execute(insert(s, table).on_conflict_do_nothing(), links)
        for table, rows in batch.rows.items():
            if rows:
                s.execute(insert(s, table).on_conflict_do_nothing(), rows)
        if batch.decisions:
            table = m.Decision.__table__
            stmt = insert(s, table)
            cols = [c for c in next(iter(batch.decisions.values())) if c != "id"]
            rang = traceability.RANG_STATUT
            stmt = stmt.on_conflict_do_update(
                index_elements=["id"],
                set_={c: stmt.excluded[c] for c in cols},
                where=case(rang, value=stmt.excluded.statut, else_=0)
                >= case(rang, value=table.c.statut, else_=0),
            )
            s.execute(stmt, list(batch.decisions.values()))
        # Actions of the decisions (docs/10 §3), then their confirmation by etat/.
        traced = set(batch.decisions)
        commands = batch.rows.get(m.Commande.__table__, ())
        traced |= {r["decision_id"] for r in commands if r["decision_id"]}
        if traced:
            traceability.sync_actions(s, traced)
        traceability.reconcile(s, self.clock())
        consignes.restore_expired(s, self.clock())  # temporary setpoints of the agent
        return nouvelles

    def close(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._wake.set()
            self._thread.join(timeout=10)
            self._thread = None
        self.flush()
