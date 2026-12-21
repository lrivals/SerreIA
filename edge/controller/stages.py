"""Trace of the automatic growth stages (docs/22 L1, docs/10).

A plant with `stade: auto` changes stage with its age: the setpoints of its zone change at
midnight without any new `config_version`. The rule `recette.stade` leaves a decision (what
changed and why) and an info alert, so that the journal explains the new setpoints. A
manual stage changes with a published configuration, already traced by its version.
"""

from common.mqtt import Preuves

from .config import STADE_AUTO, Greenhouse
from .decisions import AlertSpec, Proposal, fmt, rule

RULE_ID = "recette.stade"
# Setpoints told in the explanation: (attribute, name, unit).
TOLD = (
    ("ec", "EC", "mS/cm"),
    ("dli_cible", "DLI cible", "mol/m²"),
    ("dli_max", "DLI max", "mol/m²"),
    ("photoperiode_h", "photopériode", "h"),
    ("humidite", "HR", "%"),
)


def auto_stages(gh: Greenhouse) -> dict[str, str]:
    """Current stage of the plants whose stage is automatic."""
    return {p.id: gh.stades[p.id] for z in gh.cfg.zones for p in z.plants if p.stade == STADE_AUTO}


def _text(v) -> str:
    if v is None:
        return "aucun"
    if isinstance(v, tuple):
        return "–".join(f"{x:g}".replace(".", ",") for x in v)
    return f"{v:g}".replace(".", ",")


def changes(gh: Greenhouse, before: dict[str, str]) -> list[Proposal]:
    """One proposal per plant whose automatic stage is not the one of `before`; a plant
    absent from `before` (new, or stage just made automatic) only starts to be followed."""
    out = []
    for z in gh.cfg.zones:
        for e in z.emplacements:
            p = e.plante
            if p is None or p.stade != STADE_AUTO:
                continue
            old, new = before.get(p.id), gh.stades[p.id]
            if old is None or old == new:
                continue
            recipe = gh.recipes[p.recette]
            a, b = recipe.stades.get(old), recipe.stades[new]
            diffs = [
                f"{name} {_text(getattr(a, k))} → {_text(getattr(b, k))} {unit}"
                for k, name, unit in TOLD
                if a is not None and getattr(a, k) != getattr(b, k)
            ]
            age = (gh.today - p.date_semis).days
            msg = f"{p.id} ({e.id}) : {fmt(age, 0)} jours depuis le semis, stade {old} → {new}"
            msg += f" ({p.recette} : {' ; '.join(diffs)})" if diffs else f" ({p.recette})"
            sp = gh.setpoints.get(z.id)
            out.append(
                Proposal(
                    zone=z.id,
                    regle=rule(RULE_ID),
                    niveau=1,
                    type="routine",
                    explication=msg,
                    emplacements=[e.id],
                    alerte=AlertSpec("info", f"{z.id} : {msg}", f"{z.id}/{RULE_ID}/{p.id}/{new}"),
                    preuves=Preuves(consignes=sp.as_evidence() if sp else {}),
                )
            )
    return out
