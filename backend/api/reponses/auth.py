"""Authentication (`auth.py`) and liveness (`sante.py`, `GET /healthz`)."""

from . import Horodatage, Sortie


class StatutAuth(Sortie):
    requise: bool
    utilisateur: str | None


class Jeton(Sortie):
    jeton: str
    utilisateur: str
    expire: Horodatage


class Ok(Sortie):
    ok: bool
