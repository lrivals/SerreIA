"""Consumption (`consommation.py`, `backend/consumption.py`)."""

from typing import Literal

from . import Jour, Nombre, Sortie


class Totaux(Sortie):
    kwh: Nombre
    litres: Nombre
    litres_circules: Nombre
    ml: Nombre
    cout: Nombre


class ConsoActionneur(Sortie):
    """Over the period: only the quantities the actuator gives."""

    zone: str
    type: str
    heures_on: Nombre
    kwh: Nombre = None
    litres: Nombre = None
    litres_circules: Nombre = None
    ml: Nombre = None
    cout: Nombre = None
    dli: Nombre = None


class ConsoActionneurJour(Sortie):
    zone: str
    type: str
    heures_on: Nombre
    kwh: Nombre | None
    litres: Nombre | None
    litres_circules: Nombre | None
    ml: Nombre | None
    cout: Nombre | None


class ConsoJour(Sortie):
    jour: Jour
    totaux: Totaux
    actionneurs: dict[str, ConsoActionneurJour]


class LumiereJour(Sortie):
    jour: Jour
    zone: str
    dli_total: Nombre | None
    dli_led: Nombre
    dli_naturel: Nombre | None
    couverture: Nombre


class Consommation(Sortie):
    periode: Literal["jour", "semaine", "mois"]
    du: Jour
    au: Jour
    jour_en_cours: bool
    totaux: Totaux
    tarif_kwh: Nombre | None
    actionneurs: dict[str, ConsoActionneur]
    par_jour: list[ConsoJour]
    lumiere: list[LumiereJour]
    note: str
    dli_cible: dict[str, Nombre | None]  # per zone, None without a recipe
    estime: bool
