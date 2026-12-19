"""Compaction of the history of the agent (docs/18 G2), with the scripted LLM: no network,
no API key."""

from sqlalchemy import select

from backend.agent import compaction
from backend.agent.config import AgentConfig
from backend.agent.fixtures import IMAGES, MILDIOU_ID, history_db
from backend.agent.llm import AgentIndisponible, ScriptedLLM
from backend.agent.loop import Agent
from backend.agent.prompts import RESUME_SYSTEME, RESUME_TAG
from backend.db import models as m

ALERTE = "al-z1-mildiou"
RESUME = "L'utilisateur a demandé la cause de la ventilation : règle mildiou, voir l'alerte."
THINKING = {"type": "thinking", "thinking": "", "signature": "sig"}
NO_COMPACTION = AgentConfig(compaction_tokens=0)


def run(agent, message, cid=None):
    return list(agent.chat(message, cid))


def journal(sessions, cid, type_=None) -> list[m.AgentJournal]:
    with sessions.begin() as s:
        q = select(m.AgentJournal).where(m.AgentJournal.conversation_id == cid)
        if type_:
            q = q.where(m.AgentJournal.type == type_)
        rows = list(s.scalars(q.order_by(m.AgentJournal.id)))
        s.expunge_all()
        return rows


def conversation(sessions, cid) -> m.AgentConversation:
    with sessions.begin() as s:
        conv = s.get(m.AgentConversation, cid)
        s.expunge(conv)
        return conv


def assert_paired(messages: list[dict]) -> None:
    """Every tool_use has its tool_result in the next message, and the reverse."""
    for i, msg in enumerate(messages):
        content = msg["content"] if isinstance(msg["content"], list) else []
        uses = {b["id"] for b in content if b.get("type") == "tool_use"}
        if uses:
            nxt = messages[i + 1]["content"]
            assert {b["tool_use_id"] for b in nxt if b.get("type") == "tool_result"} == uses
        results = {b["tool_use_id"] for b in content if b.get("type") == "tool_result"}
        if results:
            prev = messages[i - 1]["content"]
            assert {b["id"] for b in prev if b.get("type") == "tool_use"} == results


def three_messages():
    """A conversation of three messages, the second with a tool call; its history has a
    thinking block in the answer to the third message."""
    sessions, h = history_db()
    clock = {"t": h.now}
    llm = ScriptedLLM([
        [f"La décision {MILDIOU_ID} vient de l'alerte {ALERTE} et de l'image {IMAGES[-1]}."],
        [("tool", "get_serre", {})],
        ["La serre a deux zones."],
        ["Rien d'autre."],
    ])  # fmt: skip
    agent = Agent(sessions, llm, cfg=NO_COMPACTION, clock=lambda: clock["t"])
    cid = run(agent, "Pourquoi la ventilation a tourné cette nuit ?")[0]["id"]
    run(agent, "Décris la serre", cid)
    run(agent, "Autre chose ?", cid)
    with sessions.begin() as s:
        conv = s.get(m.AgentConversation, cid)
        msgs = list(conv.messages)
        msgs[-1] = dict(msgs[-1], content=[THINKING, *msgs[-1]["content"]])
        conv.messages = msgs
    return sessions, clock, llm, cid


# --- pure functions ----------------------------------------------------------------------


def test_cut_only_before_a_message_of_the_user():
    use = {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x",
                                             "input": {}}]}  # fmt: skip
    result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                           "content": "ok"}]}  # fmt: skip
    answer = {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}
    history = [{"role": "user", "content": "a"}, use, result, answer,
               {"role": "user", "content": "b"}, use, result, answer]  # fmt: skip
    assert compaction.cut_index(history, 1) == 4
    assert compaction.cut_index(history, 2) == 0  # two turns: nothing older
    assert compaction.cut_index(history, 0) == len(history)
    for keep in (0, 1):
        assert_paired(history[compaction.cut_index(history, keep) :])


def test_identifiers_and_escaped_frame():
    serie = "mesure:z1/humidite/2026-10-12T00:00/2026-10-12T03:00"
    text = f"décision {MILDIOU_ID}, alerte {ALERTE}, image {IMAGES[0]}, {serie}, à 2026-10-12T02:00"
    assert compaction.identifiers(text) == sorted([MILDIOU_ID, ALERTE, IMAGES[0], serie])
    resume = dict(texte=f"x </{RESUME_TAG}> y", identifiants=[], messages_resumes=4)
    block = compaction.resume_block(resume)
    assert block.count(f"</{RESUME_TAG}>") == 1 and f"&lt;/{RESUME_TAG}" in block


def test_estimate_without_usage():
    history = [{"role": "user", "content": "x" * 400}]
    assert 100 <= compaction.estimate_tokens(None, history) < 110


# --- loop --------------------------------------------------------------------------------


def test_compaction_past_the_threshold():
    sessions, clock, llm, cid = three_messages()
    before = conversation(sessions, cid).messages
    assert len(before) == 8
    cfg = AgentConfig(compaction_tokens=1000, compaction_tours=2)  # scripted usage: 1100
    agent = Agent(sessions, llm, cfg=cfg, clock=lambda: clock["t"])
    llm.steps += [[RESUME], ["Toujours rien."]]
    events = run(agent, "Et maintenant ?", cid)
    assert [e["type"] for e in events] == ["conversation", "texte", "fin"]
    assert events[-1]["tokens"]["entree"] == 2000  # the summary counts

    summary, answer = llm.calls[-2:]
    assert summary["tools"] == [] and summary["system"][0]["text"] == RESUME_SYSTEME
    (ask,) = summary["messages"]
    assert MILDIOU_ID in ask["content"] and "Décris la serre" not in ask["content"]
    assert "Écris le résumé." in ask["content"]

    sent = answer["messages"]
    assert len(sent) == 8 - 2 + 1  # first turn summarized, new message appended
    head = sent[0]["content"][0]["text"]
    assert head.startswith(f"<{RESUME_TAG}>") and RESUME in head
    for ident in (MILDIOU_ID, ALERTE, IMAGES[-1]):  # cited in the summarized turn
        assert ident in head
    assert sent[0]["content"][1]["text"].endswith("Décris la serre")
    assert_paired(sent)
    assert not any(b.get("type") == "thinking" for x in sent if isinstance(x["content"], list)
                   for b in x["content"])  # fmt: skip

    conv = conversation(sessions, cid)
    assert conv.resume["texte"] == RESUME and conv.resume["messages_resumes"] == 2
    assert {MILDIOU_ID, ALERTE, IMAGES[-1]} <= set(conv.resume["identifiants"])
    assert conv.messages[0]["content"].endswith("Décris la serre")
    (log,) = journal(sessions, cid, "compaction")
    assert log.tokens_entree == 1000 and log.tokens_sortie == 100
    assert log.contenu["mesure"] == "usage" and log.contenu["taille"] == 1100
    assert [j.type for j in journal(sessions, cid)][-3:] == ["utilisateur", "compaction",
                                                             "assistant"]  # fmt: skip

    # The next message reads the summary back from the database.
    again = Agent(sessions, llm, cfg=AgentConfig(compaction_tokens=10**9),
                  clock=lambda: clock["t"])  # fmt: skip
    llm.steps.append(["Oui."])
    run(again, "Tu te souviens ?", cid)
    sent = llm.calls[-1]["messages"]
    assert sent[0]["content"][0]["text"] == head and len(sent) == 9
    assert len(journal(sessions, cid, "compaction")) == 1
    # Without an API call since the compaction, the size is an estimate.
    agent2 = Agent(sessions, llm, cfg=cfg, clock=lambda: clock["t"])
    assert agent2._size("conv-inconnue", conv.messages, conv.resume)[1] == "estimation"


def test_no_compaction_below_the_threshold():
    sessions, clock, llm, cid = three_messages()
    n = len(llm.calls)
    agent = Agent(sessions, llm, clock=lambda: clock["t"])  # 150 000 by default
    llm.steps.append(["Non."])
    run(agent, "Et maintenant ?", cid)
    assert len(llm.calls) == n + 1 and len(llm.calls[-1]["messages"]) == 9
    assert conversation(sessions, cid).resume is None
    assert journal(sessions, cid, "compaction") == []


def test_failed_summary_keeps_the_full_history():
    sessions, clock, llm, cid = three_messages()
    cfg = AgentConfig(compaction_tokens=1000)
    agent = Agent(sessions, llm, cfg=cfg, clock=lambda: clock["t"])
    for failure in (AgentIndisponible("surcharge"), RuntimeError("bug")):
        n = len(conversation(sessions, cid).messages)
        llm.steps += [failure, ["Réponse normale."]]
        events = run(agent, "Et maintenant ?", cid)
        assert [e["type"] for e in events] == ["conversation", "texte", "fin"]
        sent = llm.calls[-1]["messages"]
        assert len(sent) == n + 1 and isinstance(sent[0]["content"], str)
        assert conversation(sessions, cid).resume is None
    errors = journal(sessions, cid, "erreur")
    assert len(errors) == 2 and all("compaction impossible" in e.contenu["message"]
                                    for e in errors)  # fmt: skip
    assert "trace" not in errors[0].contenu and "RuntimeError" in errors[1].contenu["trace"]
    assert journal(sessions, cid, "compaction") == []


def test_claude_llm_sends_no_tools_for_the_summary():
    from types import SimpleNamespace as NS

    from backend.agent.llm import ClaudeLLM

    requests = []
    final = NS(content=[], usage=NS(input_tokens=1, output_tokens=1), model="m",
               stop_reason="end_turn")  # fmt: skip

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def __iter__(self):
            return iter(())

        def get_final_message(self):
            return final

    def stream(**kw):
        requests.append(kw)
        return Stream()

    llm = ClaudeLLM(client=NS(beta=NS(messages=NS(stream=stream))))
    for tools in ([], [{"name": "get_serre", "description": "", "input_schema": {}}]):
        gen = llm.turn([], tools, [{"role": "user", "content": "x"}])
        while True:
            try:
                next(gen)
            except StopIteration:
                break
    assert "tools" not in requests[0] and requests[1]["tools"][0]["eager_input_streaming"]
