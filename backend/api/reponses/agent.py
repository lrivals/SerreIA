"""Agent (`agent.py`): status, conversations and their log."""

from typing import Any, Literal

from . import Horodatage, Sortie


class StatutAgent(Sortie):
    disponible: bool
    modele: str | None


class ConversationResume(Sortie):
    id: str
    titre: str
    utilisateur: str
    modele: str
    ts_debut: Horodatage
    ts_maj: Horodatage
    tokens: int


class MessageAgent(Sortie):
    """A message of the Claude API, its content blocks as returned (thinking included)."""

    role: Literal["user", "assistant"]
    content: str | list[dict[str, Any]]


class TokensJournal(Sortie):
    entree: int
    sortie: int
    cache_lus: int
    cache_ecrits: int


class EntreeJournal(Sortie):
    ts: Horodatage
    type: str  # utilisateur | assistant | appel_outil | resultat_outil | compaction | erreur
    contenu: dict[str, Any]
    modele: str | None
    request_id: str | None  # of the Claude API request (`req_…`), None without one
    tokens: TokensJournal


class PropositionAgent(Sortie):
    decision_id: str
    outil: str
    statut: str | None  # of the decision, None if it is gone
    justification: str
    preuves_refs: list[Any]
    consigne: dict[str, Any] | None
    appliquee: Horodatage | None
    fin: Horodatage | None
    restauree: Horodatage | None


class ConversationDetail(Sortie):
    id: str
    titre: str
    utilisateur: str
    modele: str
    ts_debut: Horodatage
    ts_maj: Horodatage
    messages: list[MessageAgent]
    journal: list[EntreeJournal]
    propositions: list[PropositionAgent]
