"""Greenhouse structure (`serres.py`, `plantes.py`): serres, tanks, zones, containers,
emplacements, recipes, plants, the plan of a zone."""

from typing import Any

from pydantic import ConfigDict

from ..crud import Disposition
from . import Bbox, Horodatage, Jour, Nombre, Sortie


class Serre(Sortie):
    id: str
    nom: str
    fuseau: str
    tarif_kwh: Nombre | None
    lux_vers_ppfd: Nombre
    config_version: int
    parametres: dict[str, Any] | None


class Cuve(Sortie):
    id: str
    serre_id: str
    volume_l: Nombre | None
    disposition: Disposition | None


class PlagePresence(Sortie):
    model_config = ConfigDict(extra="allow")
    debut: str
    fin: str


class Zone(Sortie):
    id: str
    serre_id: str
    nom: str
    cuve_id: str | None
    jour_debut: str
    presence_autorisee: list[PlagePresence] | None
    disposition: Disposition | None


class ZoneListe(Zone):
    """`GET /zones`: with the number of emplacements."""

    n_emplacements: int


class Contenant(Sortie):
    id: int
    type: str
    volume_l: Nombre | None
    materiau: str | None
    drainage: bool | None


class Emplacement(Sortie):
    id: str
    zone_id: str
    code: str
    mode_culture: str
    rangee: int | None
    colonne: int | None
    contenant_id: int | None
    disposition: Disposition | None


class Recette(Sortie):
    id: str
    espece: str
    stades: dict[str, dict[str, Any]]


class PlanteFiche(Sortie):
    id: str
    espece: str
    variete: str | None
    date_semis: Jour | None
    date_plantation: Jour | None
    stade: str
    recette_id: str | None
    etat_sante: str
    prioritaire: bool
    notes: str | None


class Plante(PlanteFiche):
    emplacement: str | None  # current emplacement, None: not in the greenhouse


class PlantePlacee(PlanteFiche):
    depuis: Horodatage  # start of its assignment to the emplacement


class VisionResume(Sortie):
    """Last classification of an emplacement (`serres.vision_summary`)."""

    ts: Horodatage
    image_id: str
    camera: str
    espece: str
    espece_conf: Nombre
    sante: str
    sante_conf: Nombre
    classe: str
    classe_conf: Nombre
    bbox: Bbox | None


class CameraVue(Sortie):
    id: str
    region: Bbox | None


class EmplacementPlan(Emplacement):
    contenant: Contenant | None
    plante: PlantePlacee | None
    capteurs: list[str]
    cameras: list[CameraVue]
    vision: VisionResume | None


class CameraPlan(Sortie):
    id: str
    emplacements: list[str]


class ZonePlan(Sortie):
    zone: Zone
    emplacements: list[EmplacementPlan]
    cameras: list[CameraPlan]


class AffectationPlante(Sortie):
    emplacement: str
    debut: Horodatage
    fin: Horodatage | None


class ActionPlante(Sortie):
    ts: Horodatage
    label: str
    resultat: str
    decision_id: str


class Historique(Sortie):
    plante: Plante
    affectations: list[AffectationPlante]
    actions: list[ActionPlante]
    vision: list[VisionResume]
