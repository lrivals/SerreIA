"""Greenhouse controller (docs/06 §4, docs/10): levels 0 → 2, decisions, commands.

    python -m edge.controller [--mqtt none] [--config edge/controller/serre.yaml]

Every tick (10 s), for each zone of `serre.yaml`:
1. proposals of the safety level (`safety.watch`), the risk index (`risk`), the forecast
   (`forecast.Level2`, when a model exists), the regulation rules (`rules`) and the
   "classification → action" rules (`vision_rules`);
2. arbitration per actuator: a safety "off" always wins, otherwise the "on" of the highest
   priority; orders matching the real state (`etat/`) or a command still unconfirmed are
   dropped, so routines produce one decision per regulation cycle, not one per tick;
   A rule whose order is already satisfied by another one is attached to it: the decision
   says so (`maintien:`), and that other rule does not stop the actuator before the end; a
   regulation that takes over an actuator already on says so too (`reprise:`). Both are
   published even when the decision carries nothing else (docs/24 P5, L5-e);
3. every remaining order goes through `safety.check` (refused → decision
   `bloquee_securite` + alert, shortened → noted); a refusal is traced once while its
   limit holds, also between two requests of a rule that pulses (docs/24 P5, L5-d);
4. publication: `serre/<zone>/decision` first, then the `Command`s whose `raison` is
   "<decision id> | <text>", the capture requests, then the alerts (once while their
   condition holds, an info when it ends). Plant health states ("plante:z1-A1 malade") are
   only labels of the decision: the server applies them.

An exception in one step of one zone never stops the others (docs/18 C2): it is logged, the
alerts of the zone are kept as they are, and after `MAX_ERREURS` ticks in a row an alert
`controleur.erreur` is published. The safety level runs first and apart from the rules.

Life cycle (docs/10 §4): a proposal with `validation` gives a decision `proposee` (its
`ordres`, no command) that expires after `regles.expiration_s`. A decision received on
`serre/+/decision` with the status `validee` (the user validated a proposal of the
controller or of the agent, or a manual action) runs at the next tick through
`safety.check`, and is published again under the same id, `executee` or
`bloquee_securite`; `rejetee` forgets the proposal.

Health (docs/18 A5): after every tick the service publishes its counters (ticks, ticks in
error, duration of the last tick) on `serre/pi-controller/sante`, retained. The `status`
stays the bare `online` / `offline` that the actuator nodes read (docs/18 C4).

Restarts (docs/18 C3, `persist.py`): with a state directory (`--etat`, `data/controleur` by
default), the state is saved every minute and at the stop (`SIGTERM`), and read back at the
start: a proposal waiting for the user survives, open alerts are not published again, the
DLI of the day goes on. `--sans-etat` starts empty, as `build` does by default (tests).
"""

import argparse
import logging
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from common import journaux
from common.mqtt import (
    SUBSCRIPTIONS,
    Actuator,
    Alert,
    CaptureRequest,
    Decision,
    Sante,
    TopicKind,
    alert_topic,
    capture_topic,
    cmd_topic,
    decision_topic,
    decode,
    parse_topic,
    sante_topic,
)

from . import risk, safety, stages
from .config import DEFAULT_CONFIG, ConfigWatcher, Greenhouse
from .context import Ctx, make_ctx
from .decisions import DecisionFactory, Order, Proposal
from .forecast import Level2, load_forecaster, outdoor_history
from .persist import MAX_AGE, Store
from .rules import Rules
from .state import GreenhouseState, Pending, ZoneState
from .vision_rules import VisionRules

log = logging.getLogger("controller")

NODE = "pi-controller"
ROLE = "controleur"  # account on the broker (backend/mosquitto/acl)
PENDING_TIMEOUT = timedelta(seconds=120)  # an unconfirmed command is re-sent after this
MAX_ERREURS = 3  # failed ticks in a row of a zone before the alert
MAX_DONE = 1000  # ids kept: validated decisions already run (redelivery), proposals issued


@dataclass
class Controller:
    config: ConfigWatcher | Greenhouse
    publisher: object = None  # edge.publisher.Publisher; None: outputs only returned
    level2: Level2 = field(default_factory=lambda: Level2(None))
    state: GreenhouseState = field(default_factory=GreenhouseState)
    persist: Store | None = None  # state directory (docs/18 C3); None: nothing kept

    def __post_init__(self):
        self.rules = Rules()
        self.vision_rules = VisionRules()
        self.factory = DecisionFactory()
        self.alerts: dict[str, tuple[str, str | None]] = {}  # key -> (zone, end message)
        # Refused order per `…/bloque/…` key: the refusal stays traced once while its limit
        # holds, even when the rule does not ask again (docs/24 P5, L5-d).
        self.refus: dict[str, tuple[Order, str]] = {}  # key -> (order, limit)
        self.latched: set[str] = set()  # Proposal.key already acted on (docs/10 §5)
        self.proposals: dict[str, Decision] = {}  # id -> decision `proposee` waiting
        self.issued: dict[str, Decision] = {}  # id -> every recent `proposee`, even expired
        self.validated: list[Decision] = []  # received `validee`, run at the next tick
        self.done: dict[str, None] = {}  # ids of validated decisions already run
        self.lock = threading.Lock()
        self.published: list[tuple[str, object]] = []
        self.stades: dict[str, str] = {}  # plant with an automatic stage -> stage last seen
        self.erreurs: dict[str, int] = {}  # zone -> failed ticks in a row
        self.failed: set[str] = set()  # zones with an error in the current tick
        self.tick_ok = True  # last tick: at least one zone went through (watchdog)
        self.depuis: datetime | None = None  # first tick (docs/18 A5)
        self.ticks = 0
        self.ticks_erreur = 0  # ticks with an error in a zone, or failed as a whole
        self.duree_tick_s: float | None = None
        self.stopped = False  # after `stop`: deaf and idle (restart in the simulator)
        gh = self.greenhouse
        self.state.tz = ZoneInfo(gh.cfg.fuseau)
        self.state.lux_to_ppfd = gh.cfg.lumiere.lux_vers_ppfd
        self.state.saut_max = dict(gh.cfg.securite.saut_max)

    @property
    def greenhouse(self) -> Greenhouse:
        return self.config.get() if isinstance(self.config, ConfigWatcher) else self.config

    # --- input --------------------------------------------------------------------------

    def on_message(self, topic: str, payload: bytes) -> None:
        with self.lock:
            if self.stopped:
                return
            try:
                if parse_topic(topic).kind is TopicKind.DECISION:
                    self.on_decision(decode(topic, payload))
                else:
                    self.state.on_message(topic, payload)
            except ValueError as e:
                log.warning("message ignoré %s : %s", topic, e)

    def on_decision(self, d: Decision) -> None:
        """Answers of the user or the agent; the controller's own messages are ignored.

        A `validee` decision of a rule (numeric `niveau`) runs only if this controller
        proposed it, with the orders and the deadline it proposed, not the received ones
        (docs/18 M2). Manual and agent decisions are born `validee` in the API, the only
        other account allowed to publish decisions (backend/mosquitto/acl).
        """
        if d.statut == "validee" and d.id not in self.done:
            if isinstance(d.niveau, int):
                own = self.issued.get(d.id)
                if own is None:
                    log.warning(
                        "décision validée %s ignorée : non proposée par le contrôleur", d.id
                    )
                    return
                d = own.model_copy(update=dict(statut="validee", explication=d.explication))
            self.validated.append(d)
        elif d.statut in ("rejetee", "expiree"):
            self.proposals.pop(d.id, None)

    def subscribe(self) -> None:
        kinds = (TopicKind.CAPTEUR, TopicKind.ETAT, TopicKind.STATUS, TopicKind.VISION)
        for kind in (*kinds, TopicKind.DECISION):
            self.publisher.subscribe(SUBSCRIPTIONS[kind], self.on_message)

    # --- tick ---------------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> list[tuple[str, object]]:
        now = now or datetime.now(UTC)
        t0 = time.perf_counter()
        self.depuis = self.depuis or now
        self.ticks += 1
        with self.lock:
            if self.stopped:
                return []
            if isinstance(self.config, ConfigWatcher):
                self.config.on_day(now)
            gh = self.greenhouse
            self.failed = set()
            ctxs: dict[str, Ctx] = {}
            for z in gh.cfg.zones:
                with self._guard(z.id, "contexte"):
                    ctxs[z.id] = make_ctx(gh, self.state.zone(z.id), now)
            proposals = [p for p in stages.changes(gh, self.stades) if p.zone in ctxs]
            self.stades = stages.auto_stages(gh)
            self.level2.dehors = outdoor_history(self.state)
            for zone, ctx in ctxs.items():
                for step in (
                    safety.watch_zone,
                    risk.mildew,
                    risk.botrytis,
                    self.level2.evaluate,
                    self.rules.evaluate,
                    self.vision_rules.evaluate,
                ):
                    with self._guard(zone, getattr(step, "__qualname__", repr(step))):
                        proposals += step(ctx)
            for zone in list(ctxs)[:1]:
                with self._guard(zone, "safety.watch_nodes"):
                    proposals += safety.watch_nodes(self.state, ctxs)
            out = self._lifecycle(ctxs, now)
            out += self._execute(gh, ctxs, proposals, now)
            out += self._errors([z.id for z in gh.cfg.zones], now)
            self.tick_ok = len(self.failed) < len(gh.cfg.zones)
            self.ticks_erreur += bool(self.failed)
            if self.persist is not None:
                self.persist.maybe_save(self, now)
        for topic, message in out:
            if self.publisher is not None:
                self.publisher.publish(topic, message)
        self.published += out
        self.duree_tick_s = time.perf_counter() - t0
        return out

    def sante(self, now: datetime) -> Sante:
        """Counters published on `serre/pi-controller/sante` (docs/18 A5)."""
        return Sante(ts=now, depuis=self.depuis or now, ticks=self.ticks,
                     erreurs=self.ticks_erreur, duree_tick_s=self.duree_tick_s)  # fmt: skip

    def stop(self, now: datetime | None = None) -> None:
        """End of the process (`SIGTERM`): the state is saved, nothing more is done."""
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            if self.persist is not None:
                self.persist.save(self, now or datetime.now(UTC))
                self.persist.close()

    @contextmanager
    def _guard(self, zone: str, step: str):
        """Isolate one step of one zone: the error is logged and counted."""
        try:
            yield
        except Exception:
            self.failed.add(zone)
            if self.erreurs.get(zone, 0) < MAX_ERREURS:  # then the alert: no log flood
                log.exception("zone %s : erreur dans %s", zone, step)

    def _errors(self, zones: list[str], now: datetime) -> list[tuple[str, object]]:
        out: list[tuple[str, object]] = []
        for zone in zones:
            n = self.erreurs.get(zone, 0)
            alert = None
            if zone in self.failed:
                self.erreurs[zone] = n + 1
                if n + 1 == MAX_ERREURS:
                    alert = ("critique", f"{zone} : erreur du contrôleur sur {n + 1} cycles de "
                             "suite, régulation incomplète (voir le journal)")  # fmt: skip
            elif self.erreurs.pop(zone, 0) >= MAX_ERREURS:
                alert = ("info", f"{zone} : contrôleur de nouveau normal")
            if alert is not None:
                niveau, message = alert
                a = Alert(ts=now, niveau=niveau, message=message, source="controleur.erreur")
                out.append((alert_topic(zone), a))
        return out

    def _arbitrate(self, ctxs: dict[str, Ctx], proposals: list[Proposal], now: datetime):
        """Kept orders per proposal (index -> orders)."""
        wanted: dict[tuple[str, str], list[tuple[int, Order]]] = {}
        for i, p in enumerate(proposals):
            if p.validation:  # nothing runs before the user answers
                continue
            for o in p.orders:
                wanted.setdefault((p.zone, o.actuator), []).append((i, o))
        kept: dict[int, list[Order]] = {}
        self.attached: dict[int, list[tuple[Order, str]]] = {}  # (order, rule that runs it)
        for (zone, act), items in wanted.items():
            zs = ctxs[zone].zs
            offs = [(i, o) for i, o in items if not o.is_on]
            ons = [(i, o) for i, o in items if o.is_on]
            safety_off = [(i, o) for i, o in offs if proposals[i].type == "securite"]
            if safety_off:
                choice = safety_off[0]
            elif ons:
                choice = max(ons, key=lambda io: proposals[io[0]].priority)
                i, o = choice
                if _matches(zs, act, o, now):
                    rid, before = proposals[i].regle.id, zs.owner.get(act)
                    if o.owned:  # a regulation: the new rule now owns it
                        zs.owner[act] = rid
                        if before not in (None, rid) and zs.actuator_on(act):
                            # Taken over while on: traced (docs/24 P5, L5-e).
                            self.attached.setdefault(i, []).append((o, before, "reprise"))
                    elif o.duree_s is not None and before not in (None, rid):
                        # Already on for another rule: attach to it (docs/18 C5), traced
                        # once per hold, even with nothing else to publish (L5-e).
                        co = zs.co_owner.get(act)
                        fresh = co is None or co[0] != rid or now >= co[1]
                        zs.co_owner[act] = (rid, now + timedelta(seconds=o.duree_s))
                        zs.rule_fired[rid] = now
                        if fresh:
                            self.attached.setdefault(i, []).append((o, before, "maintien"))
                    continue
            else:
                co = zs.co_owner.get(act)
                if co is not None and now < co[1]:
                    continue
                choice = offs[0]
            i, o = choice
            if not o.is_on and not zs.actuator_on(act) and not _pending_on(zs, act, now):
                continue
            if _matches(zs, act, o, now):
                continue
            kept.setdefault(i, []).append(o)
        return kept

    def _execute(self, gh: Greenhouse, ctxs, proposals: list[Proposal], now: datetime):
        out: list[tuple[str, object]] = []
        kept = self._arbitrate(ctxs, proposals, now)
        active = set()
        for i, p in enumerate(proposals):
            with self._guard(p.zone, p.regle.id):
                out += self._run(gh, ctxs[p.zone], p, kept.get(i, []), i, active, now)

        # A refusal not asked again this tick is kept while its limit still refuses it.
        for key, (order, limite) in list(self.refus.items()):
            ctx = ctxs.get(key.partition("/")[0])
            if key in active:
                continue
            if ctx is not None and safety.check(ctx, order).limite == limite:
                active.add(key)
            else:
                del self.refus[key]
        # The proposals of a zone in error are incomplete: its alerts and latches stay.
        active |= {k for k in self.alerts if self.alerts[k][0] in self.failed}
        active |= {k for k in self.latched if k.partition("/")[0] in self.failed}
        for key in [k for k in self.alerts if k not in active]:
            zone, fin = self.alerts.pop(key)
            self.refus.pop(key, None)
            if fin:
                out.append(
                    (
                        alert_topic(zone),
                        Alert(ts=now, niveau="info", message=fin, source="controller"),
                    )
                )
        self.latched &= active
        return out

    def _run(
        self,
        gh: Greenhouse,
        ctx: Ctx,
        p: Proposal,
        orders: list[Order],
        i: int,
        active: set[str],
        now: datetime,
    ) -> list[tuple[str, object]]:
        """One proposal after the arbitration; adds its alert and latch keys to `active`."""
        out: list[tuple[str, object]] = []
        if p.key is not None:
            active.add(p.key)
        alert = None
        if p.alerte is not None:
            active.add(p.alerte.key)
            if p.alerte.key not in self.alerts:
                self.alerts[p.alerte.key] = (p.zone, p.alerte.fin)
                alert = Alert(
                    ts=now,
                    niveau=p.alerte.niveau,
                    message=p.alerte.message,
                    source=f"{p.origine}/{p.regle.id}",
                )
        if p.validation:
            return self._propose(gh, p, alert, now)
        first = p.key is None or p.key not in self.latched
        plantes = p.plantes if first else []
        consigne = p.consigne if first else None
        if p.key is not None and (plantes or consigne):
            self.latched.add(p.key)
        verdicts = [safety.check(ctx, o) for o in orders]
        refused = [v for v in verdicts if not v.ok]
        for v in refused:
            key = f"{p.zone}/bloque/{p.regle.id}/{v.order.actuator}/{v.limite}"
            active.add(key)
            if key in self.alerts:
                verdicts.remove(v)  # already reported: no new decision
            else:
                self.alerts[key] = (p.zone, None)
            self.refus[key] = (v.order, v.limite)
        effects = (p.captures, plantes, consigne, alert)
        held = self.attached.get(i, [])
        out += self._publish(gh, ctx, p, verdicts, *effects, now, held=held)
        return out

    def _publish(
        self,
        gh: Greenhouse,
        ctx: Ctx,
        p: Proposal,
        verdicts: list[safety.Verdict],
        captures: list[str],
        plantes: list[tuple[str, str]],
        consigne,
        alert: Alert | None,
        now: datetime,
        decision: Decision | None = None,
        held: list[tuple[Order, str, str]] = (),
    ) -> list[tuple[str, object]]:
        """Decision, then its commands, capture requests and alerts. `decision`: a validated
        one, published again under its id instead of a new decision. `held`: orders already
        satisfied by another rule (order, that rule, `maintien` or `reprise`), noted in a
        decision published for them alone if need be (L5-e)."""
        ok = [v for v in verdicts if v.ok]
        refused = [v for v in verdicts if not v.ok]
        if not (ok or refused or alert or captures or plantes or consigne or held):
            return []
        labels = [f"cmd:{v.order.label()}" for v in ok] + (["alerte"] if alert else [])
        labels += [f"bloquee:{v.order.label()} ({v.limite})" for v in refused]
        labels += [f"{kind}:{o.label()} (déjà en marche : {rid})" for o, rid, kind in held]
        labels += [f"capture:{c}" for c in captures]
        labels += [f"plante:{e} {etat}" for e, etat in plantes]
        if consigne is not None:
            labels.append(f"consigne:{consigne.label()}")
        explication = decision.explication if decision else p.explication
        notes = [v.note for v in verdicts if v.note and v.ok]
        if notes:
            explication += f" [sécurité : {'; '.join(notes)}]"
        for o, rid, kind in held:
            if kind == "reprise":
                explication += f" [{o.actuator} déjà en marche ({rid}), repris par cette règle]"
            else:
                explication += f" [{o.actuator} déjà en marche ({rid}), maintenu {o.duree_s:g} s]"
        if refused:
            explication += " [bloqué : " + "; ".join(v.note or v.limite for v in refused) + "]"
        statut = "bloquee_securite" if refused and not ok else "executee"
        actions = [v.order for v in verdicts]
        ordres = [o for o in map(Order.ordre, actions) if o is not None]
        ordres += [o for o in p.ordres() if o.kind != "actionneur"]
        if decision is None:
            decision = self.factory.decision(
                p, now, gh.version, labels, statut, explication, ordres
            )
        else:
            update = dict(actions=labels, statut=statut, explication=explication)
            decision = decision.model_copy(update=update)
        out: list[tuple[str, object]] = [(decision_topic(p.zone), decision)]
        source = "safety" if p.origine == "safety" else p.origine.partition(":")[0]
        zs = ctx.zs
        for v in ok:
            cmd = self.factory.command(v.order, decision, now, source)
            cmd.validate_for(v.order.actuator)
            out.append((cmd_topic(p.zone, v.order.actuator), cmd))
            zs.pending[v.order.actuator] = Pending(v.order.action, v.order.valeur, now)
            if v.order.is_on:
                zs.last_on[v.order.actuator] = now
                if v.order.owned:
                    zs.owner[v.order.actuator] = p.regle.id
        for cam in captures:
            out.append((capture_topic(p.zone), CaptureRequest(ts=now, source=source, camera=cam)))
        if consigne is not None:
            zs.consignes[consigne.nom] = (consigne.delta, now + timedelta(seconds=consigne.duree_s))
        if ok or captures:
            zs.rule_fired[p.regle.id] = now
        if alert is not None:
            out.append((alert_topic(p.zone), alert))
        for v in refused:
            out.append(
                (
                    alert_topic(p.zone),
                    Alert(
                        ts=now,
                        niveau="warning",
                        source=f"safety/{v.limite}",
                        message=f"{p.zone} : {v.order.label()} bloqué ({v.note or v.limite}), "
                        f"décision {decision.id}",
                    ),
                )
            )
        log.info("%s [%s] %s", decision.id, decision.statut, decision.explication)
        return out

    def _propose(self, gh: Greenhouse, p: Proposal, alert: Alert | None, now: datetime):
        """Decision `proposee`: its orders wait for the user; the alert goes out now."""
        out: list[tuple[str, object]] = []
        if p.key is None or p.key not in self.latched:
            if p.key is not None:
                self.latched.add(p.key)
            ordres = p.ordres()
            labels = [f"proposee:{o.label()}" for o in ordres] + (["alerte"] if alert else [])
            expire = now + timedelta(seconds=gh.regles.expiration_s)
            d = self.factory.decision(p, now, gh.version, labels, "proposee", None, ordres, expire)
            self.proposals[d.id] = d
            self.issued[d.id] = d
            while len(self.issued) > MAX_DONE:
                del self.issued[next(iter(self.issued))]
            out.append((decision_topic(p.zone), d))
            log.info("%s [proposee] %s", d.id, d.explication)
        if alert is not None:
            out.append((alert_topic(p.zone), alert))
        return out

    def _lifecycle(self, ctxs: dict[str, Ctx], now: datetime) -> list[tuple[str, object]]:
        """Expired proposals, then the validated decisions received since the last tick."""
        out: list[tuple[str, object]] = []
        for did, d in list(self.proposals.items()):
            if d.expire is not None and now >= d.expire:
                del self.proposals[did]
                out.append((decision_topic(d.zone), d.model_copy(update=dict(statut="expiree"))))
        validated, self.validated = self.validated, []
        for d in validated:
            if d.id in self.done:
                continue
            self.done[d.id] = None
            while len(self.done) > MAX_DONE:
                del self.done[next(iter(self.done))]
            self.proposals.pop(d.id, None)
            ctx = ctxs.get(d.zone)
            if ctx is None:
                log.warning("décision validée %s : zone inconnue %s", d.id, d.zone)
                continue
            if d.expire is not None and now >= d.expire:
                out.append((decision_topic(d.zone), d.model_copy(update=dict(statut="expiree"))))
                continue
            with self._guard(d.zone, f"décision validée {d.id}"):
                out += self._run_validated(ctx, d, now)
        return out

    def _run_validated(self, ctx: Ctx, d: Decision, now: datetime) -> list[tuple[str, object]]:
        p = Proposal(
            zone=d.zone,
            regle=d.regle,
            niveau=d.niveau if isinstance(d.niveau, int) else 1,
            type=d.type,
            explication=d.explication,
            origine=d.origine,
            captures=[o.subject for o in d.ordres if o.kind == "camera"],
            plantes=[(o.subject, o.action) for o in d.ordres if o.kind == "plante"],
        )
        orders = [Order.of(o) for o in d.ordres if o.kind == "actionneur"]
        verdicts = [safety.check(ctx, o) for o in orders]
        effects = (p.captures, p.plantes, None, None)
        out = self._publish(self.greenhouse, ctx, p, verdicts, *effects, now, decision=d)
        if not out:  # nothing to run (empty decision): executed as is
            out = [(decision_topic(d.zone), d.model_copy(update=dict(statut="executee")))]
        return out


def _matches(zs: ZoneState, act: str, o: Order, now: datetime) -> bool:
    """The actuator is already (or about to be) in the state the order asks for. The
    heating is sent again at half its duration: the node stops it at the deadline."""
    if o.is_on and act == Actuator.CHAUFFAGE and o.duree_s is not None:
        last = zs.last_on.get(act)
        if last is None or (now - last).total_seconds() >= o.duree_s / 2:
            return False
    p = zs.pending.get(act)
    if p is not None and now - p.ts < PENDING_TIMEOUT:
        return p.action == o.action and (o.action != "pwm" or p.valeur == o.valeur)
    s = zs.actuators.get(act)
    if s is None:
        return o.action == "off"
    if o.action == "off":
        return s.action == "off"
    return s.action == o.action and (o.action != "pwm" or s.valeur == o.valeur)


def _pending_on(zs: ZoneState, act: str, now: datetime) -> bool:
    p = zs.pending.get(act)
    return p is not None and p.action != "off" and now - p.ts < PENDING_TIMEOUT


def build(
    config: Path = DEFAULT_CONFIG,
    publisher=None,
    persist: Store | None = None,
    now: datetime | None = None,
) -> Controller:
    """`persist`: the state is read back from it (at `now`, the wall clock by default)
    before any message, then saved into it."""
    watcher = ConfigWatcher(config)
    model = watcher.greenhouse.cfg.prevision.modele
    forecaster = load_forecaster(watcher.greenhouse.cfg.resolve(model) if model else None)
    # Node clocks against the wall clock (docs/18 M3); the simulator puts its own.
    state = GreenhouseState(clock=lambda: datetime.now(UTC))
    ctl = Controller(watcher, publisher, Level2(forecaster), state, persist)
    if persist is not None:
        persist.load(ctl, now or datetime.now(UTC))
    return ctl


def serve(ctl: Controller, periode: float, stop: threading.Event, notify=lambda _: None) -> None:
    """Tick every `periode` s until `stop` is set; the state is saved at the end."""
    try:
        while not stop.wait(periode):
            ok = False
            try:
                ctl.tick()
                ok = ctl.tick_ok
            except Exception:  # no watchdog: systemd restarts a controller stuck like this
                log.exception("cycle du contrôleur en échec")
                ctl.ticks_erreur += 1
            if ctl.publisher is not None:  # docs/18 A5
                ctl.publisher.publish(sante_topic(NODE), ctl.sante(datetime.now(UTC)))
            if ok:
                notify("WATCHDOG=1")
    finally:
        ctl.stop()


def main() -> None:
    from edge.publisher import make_publisher
    from edge.sdnotify import sd_notify

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--mqtt", choices=["broker", "none"], default="broker")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--periode", type=float, default=10.0, help="tick (s)")
    parser.add_argument(
        "--etat",
        type=Path,
        default=Path("data/controleur"),
        help="répertoire de l'état gardé entre deux démarrages (docs/18 C3)",
    )
    parser.add_argument(
        "--etat-max-h",
        type=float,
        default=MAX_AGE.total_seconds() / 3600,
        help="instantané plus vieux ignoré au démarrage (h)",
    )
    parser.add_argument("--sans-etat", action="store_true", help="ni relu ni écrit")
    args = parser.parse_args()  # fmt: skip
    journaux.configurer()

    pub = make_publisher(args.mqtt, NODE, args.host, args.port, role=ROLE)
    store = None if args.sans_etat else Store(args.etat, timedelta(hours=args.etat_max_h))
    ctl = build(args.config, pub, store)
    ctl.subscribe()
    sd_notify("READY=1")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        serve(ctl, args.periode, stop, sd_notify)
    except KeyboardInterrupt:
        pass
    finally:
        pub.close()


if __name__ == "__main__":
    main()
