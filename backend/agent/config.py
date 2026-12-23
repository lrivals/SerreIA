"""Settings of the agent (docs/11 §2, §4.8), from the environment of the backend.

- `SERREIA_AGENT_MODEL`: `claude-sonnet-5-5` by default, `claude-opus-5-5` for long analyses;
- `SERREIA_AGENT_EFFORT`: low | medium | high (default medium: chat with a few tool calls);
- `SERREIA_AGENT_TOKENS_CONVERSATION` / `SERREIA_AGENT_TOKENS_JOUR`: budgets, counted on the
  tokens logged in `agent_journal` (input + output, cache included);
- `SERREIA_AGENT_BUDGET_EUR_JOUR`: budget in euros over 24 h (docs/18 G3), 5 € by default, 0
  for none; cost of the logged tokens at the prices of `couts.PRIX_USD_MTOK` converted with
  `SERREIA_USD_EUR` (0.86 by default); a model without a price costs nothing there;
- `SERREIA_AGENT_CAPTURES_HEURE`: captures the agent may ask per camera and per hour
  (`demander_capture`, docs/18 G4), 6 by default; `noter_humectation` records at most 4
  observations per zone and per hour (docs/22 L6);
- `SERREIA_AGENT_COMPACTION_TOKENS`: size of the history (tokens of input of the last call)
  past which its oldest turns are replaced by a summary (docs/18 G2), 150 000 by default,
  0 to never compact; `SERREIA_AGENT_COMPACTION_TOURS`: latest user messages kept as they
  are, with their answers and tool calls (2 by default).

The variables are read by `backend.settings` (docs/18 A4); explicit arguments win.
"""

from dataclasses import dataclass, field

from ..settings import Reglages, reglages

DEFAULT_MODEL = Reglages.model_fields["agent_model"].default


def _env(name: str):
    return field(default_factory=lambda: getattr(reglages(), name))


@dataclass(frozen=True)
class AgentConfig:
    modele: str = _env("agent_model")
    effort: str = _env("agent_effort")
    max_tokens: int = 16000  # one answer
    max_tours: int = 12  # API calls for one user message (tool loop)
    tokens_conversation: int = _env("agent_tokens_conversation")
    tokens_jour: int = _env("agent_tokens_jour")
    budget_eur_jour: float = _env("agent_budget_eur_jour")
    captures_par_heure: int = _env("agent_captures_heure")
    humectations_par_heure: int = 4  # noter_humectation, per zone (docs/22 L6)
    compaction_tokens: int = _env("agent_compaction_tokens")
    compaction_tours: int = _env("agent_compaction_tours")
    expiration_s: float = 7200.0  # a proposal not validated expires (docs/11 §4.5)
    # Actuators without `duree_max_s` (ventilation, LED, heating): longest proposal.
    duree_max_defaut_s: float = 4 * 3600.0
    max_points: int = 500  # get_mesures: series downsampled to this many points
    # Server-side fallback when a safety classifier declines (Claude API only).
    fallbacks: bool = True
