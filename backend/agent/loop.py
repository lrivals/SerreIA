"""Tool-use loop of the agent (docs/11 §2): one user message → events for the UI.

`Agent.chat()` yields events (dicts with a `type`):
- `conversation` {id}: first event, the id to send back to continue the conversation;
- `texte` {texte}: a delta of the answer, as it streams;
- `outil` {nom, arguments, resume, erreur}: a tool call and the summary of its result;
- `proposition` {decision}: a proposal created (card Valider / Rejeter of the UI);
- `erreur` {message}: agent unavailable, budget reached, refusal of the model, internal
  error…;
- `fin` {tokens}: always the last event, with the tokens of this message.

Everything is logged in `agent_journal` (docs/11 §4.6): user message, answers with the
model and the tokens, tool calls with their arguments and results, errors. Budgets
(docs/11 §4.8) are checked on the logged tokens before each API call: tokens per
conversation and over 24 h, and euros over 24 h (docs/18 G3, `couts.py`). The history is
saved only at consistent points (no `tool_use` without its result).

Before a new user message, a history past `compaction_tokens` is compacted (docs/18 G2,
`compaction.py`): its oldest turns are replaced by a summary written by the model, kept in
`agent_conversation.resume` and logged as `compaction` with its tokens (they count in the
budgets). If the summary fails, the full history is kept, the failure logged, and the
message goes on as usual.
"""

import json
import logging
import traceback
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ..db import models as m
from ..db.session import utc
from ..traceability import reconcile
from . import compaction
from .config import AgentConfig
from .consignes import restore_expired
from .couts import cout_journal
from .llm import AgentIndisponible, Turn
from .prompts import RESUME_SYSTEME, system_blocks
from .tools import ToolResult, Tools, definitions

log = logging.getLogger(__name__)

TOKEN_COLS = (
    m.AgentJournal.tokens_entree,
    m.AgentJournal.tokens_sortie,
    m.AgentJournal.tokens_cache_lus,
    m.AgentJournal.tokens_cache_ecrits,
)


class Agent:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        llm,
        publisher=None,
        cfg: AgentConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.sessions = sessions
        self.llm = llm
        self.cfg = cfg or AgentConfig()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.tools = Tools(sessions, publisher, self.cfg, self.clock)

    def chat(
        self, message: str, conversation_id: str | None = None, utilisateur: str = "ui"
    ) -> Iterator[dict]:
        """The events of one message; an unexpected error gives `erreur` too, never a cut
        stream, and `fin` always closes it (docs/18 G1)."""
        cid, total = conversation_id, dict(entree=0, sortie=0, cache_lus=0, cache_ecrits=0)
        try:
            for e in self._chat(message, conversation_id, utilisateur, total):
                if e["type"] == "conversation":
                    cid = e["id"]
                yield e
        except Exception:
            log.exception("agent %s", cid)
            yield self._crash(cid, traceback.format_exc())
        yield dict(type="fin", conversation=cid, tokens=total)

    def _crash(self, cid: str | None, trace: str) -> dict:
        message = "erreur interne de l'agent (voir le journal du serveur)"
        try:
            with self.sessions.begin() as s:
                self._log(s, cid or "", "erreur", {"message": message, "trace": trace})
        except Exception:  # the database itself may be the cause
            log.exception("journal de l'agent")
        return dict(type="erreur", message=message)

    def _chat(
        self, message: str, conversation_id: str | None, utilisateur: str, total: dict
    ) -> Iterator[dict]:
        now = utc(self.clock())
        with self.sessions.begin() as s:
            reconcile(s, now)  # expired proposals, plant states…
            restore_expired(s, now)
            conv = s.get(m.AgentConversation, conversation_id) if conversation_id else None
            if conversation_id and conv is None:
                yield dict(type="erreur", message=f"conversation inconnue {conversation_id}")
                return
            if conv is None:
                conv = m.AgentConversation(
                    id=f"conv-{uuid.uuid4().hex[:12]}", ts_debut=now, ts_maj=now,
                    utilisateur=utilisateur, modele=self.llm.modele, titre=message[:80],
                    messages=[],
                )  # fmt: skip
                s.add(conv)
            cid, history, resume = conv.id, list(conv.messages), conv.resume
            tz = s.scalars(select(m.Serre.fuseau)).first() or "UTC"
            self._log(s, cid, "utilisateur", {"texte": message, "utilisateur": utilisateur})
        yield dict(type="conversation", id=cid)

        from zoneinfo import ZoneInfo

        local = now.astimezone(ZoneInfo(tz)).isoformat(timespec="minutes")
        history, resume = self._compact(cid, history, resume, total)
        history.append({"role": "user", "content": f"[{local}] {message}"})
        self._save(cid, history)
        tools = definitions()
        for _ in range(self.cfg.max_tours):
            refus = self._budget(cid)
            if refus:
                yield self._error(cid, refus)
                return
            with self.sessions.begin() as s:
                system = system_blocks(s)
            try:
                sent = compaction.with_resume(resume, history)
                turn: Turn = yield from self._stream(system, tools, sent)
            except AgentIndisponible as e:
                yield self._error(cid, f"agent indisponible : {e}", e.request_id)
                return
            u = turn.usage
            for k, key in (("entree", "input_tokens"), ("sortie", "output_tokens"),
                           ("cache_lus", "cache_read_input_tokens"),
                           ("cache_ecrits", "cache_creation_input_tokens")):  # fmt: skip
                total[k] += u.get(key, 0)
            with self.sessions.begin() as s:
                self._log(s, cid, "assistant", {"content": turn.content,
                                                 "stop_reason": turn.stop_reason},
                          turn.modele or self.llm.modele, u, turn.request_id)  # fmt: skip
            history.append({"role": "assistant", "content": turn.content})
            if turn.stop_reason == "pause_turn":
                self._save(cid, history)
                continue
            if turn.stop_reason == "refusal":
                self._save(cid, history)
                yield self._error(cid, "le modèle a refusé de répondre à cette demande")
                return
            uses = turn.tool_uses
            if not uses:
                self._save(cid, history)
                return
            if turn.stop_reason == "max_tokens":  # a truncated tool input is never run
                history.pop()
                self._save(cid, history)
                yield self._error(cid, "réponse tronquée (max_tokens), outil non exécuté")
                return
            results = []
            for use in uses:
                if use["id"] in turn.illisibles:
                    r = ToolResult(
                        {"erreur": "arguments illisibles (JSON invalide) : refaire l'appel"},
                        error=True,
                        resume="arguments illisibles",
                    )
                else:
                    r = self.tools.run(use["name"], use.get("input"), cid)
                with self.sessions.begin() as s:
                    call = {"id": use["id"], "nom": use["name"]}
                    self._log(s, cid, "appel_outil", dict(call, arguments=use.get("input")))
                    detail = dict(call, erreur=r.error, resultat=r.content)
                    if r.trace:
                        detail["trace"] = r.trace
                    self._log(s, cid, "resultat_outil", detail)
                yield dict(type="outil", nom=use["name"], arguments=use.get("input"),
                           resume=r.resume, erreur=r.error)  # fmt: skip
                if r.proposition is not None:
                    yield dict(type="proposition", decision=_jsonable(r.proposition))
                block = {"type": "tool_result", "tool_use_id": use["id"], "content": r.text()}
                if r.error:
                    block["is_error"] = True
                results.append(block)
            history.append({"role": "user", "content": results})  # all results at once
            self._save(cid, history)
        yield self._error(cid, f"trop d'appels d'outils ({self.cfg.max_tours}) pour un message")

    # --- compaction (docs/18 G2) -----------------------------------------------------------

    def _compact(
        self, cid: str, history: list[dict], resume: dict | None, total: dict
    ) -> tuple[list[dict], dict | None]:
        """The history and summary to go on with: compacted past the threshold, unchanged
        below it, when nothing is old enough, when the budget is spent or when the summary
        fails (then logged as `erreur`, the message goes on with the full history)."""
        if self.cfg.compaction_tokens <= 0:
            return history, resume
        size, measure = self._size(cid, history, resume)
        cut = compaction.cut_index(history, self.cfg.compaction_tours)
        if size < self.cfg.compaction_tokens or cut == 0 or self._budget(cid):
            return history, resume
        old, kept = history[:cut], history[cut:]
        try:
            turn = _consume(
                self.llm.turn(
                    [{"type": "text", "text": RESUME_SYSTEME}],
                    [],
                    compaction.summary_request(resume, old),
                )
            )
            texte = turn.text.strip()
            if turn.stop_reason == "refusal" or not texte:
                raise AgentIndisponible(f"résumé vide ({turn.stop_reason})")
        except Exception as e:
            if not isinstance(e, AgentIndisponible):
                log.exception("compaction %s", cid)
            log.warning("agent %s : compaction impossible : %s", cid, e)
            with self.sessions.begin() as s:
                detail = {
                    "message": f"compaction impossible, historique gardé en entier : {e}",
                    "compaction": dict(taille=size, mesure=measure, messages=len(old)),
                }
                if not isinstance(e, AgentIndisponible):
                    detail["trace"] = traceback.format_exc()
                self._log(s, cid, "erreur", detail,
                          request_id=getattr(e, "request_id", None))  # fmt: skip
            return history, resume
        u = turn.usage
        for k, key in (("entree", "input_tokens"), ("sortie", "output_tokens"),
                       ("cache_lus", "cache_read_input_tokens"),
                       ("cache_ecrits", "cache_creation_input_tokens")):  # fmt: skip
            total[k] += u.get(key, 0)
        before = list(resume.get("identifiants", [])) if resume else []
        new = dict(
            texte=texte,
            identifiants=sorted(set(before) | set(compaction.identifiers(
                compaction.transcript(old)))),
            messages_resumes=len(old) + (resume or {}).get("messages_resumes", 0),
            compactions=(resume or {}).get("compactions", 0) + 1,
            ts=utc(self.clock()).isoformat(),
        )  # fmt: skip
        kept = compaction.strip_thinking(kept)
        with self.sessions.begin() as s:
            conv = s.get(m.AgentConversation, cid)
            conv.messages, conv.resume = _jsonable(kept), _jsonable(new)
            conv.ts_maj = utc(self.clock())
            self._log(s, cid, "compaction",
                      dict(resume=new, taille=size, mesure=measure, messages_resumes=len(old),
                           messages_gardes=len(kept), stop_reason=turn.stop_reason),
                      turn.modele or self.llm.modele, u, turn.request_id)  # fmt: skip
        return kept, new

    def _size(self, cid: str, history: list[dict], resume: dict | None) -> tuple[int, str]:
        """Tokens of the history: the input and output of the last API call of the
        conversation as the API counted them (`usage`), or, without any since the last
        compaction, an estimate (`compaction.estimate_tokens`)."""
        with self.sessions.begin() as s:
            last = s.scalars(
                select(m.AgentJournal)
                .where(m.AgentJournal.conversation_id == cid,
                       m.AgentJournal.type.in_(("assistant", "compaction")))
                .order_by(m.AgentJournal.id.desc())
                .limit(1)
            ).first()  # fmt: skip
            used = 0 if last is None or last.type != "assistant" else sum(
                (last.tokens_entree, last.tokens_cache_lus, last.tokens_cache_ecrits,
                 last.tokens_sortie))  # fmt: skip
        if used:
            return used, "usage"
        return compaction.estimate_tokens(resume, history), "estimation"

    # --- helpers ---------------------------------------------------------------------------

    def _stream(self, system, tools, history):
        gen = self.llm.turn(system, tools, history)
        while True:
            try:
                delta = next(gen)
            except StopIteration as stop:
                return stop.value
            yield dict(type="texte", texte=delta)

    def _budget(self, cid: str) -> str | None:
        now = utc(self.clock())
        tokens = sum(TOKEN_COLS)
        with self.sessions.begin() as s:
            conv = s.scalar(
                select(func.coalesce(func.sum(tokens), 0)).where(
                    m.AgentJournal.conversation_id == cid
                )
            )
            day = s.scalar(
                select(func.coalesce(func.sum(tokens), 0)).where(
                    m.AgentJournal.ts >= now - timedelta(hours=24)
                )
            )
            eur = (
                cout_journal(s, now - timedelta(hours=24))["eur"]
                if self.cfg.budget_eur_jour > 0
                else 0.0
            )
        if conv >= self.cfg.tokens_conversation:
            return f"budget de la conversation atteint ({conv} tokens) : en ouvrir une nouvelle"
        if day >= self.cfg.tokens_jour:
            return f"budget journalier de l'agent atteint ({day} tokens sur 24 h)"
        if self.cfg.budget_eur_jour > 0 and eur >= self.cfg.budget_eur_jour:
            return (
                f"budget journalier de l'agent atteint ({_eur(eur)} sur 24 h, "
                f"budget {_eur(self.cfg.budget_eur_jour)})"
            )
        return None

    def _log(self, s: Session, cid: str, type_: str, contenu: dict, modele=None, usage=None,
             request_id: str | None = None):  # fmt: skip
        u = usage or {}
        s.add(
            m.AgentJournal(
                conversation_id=cid,
                ts=utc(self.clock()),
                type=type_,
                contenu=_jsonable(contenu),
                modele=modele,
                tokens_entree=u.get("input_tokens", 0),
                tokens_sortie=u.get("output_tokens", 0),
                tokens_cache_lus=u.get("cache_read_input_tokens", 0),
                tokens_cache_ecrits=u.get("cache_creation_input_tokens", 0),
                request_id=request_id,
            )
        )

    def _save(self, cid: str, history: list[dict]) -> None:
        with self.sessions.begin() as s:
            conv = s.get(m.AgentConversation, cid)
            conv.messages, conv.ts_maj = _jsonable(history), utc(self.clock())

    def _error(self, cid: str, message: str, request_id: str | None = None) -> dict:
        log.warning("agent %s : %s%s", cid, message, f" ({request_id})" if request_id else "")
        with self.sessions.begin() as s:
            self._log(s, cid, "erreur", {"message": message}, request_id=request_id)
        return dict(type="erreur", message=message)


def _eur(x: float) -> str:
    return f"{x:.2f} €".replace(".", ",")


def _consume(gen) -> Turn:
    """The `Turn` of `llm.turn()`, its text deltas dropped (the summary is not shown)."""
    while True:
        try:
            next(gen)
        except StopIteration as stop:
            return stop.value


def _jsonable(x):
    return json.loads(json.dumps(x, ensure_ascii=False, default=str))
