"""Alert when the controller is gone (docs/18 C2).

A controller in error publishes `controleur.erreur` itself; a stopped one publishes nothing
any more: only its last will (`serre/pi-controller/status` = `offline`) passes on the bus. The
ingestion, on the server, watches it: `ABSENT_S` without the controller (the delay after which
the actuator nodes fall back to their degraded mode, docs/18 C4) → one `critique` alert per
zone, then an `info` once it has been back for `STABLE_S`. A controller that systemd restarts
in a loop, `online` for a few seconds at a time, counts as absent.

Not seen: a controller never started since the broker has no status of it, a frozen but
connected one (left to the systemd watchdog, C2), and an outage of the ingestion's own
connection to the broker. Restarted while the controller is absent, the ingestion alerts again.
"""

import logging
import threading
from collections.abc import Callable, Iterable
from datetime import datetime

from common.mqtt import Alert, alert_topic, decode, status_topic

log = logging.getLogger(__name__)

CONTROLEUR = "pi-controller"  # edge/controller/service.py NODE
ABSENT_S = 120.0  # as CONTROLLER_LOST_MS of the nodes (sim/degraded.py, degraded.h)
STABLE_S = 30.0
SOURCE = "ingestion/controleur.absent"


class VeilleControleur:
    """`attach` it to a bus, then call `tick` regularly with the current time: the MQTT
    callback only notes the status, the alerts are published by `tick`."""

    def __init__(
        self,
        publish: Callable[[str, Alert], None],
        zones: Callable[[], Iterable[str]],
        clock: Callable[[], datetime],
    ):
        self.publish, self.zones, self.clock = publish, zones, clock
        self.lock = threading.Lock()
        self.absent_since: datetime | None = None  # start of the outage in progress
        self.online_since: datetime | None = None  # None: offline, or never seen
        self.alerted: list[str] = []  # zones to tell when the controller is back

    def attach(self, bus) -> None:
        bus.subscribe(status_topic(CONTROLEUR), self.on_status)

    def on_status(self, topic: str, payload: bytes) -> None:
        try:
            online = decode(topic, payload) == "online"
        except ValueError:  # already logged by the ingestion
            return
        now = self.clock()
        with self.lock:
            if online:
                self.online_since = self.online_since or now
                return
            if self.absent_since is None:
                self.absent_since = now
            elif self._stable(now) and not self.alerted:  # a new outage before the next tick
                self.absent_since = now
            self.online_since = None

    def _stable(self, now: datetime) -> bool:
        up = self.online_since
        return up is not None and (now - up).total_seconds() >= STABLE_S

    def tick(self, now: datetime) -> None:
        with self.lock:
            if self.absent_since is None:
                return
            absent_s = (now - self.absent_since).total_seconds()
            if self._stable(now):
                self.absent_since, zones, self.alerted = None, self.alerted, []
                niveau, texte = "info", "contrôleur de retour, régulation reprise"
            elif self.online_since is None and absent_s >= ABSENT_S and not self.alerted:
                zones = self.alerted = sorted(self.zones())
                niveau = "critique"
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
