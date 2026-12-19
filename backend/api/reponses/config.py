"""Configuration published to the controller (`config.py`)."""

from . import Horodatage, Sortie


class Coherence(Sortie):
    valide: bool
    erreurs: list[str]
    avertissements: list[str]


class VersionConfig(Sortie):
    version: int
    ts: Horodatage
    sha256: str


class DiffConfig(Sortie):
    de: str
    a: str
    identique: bool
    diff: str


class Publication(Sortie):
    config_version: int
    nouvelle: bool
    avertissements: list[str]
    fichier: str
    installee: str | None
    rsync: str | None
