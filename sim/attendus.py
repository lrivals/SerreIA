"""Expected outcome of a scenario (docs/16 §2): `sim/scenarios/<nom>.attendus.yaml`.

    attendus:    # each entry must match at least `min` (default 1), at most `max` decisions
      - {nom: capteur figé, regle: securite.capteur_fige, zone: z1, de: J1 10:00, a: J1 11:00,
         alerte: figé}
      - {nom: dosage pH, regle: ph.dosage, zone: z2, de: J1 13:00, a: J1 14:30,
         actionneur: pompe_ph_down, action: on, max: 3}
    interdits:   # no decision may match
      - {nom: mildiou vu par une caméra, regle: maladie.mildiou.ventilation, preuve_vision: true}

    limites:     # on the real states of the actuators (`etat/`)
      - {nom: pas de cycles courts, actionneur: ventilo, zone: z1, demarrages_h: 6}
      - {nom: chauffage et ventilation, zone: z1, jamais_ensemble: [chauffage, ventilo],
         regle: climat.humidite.ventilation,    # …when this rule switched the second one on
         sauf_hr: 90}                           # …and the air is below this humidity
      - {nom: pas de rafale, de: J0 12:10, a: J0 12:15, commandes_max: 12, fenetre_s: 60}
      - {nom: ventilation à fond, zone: z1, actionneur: ventilo, de: J0 12:00, a: J0 18:00,
         toujours: {action: pwm, valeur: 100}}  # real state all the window long (valeur: min)
    degrade:     # degraded mode of an actuator node (sim/nodes.py), fault from `de` to `a`
      - {nom: repli, noeud: esp32-04, de: J0 12:00, a: J0 12:10,
         entree_s: [120, 140],    # entered between 120 and 140 s after `de`, stayed until `a`
         sortie_s: 30,            # …and left at most 30 s after `a`
         cause: contrôleur}       # text of the cause (« perte MQTT », « contrôleur absent »)
      - {nom: pas de repli, noeud: esp32-04, de: J0 12:00, a: J0 12:02, jamais: true}
    config:      # configuration version the controller ticks with (hot reload)
      - {nom: v2 au tick suivant, version: 2, de: J0 12:00, delai_s: 10, a: J0 14:00}
    dli:         # DLI of the controller at the end = the one of the `lux` readings of the bus
      - {nom: DLI continue, zone: z1, tolerance: 0.02, min: 5}   # (relative gap, mol/m² min)
    drainage:    # pots simulated in litres (sim/substrat.py): drained share of the water brought
      - {nom: drainage de la tomate, zone: z1, emplacement: z1-A1, min: 0.2, max: 0.3,
         eau_consommee_max: 0.45}   # …and never drier than this share of its available water

An entry with `connu: <texte>` is a known gap of the system (docs/16 §6): it is reported
but does not fail the run, and its unexpected success is reported too (to remove `connu`).

Criteria of a decision: `regle`, `zone`, `statut`, `preuve_vision` (vision evidence or
not), `config_version`, window `de`/`a` (times of sim/scenario.py); `actionneur` (+ `action`,
a value or a list): a command of that actuator referencing the decision; `maintien_s`: that actuator
stays in that state at least this long; `alerte`: an alert of the zone containing this
text, published in the window (alone: an alert without a decision criterion).

`verifier` also checks the invariants of docs/16 §3 on the whole bus log: every message
decodes, every command references a decision published before it (versioned rule,
`config_version`), pumps and heating always timed and within `duree_max_s`, a safety
refusal traced once while its cause lasts, no actuator switched off before `marche_min_s`
(except the humidity ventilation when the zone gets cold or the heating runs), dosing pulses
spaced by `impulsion_s + melange_s`, consumption computed when the run was ingested.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from common.mqtt import (
    Actuator,
    ActuatorState,
    Alert,
    Command,
    Decision,
    SensorReading,
    TopicKind,
    decode,
    parse_raison,
    parse_topic,
)

from .scenario import Run, parse_time


@dataclass
class Bus:
    """The decoded bus log of a run, by kind."""

    decisions: list[Decision] = field(default_factory=list)
    commands: list[tuple[str, str, Command]] = field(default_factory=list)  # zone, actuator
    alerts: list[tuple[str, Alert]] = field(default_factory=list)
    states: list[tuple[str, str, ActuatorState]] = field(default_factory=list)
    humidity: list[tuple[str, datetime, float]] = field(default_factory=list)  # zone, ts, %
    lux: list[tuple[str, SensorReading]] = field(default_factory=list)  # zone, reading
    soil: dict[str, list[float]] = field(default_factory=dict)  # emplacement -> probe %
    errors: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, log: list[tuple[str, bytes]]) -> "Bus":
        bus = cls()
        for topic, payload in log:
            try:
                parsed = parse_topic(topic)
                msg = decode(topic, payload)
            except ValueError as e:
                bus.errors.append(f"{topic} : {e}")
                continue
            if parsed.kind is TopicKind.DECISION:
                bus.decisions.append(msg)
            elif parsed.kind is TopicKind.CMD and parsed.subject != "capture":
                bus.commands.append((parsed.scope, parsed.subject, msg))
            elif parsed.kind is TopicKind.CAPTEUR and parsed.subject == "humidite":
                bus.humidity.append((parsed.scope, msg.ts, msg.valeur))
            elif parsed.kind is TopicKind.CAPTEUR and parsed.subject == "lux":
                bus.lux.append((parsed.scope, msg))
            elif parsed.kind is TopicKind.CAPTEUR and parsed.subject == "humidite_sol":
                bus.soil.setdefault(msg.emplacement, []).append(msg.valeur)
            elif parsed.kind is TopicKind.ETAT:
                bus.states.append((parsed.scope, parsed.subject, msg))
            elif parsed.kind is TopicKind.ALERTE:
                bus.alerts.append((parsed.scope, msg))
        return bus

    def commands_of(self, decision_id: str) -> list[tuple[str, str, Command]]:
        return [c for c in self.commands if parse_raison(c[2].raison)[0] == decision_id]

    def runs(self, zone: str, actuator: str, fin: datetime) -> list[tuple[datetime, datetime, str]]:
        """(start, end, rule of the command that started it) of each time it was on."""
        rules = {d.id: d.regle.id for d in self.decisions}
        cmds = [c for z, a, c in self.commands if (z, a) == (zone, actuator) and c.action != "off"]
        out, start = [], None
        for z, a, s in self.states:
            if (z, a) != (zone, actuator):
                continue
            if s.action != "off" and start is None:
                start = s.ts
            elif s.action == "off" and start is not None:
                out.append((start, s.ts))
                start = None
        if start is not None:
            out.append((start, fin))

        def rule(t: datetime) -> str:
            before = [c for c in cmds if c.ts <= t]
            return rules.get(parse_raison(before[-1].raison)[0], "") if before else ""

        return [(a, b, rule(a)) for a, b in out]

    def holders(
        self, zone: str, actuator: str, fin: datetime
    ) -> list[tuple[datetime, datetime, str]]:
        """The runs of `runs`, cut by who holds the actuator (docs/24 P5, L5-e): a decision
        `maintien:<actuator> … N s` gives it to its rule for N s (an attach, docs/18 C5),
        a `reprise:<actuator>` for the rest of the run (a takeover)."""
        label = re.compile(
            rf"^(maintien|reprise):{re.escape(actuator)} [^(]*?(?:(\d+(?:\.\d+)?) s)? \(déjà"
        )
        marks = []  # (ts, kind, seconds, rule)
        for d in self.decisions:
            if d.zone != zone:
                continue
            for a in d.actions:
                m = label.match(a)
                if m:
                    marks.append((d.ts, m[1], float(m[2]) if m[2] else None, d.regle.id))
        out = []
        for a, b, rid in self.runs(zone, actuator, fin):
            inside = sorted(mk for mk in marks if a <= mk[0] < b)
            cuts = sorted({a, b, *(t for t, *_ in inside)}
                          | {min(b, t + timedelta(seconds=n)) for t, k, n, _ in inside
                             if k == "maintien" and n})  # fmt: skip
            for c0, c1 in zip(cuts, cuts[1:], strict=False):
                who = rid
                for t, k, n, r in inside:  # later marks win
                    if t > c0:
                        break
                    if k == "reprise":
                        rid = who = r
                    elif n and c0 < t + timedelta(seconds=n):
                        who = r
                if out and out[-1][2] == who and out[-1][1] == c0:
                    out[-1] = (out[-1][0], c1, who)
                else:
                    out.append((c0, c1, who))
        return out


def check_limits(e: dict, bus: Bus, debut: datetime, fin: datetime) -> str | None:
    """Text of the failure of one `limites` entry, None when respected."""
    de, a = _window(e, debut)
    if "commandes_max" in e:  # no burst of commands (replayed ones after an outage)
        span = e.get("fenetre_s", 60)
        ts = sorted(
            c.ts for z, _, c in bus.commands if e.get("zone") in (None, z) and _in(c.ts, de, a)
        )
        worst, at = max(
            ((sum(1 for u in ts if 0 <= (u - t).total_seconds() < span), t) for t in ts),
            default=(0, None),
        )
        if worst > e["commandes_max"]:
            return f"{worst} commandes en {span:g} s > {e['commandes_max']} ({at:%d %H:%M})"
        return None
    zone, regle = e["zone"], e.get("regle")
    if "toujours" in e:
        return _always(e, bus, de or debut, a or fin)
    if "demarrages_h" in e:
        starts = [
            r[0] for r in bus.runs(zone, e["actionneur"], fin)
            if _in(r[0], de, a) and regle in (None, r[2])
        ]  # fmt: skip
        worst = max(
            (sum(1 for u in starts if 0 <= (u - t).total_seconds() < 3600) for t in starts),
            default=0,
        )
        if worst > e["demarrages_h"]:
            return f"{worst} démarrages en 1 h > {e['demarrages_h']}"
        return None
    first, second = e["jamais_ensemble"]
    for a0, a1, _ in bus.runs(zone, first, fin):
        for b0, b1, rid in bus.holders(zone, second, fin):  # who really holds it (L5-e)
            start, end = max(a0, b0), min(a1, b1)
            both = (end - start).total_seconds()
            # One control cycle of overlap: both orders leave in the same tick.
            if regle not in (None, rid) or both <= 10 or not _in(start, de, a):
                continue
            if e.get("sauf_hr") is not None:  # near saturation, both are wanted
                hr = [v for z, t, v in bus.humidity if z == zone and start <= t <= end]
                if sum(v < e["sauf_hr"] for v in hr) <= 1:
                    continue
            return f"{first} et {second} ensemble {both:.0f} s ({start:%d %H:%M})"
    return None


def _always(e: dict, bus: Bus, de: datetime, a: datetime) -> str | None:
    """The real state (`etat/`) of the actuator is `toujours` ({action, valeur}) from `de`
    to `a`: the last state before `de` and every change inside the window."""
    want = e["toujours"]
    states = [s for z, act, s in bus.states if (z, act) == (e["zone"], e["actionneur"])]
    before = [s for s in states if s.ts <= de]
    seen = [before[-1]] if before else []
    seen += [s for s in states if de < s.ts < a]
    if not seen:
        return f"aucun état de {e['actionneur']} avant {de:%d %H:%M}"
    for s in seen:
        ok = s.action == want.get("action", s.action)
        if want.get("valeur") is not None:
            ok = ok and s.valeur is not None and s.valeur >= want["valeur"]
        if not ok:
            got = s.action + (f" {s.valeur:g}" if s.valeur is not None else "")
            return f"{e['actionneur']} {got} à {max(s.ts, de):%d %H:%M:%S}"
    return None


def check_dli(e: dict, bus: Bus, controller, gh) -> str | None:
    """The DLI of the day kept by the controller against the one integrated from every
    `lux` reading of the bus, those it missed while stopped included (docs/18 C3)."""
    from zoneinfo import ZoneInfo

    from edge.controller.state import ZoneState

    zone = e["zone"]
    ref = ZoneState(zone)
    k, tz = gh.cfg.lumiere.lux_vers_ppfd, ZoneInfo(gh.cfg.fuseau)
    for z, r in bus.lux:
        if z == zone:
            ref.on_reading("lux", r, k, tz)
    if controller is None:
        return "pas de contrôleur à la fin du run"
    got = controller.state.zone(zone)
    if ref.dli < e.get("min", 0.0):
        return f"DLI des mesures {ref.dli:.2f} mol/m² < {e['min']} : rien à vérifier"
    if got.dli_day != ref.dli_day or abs(got.dli - ref.dli) > e.get("tolerance", 0.02) * ref.dli:
        return (f"DLI du contrôleur {got.dli:.2f} mol/m² ({got.dli_day}), des mesures "
                f"{ref.dli:.2f} ({ref.dli_day})")  # fmt: skip
    return None


def check_drainage(e: dict, sim, bus: Bus) -> str | None:
    pot = sim.models[e["zone"]].p.substrats.get(e["emplacement"]) if sim is not None else None
    if pot is None:
        return f"pas de substrat simulé en {e['emplacement']}"
    f = pot.fraction_drainee
    if pot.apport_l == 0 or not e.get("min", 0.0) <= f <= e.get("max", 1.0):
        return f"{100 * f:.0f} % drainés ({pot.drainage_l:.2f} L sur {pot.apport_l:.2f} L)"
    limit = e.get("eau_consommee_max")
    eau = pot.capacite - pot.teneur_10kpa
    used = max(((pot.capacite - pot.teneur(v)) / eau for v in bus.soil.get(e["emplacement"], [])),
               default=0.0)  # fmt: skip
    if limit is not None and used > limit:
        return f"{100 * used:.0f} % de l'eau disponible consommée"
    return None


def check_degraded(e: dict, logs: dict, debut: datetime, fin: datetime) -> str | None:
    """One `degrade` entry against the degraded log of the actuator nodes
    ({node: [(t, "entree: <cause>" | "sortie")]}): entered `entree_s` after `de`, stayed
    until `a`, left within `sortie_s` after it; `jamais`: never entered in [de, a)."""
    de, a = _window(e, debut)
    de, a = de or debut, a or fin
    log = logs.get(e["noeud"])
    if log is None:
        return f"nœud {e['noeud']} inconnu"
    entries = [(t, m) for t, m in log if m.startswith("entree") and de <= t < a]
    if e.get("jamais"):
        return f"mode dégradé à {entries[0][0]:%d %H:%M:%S}" if entries else None
    if not entries:
        return "pas de mode dégradé"
    t0, cause = entries[0]
    delay = (t0 - de).total_seconds()
    lo, hi = e.get("entree_s", [0, None])
    if delay < lo or (hi is not None and delay > hi):
        return f"entrée après {delay:.0f} s, voulu {lo}..{hi if hi is not None else ''} s"
    if e.get("cause") and str(e["cause"]).lower() not in cause.lower():
        return f"cause « {cause} », voulu « {e['cause']} »"
    exits = [t for t, m in log if m == "sortie" and t > t0]
    if exits and exits[0] < a:
        return f"sorti à {exits[0]:%d %H:%M:%S}, avant la fin de la panne"
    if e.get("sortie_s") is not None:
        if not exits:
            return "jamais sorti du mode dégradé"
        late = (exits[0] - a).total_seconds()
        if late > e["sortie_s"]:
            return f"sorti {late:.0f} s après la fin de la panne > {e['sortie_s']} s"
    return None


def check_config(e: dict, log: list, debut: datetime, fin: datetime) -> str | None:
    """One `config` entry against the versions the controller ticked with ([(t, version)]
    at each change): `version` from `de` + `delai_s` (default 0) until `a`."""
    de, a = _window(e, debut)
    start = (de or debut) + timedelta(seconds=e.get("delai_s", 0))
    a = a or fin
    before = [v for t, v in log if t <= start]
    if not before or before[-1] != e["version"]:
        got = before[-1] if before else None
        return f"version {got} à {start:%d %H:%M:%S}, voulu {e['version']}"
    other = [(t, v) for t, v in log if start < t < a and v != e["version"]]
    if other:
        return f"version {other[0][1]} à {other[0][0]:%d %H:%M:%S}, voulu {e['version']}"
    return None


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def _window(entry: dict, debut: datetime) -> tuple[datetime | None, datetime | None]:
    de = parse_time(entry["de"], debut) if entry.get("de") is not None else None
    a = parse_time(entry["a"], debut) if entry.get("a") is not None else None
    return de, a


def _in(ts: datetime, de, a) -> bool:
    return (de is None or ts >= de) and (a is None or ts < a)


def _actions(entry: dict) -> set[str] | None:
    a = entry.get("action")
    return None if a is None else set(a if isinstance(a, list) else [a])


def _held(bus: Bus, zone: str, actuator: str, cmd: Command, until: datetime) -> float:
    """Seconds the actuator keeps the state of `cmd` (next command or end of the run)."""
    later = [c.ts for z, a, c in bus.commands if (z, a) == (zone, actuator) and c.ts > cmd.ts]
    return ((min(later) if later else until) - cmd.ts).total_seconds()


def matches(entry: dict, bus: Bus, debut: datetime, fin: datetime) -> list[str]:
    """What matches an entry: decision ids, or alert texts for an alert-only entry."""
    de, a = _window(entry, debut)
    zone = entry.get("zone")
    alerte = entry.get("alerte")
    alerts = [
        al for z, al in bus.alerts
        if (zone is None or z == zone) and _in(al.ts, de, a)
        and (alerte is None or str(alerte).lower() in al.message.lower())
    ]  # fmt: skip
    if not {"regle", "statut", "preuve_vision", "actionneur", "config_version"} & entry.keys():
        return [al.message for al in alerts] if alerte is not None else []
    if alerte is not None and not alerts:
        return []
    out = []
    for d in bus.decisions:
        if entry.get("regle") and d.regle.id != entry["regle"]:
            continue
        if (zone and d.zone != zone) or not _in(d.ts, de, a):
            continue
        if entry.get("statut") and d.statut != entry["statut"]:
            continue
        if "preuve_vision" in entry and bool(d.preuves.vision) != bool(entry["preuve_vision"]):
            continue
        if "config_version" in entry and d.config_version != entry["config_version"]:
            continue
        if entry.get("actionneur"):
            actions = _actions(entry)
            cmds = [
                (z, act, c) for z, act, c in bus.commands_of(d.id)
                if act == entry["actionneur"] and (actions is None or c.action in actions)
            ]  # fmt: skip
            if not cmds:
                continue
            hold = entry.get("maintien_s")
            if hold and not any(_held(bus, z, act, c, fin) >= hold for z, act, c in cmds):
                continue
        out.append(d.id)
    return out


@dataclass
class Resultat:
    ecarts: list[str] = field(default_factory=list)  # failures
    connus: list[str] = field(default_factory=list)  # known gaps, still there
    resolus: list[str] = field(default_factory=list)  # known gaps that no longer show

    @property
    def ok(self) -> bool:
        return not self.ecarts


def check_entries(raw: dict, bus: Bus, debut: datetime, fin: datetime) -> Resultat:
    res = Resultat()

    def report(e: dict, failed: bool, msg: str) -> None:
        if e.get("connu"):
            if failed:
                res.connus.append(f"{msg} — connu : {e['connu']}")
            else:
                res.resolus.append(f"« {e.get('nom', e)} » ne se produit plus (retirer `connu`)")
        elif failed:
            res.ecarts.append(msg)

    for e in raw.get("attendus") or []:
        found = matches(e, bus, debut, fin)
        hi = e.get("max")
        lo = e.get("min", 1 if hi is None else min(1, hi))
        want = f"{lo}" + (f"..{hi}" if hi is not None else "+")
        failed = len(found) < lo or (hi is not None and len(found) > hi)
        report(e, failed, f"attendu « {e.get('nom', e)} » : {len(found)} trouvé(s), {want} "
                          f"voulu(s) {found[:3]}")  # fmt: skip
    for e in raw.get("interdits") or []:
        found = matches(e, bus, debut, fin)
        report(e, bool(found), f"interdit « {e.get('nom', e)} » : {len(found)} {found[:3]}")
    for e in raw.get("limites") or []:
        problem = check_limits(e, bus, debut, fin)
        report(e, problem is not None, f"limite « {e.get('nom', e)} » : {problem}")
    return res


def invariants(bus: Bus, gh, run: Run | None = None) -> list[str]:
    """The common criteria of docs/16 §3, on every message of the run."""
    errors = [f"message invalide : {e}" for e in bus.errors[:10]]
    published: dict[str, Decision] = {}
    order = {}
    for i, d in enumerate(bus.decisions):
        published.setdefault(d.id, d)
        order.setdefault(d.id, i)
        if d.config_version is None:
            errors.append(f"{d.id} : config_version absente")

    for zone, actuator, c in bus.commands:
        did, _ = parse_raison(c.raison)
        if did is None or did not in published:
            errors.append(f"commande {zone}/{actuator} {c.ts:%d %H:%M} sans décision ({c.raison})")
        elif published[did].ts > c.ts:
            errors.append(f"commande {zone}/{actuator} publiée avant sa décision {did}")
        cfg = gh.cfg.actuator(zone, actuator)
        if cfg is not None and cfg.type.is_pump and c.action != "off":
            if c.duree_s is None:
                errors.append(f"pompe {zone}/{actuator} {c.ts:%d %H:%M} sans duree_s")
            elif cfg.duree_max_s is not None and c.duree_s > cfg.duree_max_s:
                errors.append(f"pompe {zone}/{actuator} {c.duree_s:g} s > {cfg.duree_max_s:g} s")

    # A safety refusal is traced once while its cause lasts: never two `bloquee_securite`
    # of the same rule in a row without another outcome in between.
    last: dict[tuple[str, str], str] = {}
    for d in bus.decisions:
        key = (d.zone, d.regle.id)
        if d.statut == "bloquee_securite" and last.get(key) == "bloquee_securite":
            errors.append(f"refus répété {d.zone} {d.regle.id} {d.ts:%d %H:%M} ({d.id})")
        last[key] = d.statut

    by_act: dict[tuple[str, str], list[Command]] = {}
    for zone, actuator, c in bus.commands:
        by_act.setdefault((zone, actuator), []).append(c)
    for (zone, actuator), cmds in by_act.items():
        cfg = gh.cfg.actuator(zone, actuator)
        if cfg is None:
            continue
        for prev, cur in zip(cmds, cmds[1:], strict=False):
            gap = (cur.ts - prev.ts).total_seconds()
            if (prev.action != "off" and prev.duree_s is None and cur.action == "off"
                    and cur.source != "safety" and gap < cfg.marche_min_s - 1
                    and not _cold_stop(published.get(parse_raison(cur.raison)[0]))
                    and not _gives_way(bus, zone, published.get(parse_raison(cur.raison)[0]),
                                       cur.ts)):  # fmt: skip
                errors.append(f"{zone}/{actuator} arrêté après {gap:.0f} s < marche_min_s "
                              f"{cfg.marche_min_s:g} s ({cur.ts:%d %H:%M})")  # fmt: skip
        if cfg.type == Actuator.CHAUFFAGE:
            for c in cmds:
                if c.action != "off" and not (c.duree_s and c.duree_s <= cfg.marche_max_s):
                    errors.append(f"{zone}/{actuator} non borné ({c.ts:%d %H:%M})")
        if cfg.impulsion_s:
            pulses = [c for c in cmds if c.action != "off"]
            spacing = cfg.impulsion_s + cfg.melange_s
            for prev, cur in zip(pulses, pulses[1:], strict=False):
                if (cur.ts - prev.ts).total_seconds() < spacing - 1:
                    errors.append(f"{zone}/{actuator} : impulsions à moins de {spacing:g} s "
                                  f"({cur.ts:%d %H:%M})")  # fmt: skip

    if run is not None and run.consommation is not None:
        for day, totals in run.consommation.items():
            if not totals.get("kwh"):
                errors.append(f"consommation du {day} non calculée")
    return errors


def _cold_stop(d: Decision | None) -> bool:
    """A ventilation stopped early because the zone got cold: humidity (docs/18 C5), or T°
    (docs/18 S4, told by the threshold of its evidence)."""
    if d is None:
        return False
    froid = [c for c in d.preuves.capteurs if c.topic.endswith("/temperature")]
    return (d.regle.id == "climat.humidite.ventilation" and bool(froid)) or (
        d.regle.id == "climat.temperature.ventilation" and any(c.seuil is not None for c in froid)
    )


def _gives_way(bus: Bus, zone: str, d: Decision | None, ts: datetime) -> bool:
    """A humidity ventilation stopped early because the heating runs (`etat/` on when it
    stops): its `marche_min_s` gives way to the heating, never both on (rules.py, the
    contract `jamais_ensemble` of the scenario journee; docs/24 P5)."""
    if d is None or d.regle.id != "climat.humidite.ventilation":
        return False
    before = [s for z, a, s in bus.states if (z, a) == (zone, "chauffage") and s.ts <= ts]
    return bool(before) and before[-1].action != "off"


def verifier(run: Run, attendus: Path | dict | None = None, gh=None) -> Resultat:
    """The run against its expected outcome and the invariants (`ok`: no failure)."""
    from edge.controller.config import load_greenhouse

    gh = gh or load_greenhouse()
    if attendus is None:
        attendus = run.scenario.attendus_path
    raw = load(attendus) if isinstance(attendus, Path) else (attendus or {})
    bus = Bus.of(run.log)
    fin = run.sim.t if run.sim is not None else run.scenario.fin
    res = check_entries(raw, bus, run.scenario.debut, fin)
    for e in raw.get("dli") or []:
        controller = run.sim.controller if run.sim is not None else None
        problem = check_dli(e, bus, controller, gh)
        if problem is not None:
            res.ecarts.append(f"dli « {e.get('nom', e)} » : {problem}")
    sim = run.sim
    logs = {n.id: n.degraded_log for n in sim._actuator_nodes()} if sim is not None else {}
    for e in raw.get("degrade") or []:
        problem = check_degraded(e, logs, run.scenario.debut, fin)
        if problem is not None:
            res.ecarts.append(f"degrade « {e.get('nom', e)} » : {problem}")
    for e in raw.get("drainage") or []:
        problem = check_drainage(e, sim, bus)
        if problem is not None:
            res.ecarts.append(f"drainage « {e.get('nom', e)} » : {problem}")
    for e in raw.get("config") or []:
        problem = check_config(e, sim.config_log if sim is not None else [], run.scenario.debut,
                               fin)  # fmt: skip
        if problem is not None:
            res.ecarts.append(f"config « {e.get('nom', e)} » : {problem}")
    res.ecarts[:0] = invariants(bus, gh, run)
    return res


def rapport(run: Run, res: Resultat) -> str:
    """Human summary of a run: counts, decisions by rule, consumption, errors."""
    bus = Bus.of(run.log)
    rules: dict[str, int] = {}
    for d in bus.decisions:
        rules[f"{d.regle.id} ({d.statut})"] = rules.get(f"{d.regle.id} ({d.statut})", 0) + 1
    lines = [
        f"scénario {run.scenario.nom} : {run.scenario.debut:%Y-%m-%d %H:%M} + "
        f"{run.scenario.duree_h:g} h, seed {run.scenario.seed}",
        f"{len(run.log)} messages, {len(bus.decisions)} décisions, {len(bus.commands)} "
        f"commandes, {len(bus.alerts)} alertes",
        "décisions par règle :",
        *(f"  {n:4d}  {k}" for k, n in sorted(rules.items())),
    ]
    for day, t in (run.consommation or {}).items():
        dli = ", ".join(f"{z} {v:.1f}" for z, v in (t.get("dli") or {}).items())
        lines.append(f"consommation {day} : {t['kwh']:.3f} kWh, {t['litres']:.1f} L, "
                     f"{t.get('cout') or 0:.2f} €, DLI (mol/m²) {dli or '—'}")  # fmt: skip
    for model in run.sim.models.values() if run.sim is not None else ():
        for e, pot in model.p.substrats.items():
            lines.append(
                f"substrat {e} : {pot.apport_l:.2f} L apportés, {pot.et_l:.2f} L consommés, "
                f"{pot.drainage_l:.2f} L drainés ({100 * pot.fraction_drainee:.0f} %)"
            )
    lines.append("vérification : OK" if res.ok else f"vérification : {len(res.ecarts)} écart(s)")
    lines += [f"  ✖ {e}" for e in res.ecarts]
    lines += [f"  ⚠ {e}" for e in res.connus]
    lines += [f"  ✔ {e}" for e in res.resolus]
    return "\n".join(lines)
