"""Equipment (`equipements.py`): sensors, actuators, cameras, nodes."""

from typing import Any, Literal

from pydantic import ConfigDict

from ..crud import Disposition
from . import Bbox, Horodatage, Jour, Nombre, Sortie


class Etalonnage(Sortie):
    """{date, methode, coefficients…}: free form, `date` read for the reminder."""

    model_config = ConfigDict(extra="allow")
    date: str | None = None
    methode: str | None = None


class DerniereMesure(Sortie):
    ts: Horodatage
    valeur: Nombre


class Capteur(Sortie):
    id: str
    materiel: str | None
    noeud: str
    zone: str
    type: str
    emplacement: str | None
    modele: str | None
    cuve_id: str | None
    etalonnage: Etalonnage | None
    plage_min: Nombre | None
    plage_max: Nombre | None
    disposition: Disposition | None
    emplacements_couverts: list[str]
    derniere_mesure: DerniereMesure | None
    etalonnage_echeance: Jour | None
    etalonnage_en_retard: bool


class EtatActionneur(Sortie):
    ts: Horodatage
    action: str
    valeur: Nombre | None


class Actionneur(Sortie):
    id: str
    zone_id: str
    type: str
    noeud: str
    commande: str
    puissance_w: Nombre | None
    debit_l_h: Nombre | None
    debit_ml_min: Nombre | None
    ppfd_max: Nombre | None
    duree_max_s: Nombre | None
    parametres: dict[str, Any] | None
    disposition: Disposition | None
    etat: EtatActionneur | None


class RegionCamera(Sortie):
    emplacement_id: str
    bbox: Bbox | None


class DerniereImage(Sortie):
    image_id: str
    ts: Horodatage


class Camera(Sortie):
    id: str
    zone_id: str
    disposition: Disposition | None
    regions: list[RegionCamera]
    derniere_image: DerniereImage | None


class Noeud(Sortie):
    id: str
    status: Literal["online", "offline"] | None
    status_ts: Horodatage | None
    derniere_mesure: Horodatage | None
    zones: list[str]
