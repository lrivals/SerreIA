"""Alert when the controller is gone or silent (docs/18 C2).

A controller in error publishes `controleur.erreur` itself; a stopped one publishes nothing
any more: only its last will (`serre/pi-controller/status` = `offline`) passes on the bus. The
ingestion, on the server, watches it: `ABSENT_S` without the controller (the delay after which
the actuator nodes fall back to their degraded mode, docs/18 C4) → one `critique` alert per
zone, then an `info` once it has been back for `STABLE_S`. A controller that systemd restarts
in a loop, `online` for a few seconds at a time, counts as absent.

A controller still `online` whose counters (`serre/pi-controller/sante`, every tick of 10 s)
have stopped for `ABSENT_S` is silent: frozen while its MQTT thread keeps the connection, or
cut from the server. Same alert, another text: the nodes do **not** fall back in that case.
Only a controller that has published counters is watched this way (the simulators do not).
The counters are not expected while the ingestion itself is off the broker, nor across a
pause of its own loop (`PAUSE_S`, machine asleep). The same counters received again (retained
message replayed at a reconnection) are not a sign of life.

`alertes_ouvertes` reads the outages already alerted from the database at the start: an
ingestion restarted meanwhile does not alert again, and still announces the return.

When a controller is expected (`attendu`, `SERREIA_ENV=prod`; a development server may run
without one), a controller never seen, no status at all after `ABSENT_S` connected to the
broker (never started, or a broker restarted without its retained messages while the
controller is down), counts as absent since the start of the watch: the nodes, without its
`online`, fall back too.
The wait starts again after a disconnection or a pause, as the retained status comes back
with the reconnection.
"""

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime

from common.mqtt import Alert, Sante, alert_topic, decode, sante_topic, status_topic

from ..db.models import Alerte
from ..db.session import latest, utc

log = logging.getLogger(__name__)

CONTROLEUR = "pi-controller"  # edge/controller/service.py NODE
ABSENT_S = 120.0  # as CONTROLLER_LOST_MS of the nodes (sim/degraded.py, degraded.h)
STABLE_S = 30.0
PAUSE_S = 30.0  # between two ticks (1 s apart): this process was asleep, not the controller
SOURCE = "ingestion/controleur.absent"


def alertes_ouvertes(sessions) -> dict[str, datetime]:
    """Zones whose last alert of this watch is the outage, not the return, and its time."""
    with sessions() as s:
        rows = latest(s, Alerte, [Alerte.zone], Alerte.source == SOURCE)
        return {r.zone: utc(r.ts) for r in rows if r.niveau == "critique"}


class VeilleControleur:
    """`attach` it to a bus, then call `tick` regularly with the current time: the MQTT
    callbacks only note what they receive, the alerts are published by `tick`.

    `connecte`: whether the bus of this process is connected; `ouvertes`: `alertes_ouvertes`;
    `attendu`: a controller is expected on this broker, its absence from the start is an outage."""

    def __init__(
        self,
        publish: Callable[[str, Alert], None],
        zones: Callable[[], Iterable[str]],
        clock: Callable[[], datetime],
        connecte: Callable[[], bool] = lambda: True,
        ouvertes: Mapping[str, datetime] | None = None,
        attendu: bool = False,
    ):
        self.publish, self.zones, self.clock, self.connecte = publish, zones, clock, connecte
        self.lock = threading.Lock()
        self.alerted: list[str] = sorted(ouvertes or {})  # zones to tell at the return
        # Start of the outage in progress.
        self.absent_since: datetime | None = min(ouvertes.values()) if ouvertes else None
        self.online_since: datetime | None = None  # None: offline, silent, or never seen
        # The outage in progress: still `online`, but silent. An outage read from the database is
        # taken as such: a retained `online` does not prove the return, new counters do.
        self.muet = bool(ouvertes)
        # A status of the controller received, an outage alerted, or no controller expected.
        self.vu = not attendu or bool(ouvertes)
        self.attente_depuis: datetime | None = None  # connected since, without any status
        self.jamais_vu = False  # the outage in progress: no status ever received
        self.sante_ts: datetime | None = None  # `ts` of the last counters; None: never any
        self.heard_at: datetime | None = None  # last sign of life, on the clock of this process
        self.last_tick: datetime | None = None

    def attach(self, bus) -> None:
        bus.subscribe(status_topic(CONTROLEUR), self.on_status)
        bus.subscribe(sante_topic(CONTROLEUR), self.on_sante)

    def on_status(self, topic: str, payload: bytes) -> None:
        try:
            online = decode(topic, payload) == "online"
        except ValueError:  # already logged by the ingestion
            return
        now = self.clock()
        with self.lock:
            self.vu, self.jamais_vu = True, False
            if online:
                if self.online_since is None and not self.muet:  # silent: wait for counters
                    self.online_since = self.heard_at = now
                return
            self._lost(now)
            self.muet = False

    def on_sante(self, topic: str, payload: bytes) -> None:
        try:
            message = decode(topic, payload)
        except ValueError:
            return
        if not isinstance(message, Sante):
            return
        now = self.clock()
        with self.lock:
            if message.ts == self.sante_ts:  # retained message replayed
                return
            first = self.sante_ts is None  # may be a retained message, of any age
            self.sante_ts, self.heard_at = message.ts, now
            if self.muet and not first:
                self.muet, self.online_since = False, now

    def _lost(self, since: datetime) -> None:
        """The outage starts at `since`, unless it is the same one going on."""
        if self.absent_since is None or (self._stable(since) and not self.alerted):
            self.absent_since = since  # second case: a new outage before the next tick
        self.online_since = None

    def _stable(self, now: datetime) -> bool:
        up = self.online_since
        return up is not None and (now - up).total_seconds() >= STABLE_S

    def _watch_unseen(self, now: datetime, paused: bool) -> None:
        if self.vu or self.absent_since is not None:
            return
        if paused or not self.connecte():
            self.attente_depuis = None
        elif self.attente_depuis is None:
            self.attente_depuis = now
        elif (now - self.attente_depuis).total_seconds() >= ABSENT_S:
            self.absent_since, self.jamais_vu = self.attente_depuis, True

    def _watch_counters(self, now: datetime, paused: bool) -> None:
        if self.sante_ts is None or self.online_since is None:
            return
        if paused or not self.connecte():
            self.heard_at = now
        elif (now - self.heard_at).total_seconds() >= ABSENT_S:
            self._lost(self.heard_at)
            self.muet = True

    def tick(self, now: datetime) -> None:
        with self.lock:
            last, self.last_tick = self.last_tick, now
            paused = last is not None and (now - last).total_seconds() > PAUSE_S
            self._watch_unseen(now, paused)
            self._watch_counters(now, paused)
            if self.absent_since is None:
                return
            absent_s = (now - self.absent_since).total_seconds()
            if self._stable(now):
                self.absent_since, zones, self.alerted = None, self.alerted, []
                niveau, texte = "info", "contrôleur de retour, régulation reprise"
            elif self.online_since is None and absent_s >= ABSENT_S and not self.alerted:
                zones = self.alerted = sorted(self.zones())
                niveau = "critique"
                if self.jamais_vu:
                    texte = (
                        f"aucun statut du contrôleur depuis {absent_s / 60:.0f} min (jamais "
                        "démarré ?) : plus de régulation, les nœuds passent en mode dégradé"
                    )
                elif self.muet:
                    texte = (
                        f"contrôleur connecté mais muet depuis {absent_s / 60:.0f} min (figé, ou "
                        "liaison avec le serveur coupée) : régulation à vérifier, les nœuds ne "
                        "passent pas d'eux-mêmes en mode dégradé"
                    )
                else:
                    texte = (
                        f"contrôleur arrêté depuis {absent_s / 60:.0f} min : plus de régulation, "
                        "les nœuds passent en mode dégradé"
                    )
            else:
                return
        if zones:
            log.log(logging.INFO if niveau == "info" else logging.ERROR, texte)
        for zone in zones:
            alert = Alert(ts=now, niveau=niveau, message=f"{zone} : {texte}", source=SOURCE)
            self.publish(alert_topic(zone), alert)
