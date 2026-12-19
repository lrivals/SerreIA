"""Alerts (`alertes.py`, dashboard)."""

from typing import Literal

from . import Horodatage, Sortie

Niveau = Literal["info", "warning", "critique"]


class AlerteResume(Sortie):
    id: str
    ts: Horodatage
    niveau: Niveau
    message: str
    source: str


class Alerte(AlerteResume):
    zone: str
    acquittee: bool
