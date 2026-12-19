"""Cost of the agent in USD and in euros (docs/18 G3), from the `usage` of the API calls.

- `PRIX_USD_MTOK`: price per million tokens of each model (input, output, cache read, cache
  write), used by the daily budget in euros (`loop.py`), `GET /api/health` and the report
  of `make agent-eval` (`eval.py`);
- `SERREIA_USD_EUR`: exchange rate USD → EUR, `TAUX_USD_EUR_DEFAUT` (0.86) by default, to
  update by hand;
- `cout_journal`: cost of the API calls logged in `agent_journal` since an instant, one
  price per model (the logged `modele`).

Tokens come as the `fin` event gives them (`entree`, `sortie`, `cache_lus`, `cache_ecrits`).
A model not listed has no cost (None); its tokens still count in the token budgets.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import models as m
from ..settings import Reglages, reglages

# Price in USD per million tokens: (input, output, cache read, cache write 5 min), list
# prices of the Claude API as known on 2026-11-03 — À VÉRIFIER on the pricing page before
# trusting a cost; cache write taken at 1.25 × input. A model not listed: cost unknown.
PRIX_USD_MTOK = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
TOKEN_KEYS = ("entree", "sortie", "cache_lus", "cache_ecrits")
TAUX_USD_EUR_DEFAUT = Reglages.model_fields["usd_eur"].default  # 0.86, see backend/settings.py


def taux_usd_eur() -> float:
    return reglages().usd_eur  # SERREIA_USD_EUR, TAUX_USD_EUR_DEFAUT when unset


def prix(modele: str | None) -> tuple[float, float, float, float] | None:
    """Prices of a model, also for a dated id (`claude-opus-5-5-2026…`); None if unknown."""
    if not modele:
        return None
    if modele in PRIX_USD_MTOK:
        return PRIX_USD_MTOK[modele]
    known = [k for k in PRIX_USD_MTOK if modele.startswith(k + "-")]
    return PRIX_USD_MTOK[max(known, key=len)] if known else None


def cout_usd(tokens: dict | None, modele: str | None) -> float | None:
    """Cost (USD) of tokens `{entree, sortie, cache_lus, cache_ecrits}`; None for a model
    without a price."""
    p = prix(modele)
    if p is None:
        return None
    return sum((tokens or {}).get(k, 0) * x for k, x in zip(TOKEN_KEYS, p, strict=True)) / 1e6


def cout_eur(tokens: dict | None, modele: str | None, taux: float | None = None) -> float | None:
    usd = cout_usd(tokens, modele)
    return None if usd is None else usd * (taux_usd_eur() if taux is None else taux)


def cout_journal(s: Session, depuis: datetime, conversation_id: str | None = None) -> dict:
    """Cost of the calls logged since `depuis` (of one conversation, or all):
    `{eur, usd, tokens_sans_prix}`, the tokens of models without a price left out of the
    cost."""
    j = m.AgentJournal
    q = (
        select(j.modele, func.sum(j.tokens_entree), func.sum(j.tokens_sortie),
               func.sum(j.tokens_cache_lus), func.sum(j.tokens_cache_ecrits))
        .where(j.ts >= depuis)
        .group_by(j.modele)
    )  # fmt: skip
    if conversation_id is not None:
        q = q.where(j.conversation_id == conversation_id)
    usd, sans_prix = 0.0, 0
    for modele, *values in s.execute(q).all():
        tokens = dict(zip(TOKEN_KEYS, (int(v or 0) for v in values), strict=True))
        c = cout_usd(tokens, modele)
        if c is None:
            sans_prix += sum(tokens.values())
        else:
            usd += c
    return dict(eur=usd * taux_usd_eur(), usd=usd, tokens_sans_prix=sans_prix)
