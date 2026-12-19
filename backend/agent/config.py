"""Settings of the agent (docs/11 §2, §4.8), from the environment of the backend.

- `SERREIA_AGENT_MODEL`: `claude-sonnet-5-5` by default, `claude-opus-5-5` for long analyses;
- `SERREIA_AGENT_EFFORT`: low | medium | high (default medium: chat with a few tool calls);
- `SERREIA_AGENT_TOKENS_CONVERSATION` / `SERREIA_AGENT_TOKENS_JOUR`: budgets, counted on the
  tokens logged in `agent_journal` (input + output, cache included);
- `SERREIA_AGENT_BUDGET_EUR_JOUR`: budget in euros over 24 h (docs/18 G3), 5 € by default, 0
  for none; cost of the logged tokens at the prices of `couts.PRIX_USD_MTOK` converted with
  `SERREIA_USD_EUR` (0.86 by default); a model without a price costs nothing there;
- `SERREIA_AGENT_CAPTURES_HEURE`: captures the agent may ask per camera and per hour
  (`demander_capture`, docs/18 G4), 6 by default;
- `SERREIA_AGENT_COMPACTION_TOKENS`: size of the history (tokens of input of the last call)
  past which its oldest turns are replaced by a summary (docs/18 G2), 150 000 by default,
  0 to never compact; `SERREIA_AGENT_COMPACTION_TOURS`: latest user messages kept as they
  are, with their answers and tool calls (2 by default).
"""

import os
from dataclasses import dataclass, field

DEFAULT_MODEL = "claude-sonnet-5-5"


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class AgentConfig:
    modele: str = field(
        default_factory=lambda: os.environ.get("SERREIA_AGENT_MODEL", DEFAULT_MODEL)
    )
    effort: str = field(default_factory=lambda: os.environ.get("SERREIA_AGENT_EFFORT", "medium"))
    max_tokens: int = 16000  # one answer
    max_tours: int = 12  # API calls for one user message (tool loop)
    tokens_conversation: int = field(
        default_factory=lambda: _env_int("SERREIA_AGENT_TOKENS_CONVERSATION", 400_000)
    )
    tokens_jour: int = field(
        default_factory=lambda: _env_int("SERREIA_AGENT_TOKENS_JOUR", 3_000_000)
    )
    budget_eur_jour: float = field(
        default_factory=lambda: _env_float("SERREIA_AGENT_BUDGET_EUR_JOUR", 5.0)
    )
    captures_par_heure: int = field(
        default_factory=lambda: _env_int("SERREIA_AGENT_CAPTURES_HEURE", 6)
    )
    compaction_tokens: int = field(
        default_factory=lambda: _env_int("SERREIA_AGENT_COMPACTION_TOKENS", 150_000)
    )
    compaction_tours: int = field(
        default_factory=lambda: _env_int("SERREIA_AGENT_COMPACTION_TOURS", 2)
    )
    expiration_s: float = 7200.0  # a proposal not validated expires (docs/11 §4.5)
    # Actuators without `duree_max_s` (ventilation, LED, heating): longest proposal.
    duree_max_defaut_s: float = 4 * 3600.0
    max_points: int = 500  # get_mesures: series downsampled to this many points
    # Server-side fallback when a safety classifier declines (Claude API only).
    fallbacks: bool = True
