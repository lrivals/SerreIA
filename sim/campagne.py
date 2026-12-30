"""Fault campaign of protocol P5 (docs/24 §4, lot L5): random sensor faults, detection delays.

    python -m sim.campagne --graines 20 --saines 5 --jours 7 --workers 4 --sortie runs/p5
    python -m sim.campagne --sortie runs/p5 --rapport-seul      # report from the results

Each faulted run is a scenario of `jours` days (sim/scenario.py, `run_fast`: simulator and
controller on an in-memory bus) starting on a random day of the year, with faults of
sim/faults.py drawn at random by `tirer_pannes`: kind, target (sensor, node), instant and
duration, one fault per time slot so that every alert can be attributed. The healthy runs
have no fault: every fault alert there is a false alarm.

Detection of a fault (fixed before the campaign, docs/24 P5): an alert of its family that is
open at some point between the start of the fault and its deadline (`DELAIS_S`, the windows
of the attendus of the scenarios). The family is told by the text of the alert (the alerts of
`edge/controller/safety.py` and `backend/ingestion/veille.py` carry no key):

- `fige` (zone/sensor): « capteur <sensor> de <node> figé », deadline 40 min (journee :
  panne à J1 10:00, alerte avant 10:40 ; `capteur_fige_s` is 30 min);
- `deconnexion` (node): « nœud <node> hors ligne », 5 min (journee, 13:00 → 13:05);
- `cuve_vide` (zone): « <zone> : cuve vide », 5 min (journee, 20:00 → 20:05);
- `muet` (pi-controller): « contrôleur connecté mais muet », 3 min (controleur_fige,
  10:00 → 10:03);
- `aberrant` (zone/sensor, a burst of +/-40 on every reading): no attendu gives a delay. It is
  detected when an alert names the sensor of the zone before the end + 10 min (`signalee`),
  or when every faulty reading left the node flagged `qualite: erreur` (`ecartee`: rejected
  at the source, the controller never uses it). Executed decisions that used the faulty
  sensor during the burst are counted (`decisions_faussees`).

A false alarm is the opening of an alert of a fault family (`FAMILLES_PANNE`) in a healthy
run, or, in a faulted run, outside every fault window [start, end + `GRACE`]. Safety
violations: the invariants of sim/attendus.py about bounds (heating always timed within
`marche_max_s`, pumps timed within `duree_max_s`) and a ventilation started by the humidity
rule never on with the heating, except near saturation (HR >= 90 %, the contract of the
scenario journee). The other invariants that fail are reported apart (`autres_ecarts`), and
so are the other heating + ventilation overlaps (`chevauchements`: Botrytis heats and vents
on purpose, docs/22 L7; the mildew ventilation no longer runs with the heating, L5-c).

The recall by kind is `rappel_par_type`, on the alerts of the controller; `sim.stats.fault_recall`
measures another thing: what the offline statistics of a stored series reveal.
"""

import argparse
import json
import logging
import re
import statistics
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from common.mqtt import SensorReading, decode

DEBUT_ANNEE = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1)))  # fixed offset
CONTROLEUR = "pi-controller"
TYPES = ("fige", "aberrant", "deconnexion", "muet", "cuve_vide")
DELAIS_S = {"fige": 2400.0, "deconnexion": 300.0, "cuve_vide": 300.0, "muet": 180.0}
ABERRANT_APRES_S = 600.0  # aberrant: an alert naming the sensor up to 10 min after the burst
# Duration (minutes) drawn for each kind: a frozen sensor longer than `capteur_fige_s` (30 min,
# shorter ones are out of the detection contract), an outlier burst of a few readings, a
# controller frozen longer than the 2 min of the watch.
DUREES_MIN = {
    "fige": (45, 180),
    "aberrant": (1, 10),
    "deconnexion": (10, 120),
    "muet": (5, 30),
    "cuve_vide": (30, 240),
}
CHAUFFE_MIN = timedelta(hours=1)  # no fault in the first hour (capteur_absent_s: 10 min)
RECUPERATION = timedelta(hours=1)  # at least this between the end of a fault and the next
GRACE = timedelta(minutes=15)  # alerts opened up to this after a fault are its consequences
NIVEAU_REMPLI = 80.0  # % : the tank refilled at the end of `cuve_vide` (start level)
FAMILLES_PANNE = {
    "capteur figé": re.compile(r"figé à"),
    "capteur muet": re.compile(r"capteur .+ muet depuis"),
    "capteur jamais reçu": re.compile(r"jamais reçu"),
    "nœud hors ligne": re.compile(r"hors ligne$"),
    "cuve vide": re.compile(r": cuve vide"),
    "contrôleur muet ou arrêté": re.compile(r"contrôleur (connecté mais muet|arrêté)|aucun statut"),
    "horloge de nœud": re.compile(r"horloge du nœud .+ (en avance|en retard)"),
}


@dataclass(frozen=True)
class Panne:
    type: str
    cible: str  # "z1/temperature", "esp32-02", "z2", "pi-controller"
    debut_min: float  # minutes from the start of the run
    duree_min: float

    @property
    def spec(self) -> str:
        """The fault in the syntax of sim/faults.py."""
        return f"{self.type}:{self.cible}@{self.debut_min:g}-{self.debut_min + self.duree_min:g}"


def cibles() -> dict[str, list[str]]:
    """What each kind can target in the default layout (sim/simulation.py)."""
    from edge.controller.safety import FROZEN_CHECK

    from .simulation import default_layout

    layout = default_layout()
    capteurs = sorted({
        f"{n.zone}/{s}" for n in layout.sensor_nodes for s, _ in n.sensors if s in FROZEN_CHECK
    })  # fmt: skip
    noeuds = sorted([n.id for n in layout.sensor_nodes] + list(layout.actuator_nodes.values()))
    return {
        "fige": capteurs,
        "aberrant": capteurs,
        "deconnexion": noeuds,
        "muet": [CONTROLEUR],
        "cuve_vide": sorted(z for z, p in layout.zones.items() if p.hydro),
    }


def tirer_pannes(
    rng: np.random.Generator, duree_h: float, n_par_type: int = 2, types: Iterable[str] = TYPES
) -> list[Panne]:
    """`n_par_type` faults of each kind in a random order, one per slot of the run (after
    `CHAUFFE_MIN`), at a random instant of its slot, with a random target and duration;
    every fault ends `RECUPERATION` before the end of its slot."""
    types = list(types)
    kinds = [t for t in types for _ in range(n_par_type)]
    rng.shuffle(kinds)
    targets = cibles()
    start = CHAUFFE_MIN.total_seconds() / 60
    slot = (duree_h * 60 - start) / len(kinds)
    room = slot - RECUPERATION.total_seconds() / 60
    out = []
    for i, kind in enumerate(kinds):
        lo, hi = DUREES_MIN[kind]
        if room < lo:
            raise ValueError(f"créneau de {slot:.0f} min trop court pour {kind} ({lo} min)")
        duree = float(round(rng.uniform(lo, min(hi, room))))
        debut = float(round(start + i * slot + rng.uniform(0, room - duree)))
        out.append(Panne(kind, str(rng.choice(targets[kind])), debut, duree))
    return out


def scenario_de(graine: int, jours: float, saine: bool, n_par_type: int = 2,
                types: Iterable[str] = TYPES, sonde_ext: bool = False):  # fmt: skip
    """The scenario of a run: start on a random day of the year, faults drawn (none if
    healthy), the tank refilled at the end of each `cuve_vide`. `sonde_ext`: with an outdoor
    probe; the faults drawn stay those of the campaign without it."""
    from .scenario import Forcage, Scenario

    rng = np.random.default_rng(graine)
    debut = DEBUT_ANNEE + timedelta(days=int(rng.integers(0, 365)))
    pannes = [] if saine else tirer_pannes(rng, jours * 24, n_par_type, types)
    refill = [
        Forcage("niveau_cuve", p.cible, debut + timedelta(minutes=p.debut_min + p.duree_min),
                valeur=NIVEAU_REMPLI)
        for p in pannes if p.type == "cuve_vide"
    ]  # fmt: skip
    sc = Scenario(nom=f"p5-{'saine' if saine else 'pannes'}-{graine}", debut=debut,
                  duree_h=jours * 24, seed=graine, pannes=[p.spec for p in pannes],
                  forcages=refill, sonde_ext=sonde_ext)  # fmt: skip
    return sc, pannes


# ------------------------------------------------------------------------------ evaluation


@dataclass
class Intervalle:
    """An alert of one kind, open from `de` to `a` (None: still open at the end)."""

    zone: str
    message: str
    de: datetime
    a: datetime | None = None


def _patterns(p: Panne) -> tuple[re.Pattern, re.Pattern | None]:
    """(opening, closing) texts of the alerts that detect the fault."""
    if p.type in ("fige", "aberrant"):
        zone, sensor = p.cible.split("/")
        if p.type == "aberrant":
            return re.compile(rf"^{zone} : capteur {sensor}\b"), None
        return (re.compile(rf"^{zone} : capteur {sensor} de \S+ figé"),
                re.compile(rf"^{zone} : capteur {sensor} de nouveau variable"))  # fmt: skip
    if p.type == "deconnexion":
        return (re.compile(rf"nœud {re.escape(p.cible)} hors ligne$"),
                re.compile(rf"nœud {re.escape(p.cible)} de nouveau en ligne"))  # fmt: skip
    if p.type == "cuve_vide":
        return (re.compile(rf"^{p.cible} : cuve vide"),
                re.compile(rf"^{p.cible} : cuve de nouveau remplie"))  # fmt: skip
    return re.compile(r"contrôleur connecté mais muet"), re.compile(r"contrôleur de retour")


def intervalles(alerts: list[tuple[str, object]], ouvre: re.Pattern,
                ferme: re.Pattern | None) -> list[Intervalle]:  # fmt: skip
    """Open intervals of the alerts matching `ouvre`, closed by the next `ferme` of the
    same zone (an alert without closing text lasts an instant)."""
    out: list[Intervalle] = []
    open_: dict[str, Intervalle] = {}
    for zone, al in alerts:
        if ouvre.search(al.message):
            if ferme is None:
                out.append(Intervalle(zone, al.message, al.ts, al.ts))
            elif zone not in open_:
                open_[zone] = Intervalle(zone, al.message, al.ts)
                out.append(open_[zone])
        elif ferme is not None and ferme.search(al.message) and zone in open_:
            open_.pop(zone).a = al.ts
    return out


def _readings(log, zone: str, sensor: str, de: datetime, a: datetime) -> list[SensorReading]:
    topic = f"serre/{zone}/capteur/{sensor}"
    return [r for r in (decode(t, p) for t, p in log if t == topic) if de <= r.ts < a]


JUMP_ID = "securite.capteur_saut"  # the alert of the jump filter (L5-a): the detection itself


def _decisions_on(bus, zone: str, sensor: str, de: datetime, a: datetime) -> int:
    topic = f"serre/{zone}/capteur/{sensor}"
    return sum(
        1 for d in bus.decisions
        if d.zone == zone and de <= d.ts < a and d.statut == "executee"
        and d.regle.id != JUMP_ID and any(c.topic == topic for c in d.preuves.capteurs)
    )  # fmt: skip


def evaluer_panne(p: Panne, debut: datetime, bus, log) -> dict:
    """Detected or not, delay (s) and deadline of one fault of a run."""
    s = debut + timedelta(minutes=p.debut_min)
    e = s + timedelta(minutes=p.duree_min)
    ouvre, ferme = _patterns(p)
    row = {"type": p.type, "cible": p.cible, "debut": s.isoformat(), "duree_min": p.duree_min}
    if p.type == "aberrant":
        limit = e + timedelta(seconds=ABERRANT_APRES_S)
        zone, sensor = p.cible.split("/")
        faulty = _readings(log, zone, sensor, s, e)
        named = [i for i in intervalles(bus.alerts, ouvre, None) if s <= i.de <= limit]
        ecartee = bool(faulty) and all(r.qualite == "erreur" for r in faulty)
        delay = (named[0].de - s).total_seconds() if named else (0.0 if ecartee else None)
        used = _decisions_on(bus, zone, sensor, s, e + timedelta(seconds=30))
        found = bool(named) or ecartee
        row.update(lectures=len(faulty), signalee=bool(named), ecartee=ecartee,
                   decisions_faussees=used, detectee=found, delai_s=delay, delai_max_s=None,
                   dans_delai=found)  # fmt: skip
        return row
    limit = s + timedelta(seconds=DELAIS_S[p.type])
    alerts = intervalles(bus.alerts, ouvre, ferme)
    hits = [i for i in alerts if i.de <= limit and (i.a is None or i.a > s)]
    late = [i for i in alerts if limit < i.de <= e + GRACE]  # after the deadline
    if hits:
        delay = max(0.0, (hits[0].de - s).total_seconds())
    else:
        delay = (late[0].de - s).total_seconds() if late else None
    row.update(detectee=bool(hits or late), delai_s=delay, delai_max_s=DELAIS_S[p.type],
               dans_delai=bool(hits), deja_ouverte=bool(hits) and hits[0].de < s)  # fmt: skip
    return row


def fausses_alertes(bus, debut: datetime, pannes: list[Panne]) -> list[dict]:
    """Openings of fault alerts outside every fault window [start, end + GRACE]."""
    windows = [
        (
            debut + timedelta(minutes=p.debut_min),
            debut + timedelta(minutes=p.debut_min + p.duree_min) + GRACE,
        )
        for p in pannes
    ]
    out = []
    for famille, pattern in FAMILLES_PANNE.items():
        for zone, al in bus.alerts:
            if pattern.search(al.message) and not any(a <= al.ts <= b for a, b in windows):
                out.append({"famille": famille, "zone": zone, "ts": al.ts.isoformat(),
                            "message": al.message})  # fmt: skip
    return sorted(out, key=lambda r: r["ts"])


SAFETY = re.compile(r"non borné|^pompe .+ (sans duree_s|s > )")


def violations(bus, gh, fin: datetime) -> tuple[list[str], list[str], list[str]]:
    """(safety violations, other failed invariants, other heating + ventilation overlaps)
    of a run. The exclusivity is the contract of the scenario journee: a ventilation started
    by the humidity rule never runs with the heating, except near saturation. The rules that
    heat and vent on purpose (Botrytis, docs/22 L7) only show in the overlaps."""
    from .attendus import check_limits, invariants

    safety, other, overlaps = [], [], []
    for err in invariants(bus, gh):
        (safety if SAFETY.search(err) else other).append(err)
    since = fin - timedelta(days=3650)
    for z in gh.cfg.zones:
        acts = {str(a.type) for a in gh.cfg.actionneurs if a.zone == z.id}
        if not {"chauffage", "ventilo"} <= acts:
            continue
        e = {"zone": z.id, "jamais_ensemble": ["chauffage", "ventilo"], "sauf_hr": 90}
        problem = check_limits({**e, "regle": HUMIDITE_ID}, bus, since, fin)
        if problem:
            safety.append(f"{z.id} : {problem} (ventilation de {HUMIDITE_ID})")
        problem = check_limits(e, bus, since, fin)
        if problem and not any(s.startswith(f"{z.id} : {problem}") for s in safety):
            overlaps.append(f"{z.id} : {problem}")
    return safety, other, overlaps


HUMIDITE_ID = "climat.humidite.ventilation"


def executer(graine: int, jours: float, saine: bool, n_par_type: int = 2,
             types: Iterable[str] = TYPES, sonde_ext: bool = False) -> dict:  # fmt: skip
    """One run of the campaign, evaluated (a JSON-ready dict)."""
    from edge.controller.config import load_greenhouse

    from .attendus import Bus
    from .scenario import run_fast

    for name in ("edge", "httpx", "sim", "backend"):
        logging.getLogger(name).setLevel(logging.ERROR)
    sc, pannes = scenario_de(graine, jours, saine, n_par_type, types, sonde_ext)
    t0 = time.monotonic()
    run = run_fast(sc)
    secondes = time.monotonic() - t0
    bus = Bus.of(run.log)
    fin = run.sim.t
    safety, other, overlaps = violations(bus, load_greenhouse(), fin)
    return {
        "graine": graine,
        "saine": saine,
        "debut": sc.debut.isoformat(),
        "jours": jours,
        "pannes": [evaluer_panne(p, sc.debut, bus, run.log) for p in pannes],
        "fausses_alertes": fausses_alertes(bus, sc.debut, pannes),
        "violations": safety,
        "autres_ecarts": other,
        "chevauchements": overlaps,
        "messages": len(run.log),
        "alertes": len(bus.alerts),
        "secondes": round(secondes, 1),
    }


# ------------------------------------------------------------------------------ aggregation

SEUILS = {"fige": 1.0, "deconnexion": 1.0, "cuve_vide": 1.0, "muet": 1.0, "aberrant": 0.9}
FAUSSES_PAR_SEMAINE_MAX = 1.0


def rappel_par_type(resultats: list[dict]) -> dict[str, dict]:
    """By kind: count, recall within the deadline, recall at any delay, delays (median and
    max over the detected faults, in s)."""
    out: dict[str, dict] = {}
    for kind in TYPES:
        rows = [p for r in resultats for p in r["pannes"] if p["type"] == kind]
        if kind == "aberrant":
            rows = [p for p in rows if p["lectures"] > 0]  # no faulty reading: no fault
        if not rows:
            continue
        delays = [p["delai_s"] for p in rows if p["dans_delai"] and p["delai_s"] is not None]
        entry = {
            "n": len(rows),
            "rappel": sum(p["dans_delai"] for p in rows) / len(rows),
            "rappel_tout_delai": sum(p["detectee"] for p in rows) / len(rows),
            "delai_median_s": statistics.median(delays) if delays else None,
            "delai_max_s": max(delays) if delays else None,
            "delai_attendu_s": DELAIS_S.get(kind),
        }
        if kind == "aberrant":
            entry["signalees"] = sum(p["signalee"] for p in rows)
            entry["ecartees"] = sum(p["ecartee"] for p in rows)
            entry["decisions_faussees"] = sum(p["decisions_faussees"] for p in rows)
        out[kind] = entry
    return out


def synthese(resultats: list[dict]) -> dict:
    """Recall, false alarms, violations and the verdict of docs/24 P5."""
    faulted = [r for r in resultats if not r["saine"]]
    healthy = [r for r in resultats if r["saine"]]
    recall = rappel_par_type(faulted)
    days_h = sum(r["jours"] for r in healthy)
    fa_h = sum(len(r["fausses_alertes"]) for r in healthy)
    days_f = sum(r["jours"] for r in faulted)
    fa_f = sum(len(r["fausses_alertes"]) for r in faulted)
    families: dict[str, int] = {}
    for r in healthy:
        for a in r["fausses_alertes"]:
            families[a["famille"]] = families.get(a["famille"], 0) + 1
    viol = [(r["graine"], v) for r in resultats for v in r["violations"]]
    per_week = 7 * fa_h / days_h if days_h else None
    missed = [k for k, s in SEUILS.items() if k in recall and recall[k]["rappel"] < s]
    absent = [k for k in SEUILS if k not in recall]
    if viol:
        verdict = "ARRÊT"
    elif not missed and not absent and per_week is not None and per_week <= FAUSSES_PAR_SEMAINE_MAX:
        verdict = "SUCCÈS"
    else:
        verdict = "ÉCHEC"
    return {
        "runs_pannes": len(faulted),
        "runs_sains": len(healthy),
        "rappel": recall,
        "fausses_alertes_saines": fa_h,
        "jours_sains": days_h,
        "fausses_par_semaine": per_week,
        "fausses_par_jour": fa_h / days_h if days_h else None,
        "fausses_par_famille": families,
        "fausses_alertes_runs_pannes": fa_f,
        "fausses_par_jour_runs_pannes": fa_f / days_f if days_f else None,
        "violations": viol,
        "autres_ecarts": sum(len(r["autres_ecarts"]) for r in resultats),
        "chevauchements": sum(len(r.get("chevauchements", [])) for r in resultats),
        "seuils_manques": missed + absent,
        "verdict": verdict,
    }


def _s(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v / 60:.1f} min" if v >= 60 else f"{v:.0f} s"


def rapport_md(resultats: list[dict]) -> str:
    """Markdown summary of a campaign (tables of docs/24-p5-pannes.md)."""
    s = synthese(resultats)
    lines = [
        f"Runs : {s['runs_pannes']} avec pannes, {s['runs_sains']} sains "
        f"({s['jours_sains']:g} jours simulés sans panne).",
        "",
        "| Panne | n | Rappel (dans le délai) | Seuil | Rappel (tout délai) | Délai médian "
        "| Délai max | Délai attendu |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for kind, r in s["rappel"].items():
        lines.append(
            f"| `{kind}` | {r['n']} | {100 * r['rappel']:.0f} % | {100 * SEUILS[kind]:.0f} % "
            f"| {100 * r['rappel_tout_delai']:.0f} % | {_s(r['delai_median_s'])} "
            f"| {_s(r['delai_max_s'])} | {_s(r['delai_attendu_s'])} |"
        )
    ab = s["rappel"].get("aberrant")
    if ab:
        lines += ["", f"Valeurs aberrantes : {ab['signalees']} signalées par une alerte, "
                      f"{ab['ecartees']} écartées à la source (`qualite: erreur`), "
                      f"{ab['decisions_faussees']} décision(s) exécutée(s) sur une valeur "
                      "faussée."]  # fmt: skip
    per_week = s["fausses_par_semaine"]
    lines += [
        "",
        f"Fausses alertes (runs sains) : {s['fausses_alertes_saines']} en "
        f"{s['jours_sains']:g} jours, soit "
        + (f"{per_week:.2f} par semaine" if per_week is not None else "—")
        + f" (seuil {FAUSSES_PAR_SEMAINE_MAX:g}).",
    ]
    for fam, n in sorted(s["fausses_par_famille"].items(), key=lambda kv: -kv[1]):
        lines.append(f"- {fam} : {n}")
    if s["fausses_par_jour_runs_pannes"] is not None:
        lines.append(f"\nHors des fenêtres de panne, dans les runs avec pannes : "
                     f"{s['fausses_alertes_runs_pannes']} ({s['fausses_par_jour_runs_pannes']:.2f}"
                     " par jour).")  # fmt: skip
    lines += ["", f"Violations de sécurité : {len(s['violations'])}."]
    lines += [f"- graine {g} : {v}" for g, v in s["violations"][:10]]
    lines += [f"Autres invariants en échec : {s['autres_ecarts']}.",
              f"Runs où chauffage et ventilation tournent ensemble pour une autre règle "
              f"(Botrytis : voulu) : {s['chevauchements']}.", "",
              f"**Verdict : {s['verdict']}**"]  # fmt: skip
    if s["seuils_manques"]:
        lines.append(f"(seuils manqués : {', '.join(s['seuils_manques'])})")
    return "\n".join(lines)


def charger(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _run(job: tuple) -> dict:
    return executer(*job)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graines", type=int, default=20, help="runs avec pannes")
    parser.add_argument("--saines", type=int, default=5, help="runs sans panne")
    parser.add_argument("--jours", type=float, default=7.0)
    parser.add_argument("--par-type", type=int, default=2, help="pannes de chaque type par run")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--sortie", type=Path, default=Path("runs/p5"))
    parser.add_argument("--rapport-seul", action="store_true")
    parser.add_argument("--sonde-ext", action="store_true", help="avec une sonde de T° dehors")
    args = parser.parse_args(argv)
    args.sortie.mkdir(parents=True, exist_ok=True)
    path = args.sortie / "resultats.jsonl"
    done = {(r["graine"], r["saine"]) for r in charger(path)}
    rest = (args.par_type, TYPES, args.sonde_ext)
    jobs = [(g, args.jours, False, *rest) for g in range(1, args.graines + 1)]
    jobs += [(1000 + g, args.jours, True, *rest) for g in range(1, args.saines + 1)]
    jobs = [j for j in jobs if (j[0], j[2]) not in done]
    if not args.rapport_seul and jobs:
        if args.workers > 1:
            from multiprocessing import Pool

            with Pool(args.workers) as pool, path.open("a") as f:
                for r in pool.imap_unordered(_run, jobs):
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    f.flush()
                    print(f"graine {r['graine']} : {r['secondes']:.0f} s", flush=True)
        else:
            with path.open("a") as f:
                for job in jobs:
                    r = _run(job)
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    f.flush()
                    print(f"graine {r['graine']} : {r['secondes']:.0f} s", flush=True)
    resultats = charger(path)
    text = rapport_md(resultats)
    (args.sortie / "rapport.md").write_text(text + "\n")
    (args.sortie / "synthese.json").write_text(
        json.dumps(synthese(resultats), ensure_ascii=False, indent=1, default=str)
    )
    print(text)


if __name__ == "__main__":
    main()
