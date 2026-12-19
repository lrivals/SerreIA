"""Compaction of the history of a conversation (docs/18 G2): pure functions, no database.

Past `AgentConfig.compaction_tokens`, `Agent` asks the model for a summary of the oldest
turns (`RESUME_SYSTEME`) and keeps only the latest `compaction_tours` user messages with
their answers and tool calls. A turn starts at a user message written by the user (text,
not tool results), so a cut never separates a `tool_use` from its `tool_result`.

- Size: the input of the last API call as the API counted it (`input_tokens` + cache read
  + cache written) plus its output, which is now in the history; without a call since the
  last compaction (or without usage), an estimate of 4 characters per token over the JSON
  of the history (`estimate_tokens`).
- The summary goes to `agent_conversation.resume` and back at the head of the first user
  message at each call (`with_resume`), framed by `<resume_conversation>` (guardrail 10 of
  the system prompt). The identifiers cited in the summarized turns (`IDENT_RE`) are added
  to it by the code, whatever the model wrote.
- The thinking blocks of the kept turns are dropped (`strip_thinking`): a thinking block is
  bound to the history before it, which the summary changes, and the API may refuse it.
"""

import json
import re

from .prompts import RESUME_TAG

# Identifiers kept explicitly: decisions and proposals, alerts, images
# (`<camera>-<YYYYMMDDTHHMMSS>`), references of series of measurements.
IDENT_RE = re.compile(
    r"\b(?:dec|al)-[0-9A-Za-z_-]*[0-9A-Za-z]"
    r"|\b[a-z0-9]+(?:-[a-z0-9]+)*-\d{8}T\d{6}\b"
    r"|\bmesure:[^\s\"'\\,;)\]]+"
)
_TAG_RE = re.compile(rf"<(\s*/?\s*){RESUME_TAG}", re.IGNORECASE)
CHARS_PER_TOKEN = 4


def is_user_text(msg: dict) -> bool:
    """A message written by the user (the start of a turn), not tool results."""
    if msg.get("role") != "user":
        return False
    content = msg.get("content")
    if isinstance(content, str):
        return True
    return not any(b.get("type") == "tool_result" for b in content or [])


def cut_index(history: list[dict], keep: int) -> int:
    """Index of the first message kept: the start of the `keep`-th last turn; 0 when there
    is nothing older to summarize."""
    starts = [i for i, msg in enumerate(history) if is_user_text(msg)]
    if len(starts) <= keep:
        return 0
    return starts[len(starts) - keep] if keep > 0 else len(history)


def strip_thinking(history: list[dict]) -> list[dict]:
    """The history without its thinking blocks (text, tool calls and results stay)."""
    out = []
    for msg in history:
        content = msg.get("content")
        if msg.get("role") == "assistant" and isinstance(content, list):
            kept = [b for b in content if b.get("type") not in ("thinking", "redacted_thinking")]
            msg = dict(msg, content=kept or [{"type": "text", "text": "…"}])
        out.append(msg)
    return out


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if b.get("type") == "text")


def transcript(history: list[dict]) -> str:
    """The turns as text for the summary: messages, tool calls and results, no thinking."""
    lines = []
    for msg in history:
        content = msg.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        who = "Utilisateur" if msg.get("role") == "user" else "Agent"
        for b in blocks or []:
            kind = b.get("type")
            if kind == "text" and b.get("text"):
                lines.append(f"{who} : {b['text']}")
            elif kind == "tool_use":
                args = json.dumps(b.get("input"), ensure_ascii=False, sort_keys=True)
                lines.append(f"Appel d'outil {b.get('name')} {args}")
            elif kind == "tool_result":
                err = " (erreur)" if b.get("is_error") else ""
                lines.append(f"Résultat{err} : {_result_text(b.get('content'))}")
    return "\n".join(lines)


def identifiers(text: str) -> list[str]:
    """The identifiers cited in a text, sorted, without duplicates."""
    return sorted(set(IDENT_RE.findall(text)))


def escape(text: str) -> str:
    """A `<resume_conversation>` tag in the text cannot close the frame early."""
    return _TAG_RE.sub(lambda g: "&lt;" + g.group(1) + RESUME_TAG, text)


def resume_block(resume: dict) -> str:
    ids = ", ".join(resume.get("identifiants") or []) or "aucun"
    return (
        f"<{RESUME_TAG}>\n"
        f"Résumé automatique des {resume['messages_resumes']} messages les plus anciens de "
        "cette conversation (le journal complet reste sur le serveur).\n\n"
        f"{escape(resume['texte'])}\n\n"
        f"Identifiants cités avant ce résumé : {escape(ids)}\n"
        f"</{RESUME_TAG}>"
    )


def with_resume(resume: dict | None, history: list[dict]) -> list[dict]:
    """The messages sent to the model: the summary as a first text block of the first user
    message. The same bytes at every call until the next compaction (prompt cache)."""
    if not resume or not history:
        return history
    first = history[0]
    content = first["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
    head = {"role": first["role"], "content": [{"type": "text", "text": resume_block(resume)}]}
    head["content"] += blocks
    return [head, *history[1:]]


def summary_request(resume: dict | None, old: list[dict]) -> list[dict]:
    """The user message asking the summary of `old` (and of the previous summary)."""
    previous = ""
    if resume:
        previous = f"Résumé précédent :\n{resume_block(resume)}\n\n"
    text = (
        f"{previous}Échanges à résumer :\n<echanges>\n{transcript(old)}\n</echanges>\n\n"
        "Écris le résumé."
    )
    return [{"role": "user", "content": text}]


def estimate_tokens(resume: dict | None, history: list[dict]) -> int:
    size = len(json.dumps(history, ensure_ascii=False))
    if resume:
        size += len(resume_block(resume))
    return size // CHARS_PER_TOKEN
