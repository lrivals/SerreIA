"""`/api/humectation` (docs/22 L6)."""

from typing import Literal

from . import Horodatage, Nombre, Sortie


class Humectation(Sortie):
    id: int
    zone: str
    etat: Literal["mouillee", "seche"]
    ts: Horodatage
    notes: str | None
    saisie: Horodatage
    source: Literal["utilisateur", "agent"]
    conversation_id: str | None


class SeuilErreur(Sortie):
    seuil: int
    erreur_moyenne_h: Nombre
    erreur_mediane_h: Nombre


class EpisodeHumide(Sortie):
    debut: Horodatage
    fin: Horodatage
    heures: Nombre


class Calibration(Sortie):
    """`recommande`: None under `episodes_min` usable spells."""

    zone: str
    actuel: Nombre
    episodes: int
    episodes_utilisables: int
    episodes_min: int
    seuils: list[SeuilErreur]
    recommande: int | None
    erreur_mediane_h: Nombre | None
    fiable: bool
    liste: list[EpisodeHumide]
