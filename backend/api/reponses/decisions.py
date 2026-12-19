"""Decisions and actions (`decisions.py`, `actions.py`, `backend/traceability.py`). The
evidence and the orders are those of the MQTT contract (`common/mqtt/schemas.py`)."""

from typing import Any, Literal

from common.mqtt.schemas import Ordre, Preuves, RegleRef

from . import Horodatage, Nombre, Sortie


class DecisionResume(Sortie):
    id: str
    ts: Horodatage
    zone: str
    emplacements: list[str]
    niveau: str  # 0-3, agent, manuel
    origine: str
    regle: RegleRef
    type: str
    statut: str
    explication: str
    actions: list[str]
    expire: Horodatage | None


class ActionDetail(Sortie):
    id: str
    cible: str
    label: str
    resultat: str
    commande: dict[str, Any] | None
    ts_debut: Horodatage
    ts_fin: Horodatage | None


class CommandeDecision(Sortie):
    ts: Horodatage
    actionneur: str
    action: str
    valeur: Nombre | None
    duree_s: Nombre | None
    source: str
    raison: str | None


class DecisionFiche(DecisionResume):
    config_version: int | None
    preuves: Preuves
    ordres: list[Ordre]
    actions_detail: list[ActionDetail]
    commandes: list[CommandeDecision]


class NoeudArbre(Sortie):
    """A node of the action tree (docs/10 §6). Its keys depend on its `type`: serre (debut,
    fin), zone and groupe (label), decision (ts, niveau, statut, regle, resume), routine
    (regle, cycles, actions, confirmees, echecs, duree_on_s, derniere, decisions), action
    (cible, label, resultat, ts_debut, ts_fin)."""

    id: str
    type: Literal["serre", "zone", "groupe", "decision", "routine", "action"]
    label: str = None
    children: list["NoeudArbre"] = None
    debut: Horodatage = None
    fin: Horodatage = None
    ts: Horodatage = None
    niveau: str = None
    statut: str = None
    regle: str = None
    resume: str = None
    cible: str = None
    resultat: str = None
    ts_debut: Horodatage = None
    ts_fin: Horodatage | None = None
    cycles: int = None
    actions: int = None
    confirmees: int = None
    echecs: int = None
    duree_on_s: Nombre = None
    derniere: Horodatage = None
    decisions: list[str] = None
