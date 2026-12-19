"""Measurements, dashboard, vision and images (`mesures.py`), clock (`consommation.py`)."""

from typing import Any, Literal

from . import Horodatage, Nombre, Sortie
from .alertes import AlerteResume
from .decisions import DecisionResume
from .equipements import Actionneur
from .structure import VisionResume

Point = tuple[Horodatage, Nombre]


class Serie(Sortie):
    type: str
    emplacement: str | None
    unite: str
    n_mesures: int
    min: Nombre
    max: Nombre
    moyenne: Nombre
    points: list[Point]


class Mesures(Sortie):
    zone: str
    debut: Horodatage
    fin: Horodatage
    agregat: str
    source: str  # table read: mesure, mesure_1h or mesure_1j
    series: list[Serie]


class Tuile(Sortie):
    type: str
    emplacement: str | None
    valeur: Nombre
    unite: str
    qualite: str
    ts: Horodatage
    plage: tuple[Nombre, Nombre] | None
    statut: Literal["ok", "attention", "alerte", "inconnu"]
    points: list[Point]


class DetectionTableau(VisionResume):
    emplacement: str | None


class ImageTableau(Sortie):
    image_id: str
    ts: Horodatage
    camera: str
    detections: list[DetectionTableau]


class ZoneNom(Sortie):
    id: str
    nom: str


class Tableau(Sortie):
    zone: ZoneNom
    jour: bool
    consignes: dict[str, Any] | None
    mesures: list[Tuile]
    actionneurs: list[Actionneur]
    image: ImageTableau | None
    alertes: list[AlerteResume]
    propositions: list[DecisionResume]


class VisionDetail(VisionResume):
    """`GET /vision`: one row per detection."""

    zone: str
    emplacement: str | None
    modele: str
    score_anomalie: Nombre


class ImageRecue(Sortie):
    image_id: str
    jpeg: bool


class Horloge(Sortie):
    maintenant: Horodatage
