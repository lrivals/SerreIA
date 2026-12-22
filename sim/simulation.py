"""Simulated greenhouse on MQTT: weather + zone models + emulated nodes (docs/06 §5).

Default layout, the one of `edge/controller/serre.yaml`:
- z1, soil: air node esp32-01 (SHT41, BMP280, GY-302, SCD41, HLK-LD2450), soil node
  esp32-02 (probes z1-A1, z1-A2);
- z2, hydro NFT: solution node esp32-03 (pH, EC, DS18B20, tank level), air node esp32-05;
- actuator nodes esp32-04 (z1) and esp32-06 (z2);
- cameras cam-z1-a (z1-A1 tomato, z1-A2 basil, one region each) and cam-z2-a (z2-A1).

With the controller attached, the actuator nodes watch its status (docs/18 C4) and the fault
`deconnexion:pi-controller@a-b` stops it: no tick, LWT `offline`, then `online` again (the
scenario `controleur_plante`). `deconnexion:<actuator node>` cuts that node from the broker:
commands are lost and the node falls back to its degraded mode after 2 min.
`muet:pi-controller@a-b` freezes it while connected: `online` stays, no tick and no counters
on `sante` (published after each tick, as `serve` does), so the nodes fall back after 2 min
without a new beat (the scenario `controleur_fige`).
`deconnexion:broker` cuts every node and, on the in-memory bus, loses every message while the
controller keeps running (the scenario `broker_coupe`); on a real broker, only the nodes.
`actionneur_hs:z1/chauffage@a-b` breaks an actuator: the node reports it on, the zone model
sees it off (the scenario `hiver_gel`).
`config_log` keeps each configuration version the controller ticked with (`config_a_chaud`).
`modele` choisit le modèle des zones (`sim/model.py`, docs/18 S3) : `simple` par défaut,
`physique` sur demande ou quand le scénario le demande (`modele_physique: true`).
"""

import logging
import threading
import time
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np

from common.mqtt import (
    CAPTURE,
    SUBSCRIPTIONS,
    Actuator,
    CaptureRequest,
    Decision,
    SensorType,
    TopicKind,
    decision_topic,
    decode,
    parse_topic,
    sante_topic,
    status_topic,
)

from .degraded import CONTROLLER_NODE
from .faults import Faults
from .model import MODELES, ZoneParams
from .nodes import ActuatorNode, SensorNode, SimCamera
from .weather import Weather

log = logging.getLogger(__name__)

AIR = [
    SensorType.TEMPERATURE,
    SensorType.HUMIDITE,
    SensorType.PRESSION,
    SensorType.LUX,
    SensorType.CO2,
    SensorType.PRESENCE,
]
SOLUTION = [SensorType.PH, SensorType.EC, SensorType.TEMP_EAU, SensorType.NIVEAU_CUVE]
CLIMATE = [
    Actuator.VENTILO,
    Actuator.CHAUFFAGE,
    Actuator.BRUMISATEUR,
    Actuator.LED,
    Actuator.POMPE_NUTRI,
]
HYDRO = [
    Actuator.VENTILO,
    Actuator.LED,
    Actuator.POMPE_NUTRI,
    Actuator.POMPE_PH_DOWN,
    Actuator.POMPE_NUTRI_A,
    Actuator.POMPE_NUTRI_B,
]


@dataclass
class Layout:
    zones: dict[str, ZoneParams]
    sensor_nodes: list[SensorNode]
    actuators: dict[str, list[Actuator]]
    actuator_nodes: dict[str, str]  # zone -> node that drives its actuators
    cameras: list[SimCamera] = field(default_factory=list)


def default_layout(seed: int = 0) -> Layout:
    rng = np.random.default_rng(seed)
    emps = ["z1-A1", "z1-A2"]
    return Layout(
        zones={"z1": ZoneParams(emplacements=emps), "z2": ZoneParams(hydro=True, transmission=0.6)},
        sensor_nodes=[
            SensorNode("esp32-01", "z1", [(s, None) for s in AIR], rng=rng, radar=True),
            SensorNode("esp32-02", "z1", [(SensorType.HUMIDITE_SOL, e) for e in emps], rng=rng),
            SensorNode("esp32-03", "z2", [(s, None) for s in SOLUTION], rng=rng),
            SensorNode("esp32-05", "z2", [(s, None) for s in AIR[:4]], rng=rng),
        ],
        actuators={"z1": CLIMATE, "z2": HYDRO},
        actuator_nodes={"z1": "esp32-04", "z2": "esp32-06"},
        cameras=[
            SimCamera(
                "cam-z1-a",
                "z1",
                {"z1-A1": (0.0, 0.0, 0.5, 1.0), "z1-A2": (0.5, 0.0, 0.5, 1.0)},
                {"z1-A1": "tomate", "z1-A2": "basilic"},
            ),
            SimCamera("cam-z2-a", "z2", {"z2-A1": None}, {"z2-A1": "laitue"}),
        ],
    )


class Simulation:
    """`step()` advances the simulated time by `dt` seconds. The controller, if attached,
    ticks every `tick_s` of simulated time with the simulated clock. `restart(now)` builds
    a new controller from the saved state, for the `redemarrages` of a scenario."""

    def __init__(
        self,
        publisher,
        start: datetime | None = None,
        seed: int = 0,
        faults: Faults | None = None,
        layout: Layout | None = None,
        controller=None,
        dt: float = 10.0,
        tick_s: float = 10.0,
        scenario=None,
        restart=None,
        modele: str | None = None,
    ):
        self.pub, self.t, self.dt = publisher, start or datetime.now(UTC), dt
        self.t0 = self.t
        self.faults = faults or Faults()
        self.layout = layout or default_layout(seed)
        # sim.scenario.Scenario: forced weather and quantities, fake vision (docs/16)
        self.scenario = scenario.injector(self.layout) if scenario is not None else None
        self.weather = Weather(seed)
        if modele is None:
            physique = scenario is not None and scenario.modele_physique
            modele = "physique" if physique else "simple"
        if modele not in MODELES:
            raise ValueError(f"modèle {modele!r} inconnu ({', '.join(MODELES)})")
        self.modele = modele
        self.models = {
            z: MODELES[modele](z, p, seed + i) for i, (z, p) in enumerate(self.layout.zones.items())
        }
        # zone -> its actuator node (one node may drive several zones)
        self.act_nodes: dict[str, ActuatorNode] = {}
        for node_id in dict.fromkeys(self.layout.actuator_nodes.values()):
            zones = [z for z, n in self.layout.actuator_nodes.items() if n == node_id]
            acts = {z: self.layout.actuators[z] for z in zones}
            # without a controller (simulator alone), no controller to watch
            node = ActuatorNode(node_id, acts, watch_controller=controller is not None)
            self.act_nodes |= dict.fromkeys(zones, node)
        self.controller, self.tick_s, self._next_tick = controller, tick_s, self.t
        self.restart = restart
        self.proposed: dict[str, Decision] = {}  # rule id -> last `proposee` (validations)
        if controller is not None:  # node clocks compared on the simulated time (docs/18 M3)
            controller.state.clock = lambda: self.t
        self.lock = threading.Lock()
        self.offline: set[str] = set()
        for n in self._nodes():
            publisher.publish(status_topic(n), "online")
        self.controller_online: bool | None = None  # last retained status of the controller
        self.controller_down = False  # fault deconnexion:pi-controller
        self.config_log: list[tuple[datetime, int]] = []  # (t, version) at each change
        for node in self._actuator_nodes():
            for pattern in node.topics():
                publisher.subscribe(pattern, self._on_command)
            node.start(self.t)
        publisher.subscribe(status_topic(CONTROLLER_NODE), self._on_controller_status)
        self.controller_sante: int | None = None  # key of the last retained counters
        publisher.subscribe(sante_topic(CONTROLLER_NODE), self._on_controller_sante)
        self._flush_states()
        if controller is not None:
            controller.subscribe()
        if scenario is not None and scenario.validations:
            publisher.subscribe(SUBSCRIPTIONS[TopicKind.DECISION], self._on_decision)

    def _on_decision(self, topic: str, payload: bytes) -> None:
        d: Decision = decode(topic, payload)
        if d.statut == "proposee":
            self.proposed[d.regle.id] = d

    def _scenario_controller(self, t: datetime) -> None:
        """Restarts of the controller and validations by the user (docs/16, docs/18 C3)."""
        if self.restart is not None:
            down = self.scenario.controller_down(t)
            if down and self.controller is not None:
                node = self.controller.publisher.node
                self.controller.stop(t)  # SIGTERM: the state is saved
                self.controller = None
                self.pub.publish(status_topic(node), "offline")  # the broker's LWT
            elif not down and self.controller is None:
                self.controller = self.restart(t)
                self.controller.state.clock = lambda: self.t
                self.controller.subscribe()
                self._next_tick = t
        for regle in self.scenario.due_validations(t):
            d = self.proposed.get(regle)
            if d is None:
                log.warning("validation de %s : aucune proposition", regle)
                continue
            self.pub.publish(decision_topic(d.zone), d.model_copy(update=dict(statut="validee")))

    def _actuator_nodes(self) -> list[ActuatorNode]:
        return list({n.id: n for n in self.act_nodes.values()}.values())

    def _nodes(self) -> list[str]:
        return [n.id for n in [*self.layout.sensor_nodes, *self._actuator_nodes()]]

    def _on_command(self, topic: str, payload: bytes) -> None:
        with self.lock:
            parsed = parse_topic(topic)
            if parsed.subject == CAPTURE:
                req: CaptureRequest = decode(topic, payload)
                for cam in self.layout.cameras:
                    if cam.zone == parsed.scope and req.camera in (None, cam.id):
                        cam.requested = True  # captured at the next step
            elif parsed.scope in self.act_nodes:
                self.act_nodes[parsed.scope].on_command(topic, payload, self.t)
        self._flush_states()

    def _on_controller_status(self, topic: str, payload: bytes) -> None:
        with self.lock:
            self.controller_online = decode(topic, payload) == "online"
            for node in self._actuator_nodes():
                node.on_status(self.controller_online, self.t)

    def _on_controller_sante(self, topic: str, payload: bytes) -> None:
        with self.lock:
            self.controller_sante = zlib.crc32(payload)
            for node in self._actuator_nodes():
                node.on_sante(self.controller_sante, self.t)

    def _flush_states(self) -> None:
        for node in self._actuator_nodes():
            for topic, state in node.drain():
                self.pub.publish(topic, state)

    def step(self) -> None:
        with self.lock:
            self.t += timedelta(seconds=self.dt)
            t = self.t
            bus = getattr(self.pub, "bus", None)
            if bus is not None and hasattr(bus, "cut"):
                bus.cut = self.faults.broker_down(t)
            w = self.weather.step(t, self.dt)
            if self.scenario is not None:
                w = self.scenario.weather(t, w)
            for zone, model in self.models.items():
                act_node = self.act_nodes[zone]
                if self.faults.tank_empty(zone, t):
                    model.niveau = 0.0
                levels = {
                    a: 0.0 if self.faults.broken(zone, a, t) else v
                    for a, v in act_node.levels(zone).items()
                }  # a broken actuator (`actionneur_hs`) is on for the node, without effect
                model.step(t, self.dt, w, levels)
                if self.scenario is not None:
                    self.scenario.force(zone, model, t, self.dt)
                act_node.tank[zone] = model.niveau if model.p.hydro else 100.0
            for act_node in self._actuator_nodes():
                down = self.faults.disconnected(act_node.id, t)
                if act_node.connected and down:
                    act_node.connected = False
                elif not act_node.connected and not down:  # retained status at reconnection
                    act_node.connected = True
                    if self.controller_online is not None:
                        act_node.on_status(self.controller_online, t)
                    if self.controller_sante is not None:
                        act_node.on_sante(self.controller_sante, t)
                act_node.step(t)
            out = []
            for node in self.layout.sensor_nodes:
                truth = self.models[node.zone].readings()
                readings = node.poll(t, truth, self.faults)
                for topic, r in readings:
                    if node.zone in self.act_nodes:
                        sensor = SensorType(parse_topic(topic).subject)
                        self.act_nodes[node.zone].on_reading(node.zone, sensor, r, t)
                out += readings
            for cam in self.layout.cameras:
                out += cam.poll(t, self.faults)
            if self.scenario is not None:
                out += self.scenario.vision(t)
            status = []
            for n in self._nodes():
                down = self.faults.disconnected(n, t)
                if down and n not in self.offline:
                    self.offline.add(n)
                    status.append((status_topic(n), "offline"))  # the broker's LWT
                elif not down and n in self.offline:
                    self.offline.discard(n)
                    status.append((status_topic(n), "online"))
        for topic, message in status + out:
            self.pub.publish(topic, message)
        self._flush_states()
        if self.scenario is not None:
            self._scenario_controller(t)
        if self.controller is None:
            return
        down = self.faults.disconnected(CONTROLLER_NODE, t, broker=False)
        if down != self.controller_down:  # crash (the broker's LWT), then restart
            self.controller_down = down
            self.pub.publish(status_topic(CONTROLLER_NODE), "offline" if down else "online")
            self._flush_states()
            if not down:  # first tick one period after `online`, as `serve` does: the nodes
                self._next_tick = t + timedelta(seconds=self.tick_s)  # left degraded mode
        if not down and t >= self._next_tick:
            self._next_tick = t + timedelta(seconds=self.tick_s)
            if self.faults.silent(CONTROLLER_NODE, t):  # frozen: no tick, no counters
                return
            self.controller.tick(t)
            if self.controller.publisher is not None:  # the beat of `serve` (docs/18 C4)
                self.controller.publisher.publish(sante_topic(CONTROLLER_NODE),
                                                  self.controller.sante(t))  # fmt: skip
            version = self.controller.greenhouse.version
            if not self.config_log or self.config_log[-1][1] != version:
                self.config_log.append((t, version))

    def run(
        self,
        duration_s: float | None = None,
        accel: float | None = None,
        stop: threading.Event | None = None,
    ) -> None:
        """Simulated `duration_s` (None: forever), `accel` x real time (None: at full speed)."""
        end = None if duration_s is None else self.t + timedelta(seconds=duration_s)
        while (end is None or self.t < end) and not (stop and stop.is_set()):
            t_real = time.monotonic()
            self.step()
            if accel:
                time.sleep(max(0.0, self.dt / accel - (time.monotonic() - t_real)))

    def close(self) -> None:
        for n in self._nodes():
            self.pub.publish(status_topic(n), "offline")
