"""Rules editor (`regles.py`, docs/18 U8)."""

from typing import Literal

from . import Horodatage, Sortie

DocumentRegles = Literal["regles", "recettes"]


class EtatRegles(Sortie):
    document: DocumentRegles
    brouillon: str  # the reference itself when no draft is saved
    brouillon_ts: Horodatage | None
    reference: str  # last published version, or the source before any publication
    de: str  # "v<N>", "fichier" or "base"
    version: int | None  # last published version
    hors_editeur: bool  # recipes changed by the builder since that version
    modifie: bool  # draft != reference


class VerificationRegles(Sortie):
    valide: bool
    erreurs: list[str]
    avertissements: list[str]


class DiffRegles(Sortie):
    de: str
    a: str
    identique: bool
    diff: str


class VersionRegles(Sortie):
    version: int
    ts: Horodatage
    sha256: str
    config_version: int | None


class ContenuVersionRegles(VersionRegles):
    contenu: str


class PublicationRegles(Sortie):
    document: DocumentRegles
    version: int
    nouvelle: bool
    config_version: int
    avertissements: list[str]
    fichier: str
    installee: str | None
    rsync: str | None
