"""HTTP API and web UI (docs/12).

python -m backend.api [--db URL] [--host pi.local] [--port 1883] [--http-port 8000]
python -m backend.api --mqtt none            # read-only: no validation, no manual action
python -m backend.api --mqtt sim             # simulated greenhouse, no broker (docs/12 §5)
python -m backend.api --mqtt sim --panne maladie:z1-A1/tomate/maladie/mildiou@15
python -m backend.api --mqtt sim --scenario journee --accel 60   # scripted scenario (docs/16)
python -m backend.api --mqtt sim --sim-fatal  # the API stops (code 1) if the simulation dies
python -m backend.api --historique data/scenarios/mildiou       # frozen history, read-only
python -m backend.api --agent none           # without the conversational agent (docs/11)
python -m backend.api --openapi frontend/src/api/openapi.json   # schema for the front

Settings come from `backend.settings` (docs/18 A4), logged once at startup with the
secrets masked; with `SERREIA_ENV=prod` the API refuses to start without `SERREIA_UI_PASSWORD`,
with the compose database and its known password, or (`--mqtt broker`) without its MQTT
account. The UI is served on the same port once built (`make front-build`). `SERREIA_UI_PASSWORD`
protects the whole API and the WS (docs/12 §1, docs/18 A2) but `GET /healthz` (systemd,
deployment) and `GET /metrics` from the machine itself (docs/18 A5); `SERREIA_UPLOAD_TOKEN` the
upload of the captures by the Pi, `SERREIA_IMAGES_QUOTA_MO` caps their disk space (5 Go by
default, 0: no limit). `--install` / `--rsync`: where `POST /api/config/publier` installs
serre.yaml (local controller, Pi).

The agent uses Claude (`SERREIA_AGENT_MODEL`, default claude-sonnet-5-5) with the
credentials of the Anthropic SDK (`ANTHROPIC_API_KEY` or an `ant auth login` profile);
without the `anthropic` package the /agent routes answer 503, the rest works the same.
"""

import argparse
import json
import logging
import os
import signal
import sys
from pathlib import Path

import uvicorn

from common import journaux

from ..db.session import init_db, make_engine, make_sessions
from ..settings import ReglagesInvalides, reglages, secret_value
from .app import Settings, create_app

NODE = "backend-api"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="URL SQLAlchemy (défaut : $SERREIA_DB)")
    parser.add_argument("--mqtt", choices=["broker", "sim", "none"], default="broker")
    parser.add_argument("--host", help="broker MQTT (défaut : $SERREIA_MQTT_HOST, localhost)")
    parser.add_argument("--port", type=int, help="défaut : $SERREIA_MQTT_PORT, 1883")
    parser.add_argument("--http-host", default="127.0.0.1")
    parser.add_argument("--http-port", type=int, default=8000)
    parser.add_argument("--agent", choices=["claude", "none"], default="claude")
    parser.add_argument("--images", type=Path, help="captures reçues (défaut : data/images)")
    parser.add_argument("--install", type=Path, help="serre.yaml installé à la publication")
    parser.add_argument("--rsync", help="destination rsync de serre.yaml à la publication")
    parser.add_argument(
        "--config-out", type=Path, help="versions de serre.yaml (data/serre_config)"
    )
    parser.add_argument("--config", type=Path, help="--mqtt sim : serre.yaml du contrôleur")
    parser.add_argument("--accel", type=float, default=1.0, help="--mqtt sim : facteur")
    parser.add_argument("--prefill-h", type=float,
                        help="--mqtt sim : heures simulées d'avance au démarrage "
                             "(défaut 24, 0 avec --scenario)")  # fmt: skip
    parser.add_argument("--panne", action="append", default=[],
                        help="--mqtt sim : panne de sim/faults.py")  # fmt: skip
    parser.add_argument("--scenario", help="--mqtt sim : scénario de sim/scenarios/ (docs/16)")
    parser.add_argument("--modele", choices=["simple", "physique"],
                        help="--mqtt sim : modèle des zones (docs/18 S3), défaut : celui du "
                             "scénario, sinon simple")  # fmt: skip
    parser.add_argument("--sim-fatal", action="store_true",
                        help="--mqtt sim : arrêter l'API (code 1) si la simulation "
                             "s'arrête sur une erreur")  # fmt: skip
    parser.add_argument("--historique", type=Path,
                        help="historique figé d'un scénario (sim --figer) : sa base, "
                             "horloge arrêtée à sa fin, lecture seule")  # fmt: skip
    parser.add_argument("--openapi", type=Path, help="écrire le schéma OpenAPI et sortir")
    args = parser.parse_args()
    if args.sim_fatal and args.mqtt != "sim":
        parser.error("--sim-fatal ne sert qu'avec --mqtt sim")

    try:
        reg = reglages()
    except ReglagesInvalides as e:
        sys.exit(f"backend.api : {e}")
    journaux.configurer(format=reg.log_format)
    settings = settings_of(reg, args)
    if args.config_out:
        settings.config_out = args.config_out
    if args.openapi:
        app = create_app(make_sessions(make_engine("sqlite://")), settings=settings)
        args.openapi.parent.mkdir(parents=True, exist_ok=True)
        args.openapi.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=1))
        return

    clock = None
    if args.historique:
        from sim.figer import end_of

        args.db, args.mqtt = f"sqlite:///{args.historique / 'serre.db'}", "none"
        end = end_of(args.historique)
        clock = lambda: end  # noqa: E731
        logging.info("historique figé %s, horloge arrêtée à %s", args.historique, end)
    try:
        reg.verifier(db=args.db, mqtt_role="api" if args.mqtt == "broker" else None, ui=True)
    except ReglagesInvalides as e:
        sys.exit(f"backend.api : {e}")
    logging.info("réglages : %s", reg.resume(db=args.db))
    engine = make_engine(args.db)
    init_db(engine)
    sessions = make_sessions(engine)
    pub, runner = None, None
    if args.mqtt == "broker":
        from edge.publisher import MqttPublisher

        pub = MqttPublisher(NODE, args.host or reg.mqtt_host, args.port or reg.mqtt_port,
                            role="api", env=reg.mqtt_env("api"))  # fmt: skip
    elif args.mqtt == "sim":
        runner = _simulation(sessions, args)
        pub, clock = runner.publisher, runner.clock
    agent = _agent(sessions, pub, clock) if args.agent == "claude" else None
    try:
        app = create_app(sessions, pub, clock=clock, agent=agent, settings=settings, sim=runner)
        uvicorn.run(app, host=args.http_host, port=args.http_port, **http_options(reg))
    finally:
        if runner is not None:
            runner.close()
        elif pub is not None:
            pub.close()
    if runner is not None and runner.erreur is not None and args.sim_fatal:
        sys.exit(1)  # systemd (Restart=on-failure) sees a failure


def http_options(reg) -> dict:
    """uvicorn options: the client IP is read from X-Forwarded-For only when the connection
    comes from one of the trusted proxies `SERREIA_PROXIES` (docs/18 A2). With
    `SERREIA_LOG_FORMAT=json`, uvicorn leaves the logging alone: its lines (access log
    included, with the `request_id`) come out in JSON like the others (docs/18 A5)."""
    options = dict(proxy_headers=True, forwarded_allow_ips=reg.proxies)
    if reg.log_format == "json":  # uvicorn and its access log go through the root logger
        options["log_config"] = None
    return options


def settings_of(reg, args) -> Settings:
    """Settings of the app from `backend.settings` and the command line (which wins)."""
    return Settings(password=secret_value(reg.ui_password), secret=reg.ui_secret,
                    upload_token=secret_value(reg.upload_token), images=args.images or reg.images,
                    images_quota=reg.images_quota(), config_install=args.install,
                    config_rsync=args.rsync, push=reg.push, push_sujet=reg.push_sujet,
                    push_cle=reg.push_cle())  # fmt: skip


def fatal_on_stop(runner, kill=None) -> None:
    """`--sim-fatal` (docs/18 A7): when the simulation thread dies, SIGTERM to the process;
    uvicorn stops cleanly, then `main` exits with the code 1."""
    kill = kill or (lambda: os.kill(os.getpid(), signal.SIGTERM))

    def stop(erreur: str | None) -> None:
        logging.critical("simulation arrêtée (%s) : arrêt de l'API (--sim-fatal)", erreur)
        kill()

    runner.on_stop.append(stop)


def _simulation(sessions, args):
    from edge.controller.config import DEFAULT_CONFIG, load_greenhouse

    from ..db.seed import seed
    from .sim import SimRunner

    scenario = None
    if args.scenario:
        from sim.scenario import Scenario

        scenario = Scenario.load(args.scenario)
    with sessions.begin() as s:  # a scenario in the past: plants placed before its start
        seed(s, load_greenhouse(args.config or DEFAULT_CONFIG),
             scenario.debut if scenario else None)  # fmt: skip
    prefill = args.prefill_h if args.prefill_h is not None else (0.0 if scenario else 24.0)
    runner = SimRunner(sessions, args.config, args.accel, prefill, pannes=args.panne,
                       scenario=scenario, modele=args.modele)  # fmt: skip
    if args.sim_fatal:
        fatal_on_stop(runner)  # before the start: a death during the catch-up counts too
    runner.start()
    return runner


def _agent(sessions, pub, clock=None):
    from ..agent.config import AgentConfig
    from ..agent.loop import Agent

    try:
        from ..agent.llm import ClaudeLLM

        llm = ClaudeLLM(AgentConfig())
    except ImportError:
        logging.warning("paquet anthropic absent : agent désactivé (pip install anthropic)")
        return None
    logging.info("agent : %s", llm.modele)
    return Agent(sessions, llm, pub, clock=clock)


if __name__ == "__main__":
    main()
