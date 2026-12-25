"""MQTT → database ingestion service (docs/09 §7).

    python -m backend.ingestion                                  # broker localhost:1883
    python -m backend.ingestion --host pi.local --db postgresql+psycopg://…
    python -m backend.ingestion --sim --duree-h 24 --db sqlite:///serreia.db   # no broker

`--sim` runs the simulator and the controller in the same process on an in-memory bus,
on the simulated clock (demo and tests without broker nor Pi). The daily consumption of
the current and previous days is recomputed every hour (of simulated time with --sim).
On a broker, the counters (received, rejected, written, lost, queue) are published every
`SANTE_S` on `serre/backend-ingestion/sante`, retained: the API shows them (docs/18 A5).
The controller is watched too: an alert when it has been gone or silent for 2 min
(veille.py, C2). Every new `critique` alert written (sent by the controller, the vision or the
watch) is notified to the browsers subscribed to Web Push (`backend.push`, docs/18 U6), from a
thread of its own; `SERREIA_PUSH=0` turns it off. Not with `--sim`.
Settings come from `backend.settings` (docs/18 A4), logged once with the secrets masked;
with `SERREIA_ENV=prod`, no start on the compose database or (broker) without MQTT account.
"""

import argparse
import logging
import signal
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select

from common import journaux
from common.mqtt import Sante, sante_topic

from .. import push
from ..consumption import compute_day
from ..db.models import Serre
from ..db.seed import seed
from ..db.session import init_db, make_engine, make_sessions
from ..settings import ReglagesInvalides, reglages
from .mqtt_ingest import Ingestor
from .veille import VeilleControleur, alertes_ouvertes

log = logging.getLogger("backend.ingestion")

NODE = "backend-ingestion"
CONSUMPTION_PERIOD = timedelta(hours=1)
SANTE_S = 10.0  # period of the counters on serre/backend-ingestion/sante


class ConsumptionJob:
    """Recompute yesterday and today when `period` has elapsed on the given clock."""

    def __init__(self, sessions, period: timedelta = CONSUMPTION_PERIOD):
        self.sessions, self.period, self.next = sessions, period, None

    def maybe_run(self, now: datetime, force: bool = False) -> None:
        if not force and self.next is not None and now < self.next:
            return
        self.next = now + self.period
        try:
            with self.sessions.begin() as s:
                serre = s.scalars(select(Serre)).first()
                if serre is None:
                    return
                today = now.astimezone(ZoneInfo(serre.fuseau)).date()
                for jour in (today - timedelta(days=1), today):
                    totals = compute_day(s, jour, now)
                    log.info(
                        "consommation %s : %.3f kWh, %.1f L", jour, totals["kwh"], totals["litres"]
                    )
        except Exception:
            log.exception("calcul de consommation")


def run_sim(args, sessions) -> None:
    from edge.controller.config import DEFAULT_CONFIG
    from edge.controller.service import NODE as CONTROLLER
    from edge.controller.service import build
    from edge.publisher import LoopbackBus, LoopbackPublisher
    from sim.faults import Faults, parse_fault
    from sim.simulation import Simulation

    start = datetime.fromisoformat(args.debut) if args.debut else datetime.now(UTC)
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    bus = LoopbackBus()
    clock = {"t": start}
    ingestor = Ingestor(sessions, clock=lambda: clock["t"])
    ingestor.attach(bus)
    controller = build(args.config or DEFAULT_CONFIG, LoopbackPublisher(CONTROLLER, bus))
    faults = Faults([parse_fault(s, start) for s in args.panne])
    sim = Simulation(LoopbackPublisher("sim", bus), start, args.seed, faults, controller=controller)
    veille = VeilleControleur(sim.pub.publish, lambda: ingestor.zones, lambda: clock["t"])
    veille.attach(bus)
    job = ConsumptionJob(sessions)
    end = start + timedelta(hours=args.duree_h) if args.duree_h else None
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while (end is None or sim.t < end) and not stop.is_set():
            t_real = time.monotonic()
            sim.step()
            clock["t"] = sim.t
            veille.tick(sim.t)
            job.maybe_run(sim.t)
            if args.accel:
                time.sleep(max(0.0, sim.dt / args.accel - (time.monotonic() - t_real)))
    except KeyboardInterrupt:
        pass
    finally:
        sim.close()
        ingestor.close()
        job.maybe_run(sim.t, force=True)
        log.info("%d messages ingérés, %d rejetés", ingestor.recus, ingestor.rejets)


def run_broker(args, sessions) -> None:
    from edge.publisher import MqttPublisher

    reg = reglages()
    pousseur = push.depuis_reglages(reg, sessions)
    ingestor = Ingestor(sessions, nouvelles_critiques=pousseur.alertes if pousseur else None)
    if pousseur is not None:
        pousseur.start()
    ingestor.start()
    client = MqttPublisher(NODE, args.host or reg.mqtt_host, args.port or reg.mqtt_port,
                           role="ingestion", env=reg.mqtt_env("ingestion"))  # fmt: skip
    ingestor.attach(client)
    veille = VeilleControleur(client.publish, lambda: ingestor.zones, lambda: datetime.now(UTC),
                              client.client.is_connected, alertes_ouvertes(sessions),
                              attendu=reg.env == "prod")  # fmt: skip
    veille.attach(client)
    job = ConsumptionJob(sessions)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    depuis, next_sante = datetime.now(UTC), 0.0
    try:
        while not stop.wait(1.0):
            now = datetime.now(UTC)
            veille.tick(now)
            job.maybe_run(now)
            if time.monotonic() >= next_sante:
                next_sante = time.monotonic() + SANTE_S
                sante = Sante(ts=now, depuis=depuis, **ingestor.compteurs())
                client.publish(sante_topic(NODE), sante)
    except KeyboardInterrupt:
        pass
    finally:
        client.close()
        ingestor.close()
        if pousseur is not None:
            pousseur.close()
        log.info(
            "%d messages ingérés, %d rejetés, %d lignes perdues",
            ingestor.recus,
            ingestor.rejets,
            ingestor.perdus,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="URL SQLAlchemy (défaut : $SERREIA_DB ou le compose)")
    parser.add_argument("--host", help="broker MQTT (défaut : $SERREIA_MQTT_HOST, localhost)")
    parser.add_argument("--port", type=int, help="défaut : $SERREIA_MQTT_PORT, 1883")
    parser.add_argument("--seed-config", type=Path, help="charger ce serre.yaml au démarrage")
    parser.add_argument("--sim", action="store_true", help="simulateur + contrôleur intégrés")
    parser.add_argument("--accel", type=float, default=0.0, help="--sim : facteur (0 : max)")
    parser.add_argument("--duree-h", type=float, help="--sim : durée simulée (h)")
    parser.add_argument("--debut", help="--sim : date de début ISO (défaut : maintenant)")
    parser.add_argument("--seed", type=int, default=0, help="--sim : graine")
    parser.add_argument("--panne", action="append", default=[], help="--sim : sim/faults.py")
    parser.add_argument("--config", type=Path, help="--sim : serre.yaml du contrôleur")
    args = parser.parse_args()

    try:
        reg = reglages()
        reg.verifier(db=args.db, mqtt_role=None if args.sim else "ingestion")
    except ReglagesInvalides as e:
        sys.exit(f"backend.ingestion : {e}")
    journaux.configurer(format=reg.log_format)
    log.info("réglages : %s", reg.resume(db=args.db))
    engine = make_engine(args.db)
    init_db(engine)
    sessions = make_sessions(engine)
    seed_config = args.seed_config or (args.config if args.sim else None)
    if args.sim and seed_config is None:
        from edge.controller.config import DEFAULT_CONFIG

        seed_config = DEFAULT_CONFIG
    if seed_config is not None:
        from edge.controller.config import load_greenhouse

        with sessions.begin() as s:
            seed(s, load_greenhouse(seed_config))
    (run_sim if args.sim else run_broker)(args, sessions)


if __name__ == "__main__":
    main()
