"""Web Push notifications of the critical alerts (`push.py`, docs/18 U6)."""

from . import Horodatage, Sortie


class ClePush(Sortie):
    cle: str  # public VAPID key, base64url: `applicationServerKey` of the browser


class AbonnementPush(Sortie):
    endpoint: str
    creation: Horodatage
    nouveau: bool  # False: endpoint already known, its keys refreshed


class EssaiPush(Sortie):
    ok: bool
    statut: int | None  # HTTP status of the push service; None: not reached
    erreur: str | None
    supprime: bool  # 404 / 410: subscription expired, deleted
