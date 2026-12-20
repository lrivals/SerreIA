"""LLM behind the agent: Claude through the Anthropic API, or a scripted fake for the tests.

`turn()` is a generator: it yields the text deltas while the answer streams, and returns a
`Turn` (content blocks as dicts, stop reason, usage). `agent_loop` does
`turn = yield from llm.turn(...)`. The content is kept as returned (thinking blocks
included) and sent back unchanged at the next call.

Any failure of the API (no key, network, quota, overload) raises `AgentIndisponible`: the
greenhouse does not depend on it (docs/11 §1), only the Agent tab is degraded.

The identifier of every API request (`request-id` header, `req_…`, what the support of
Anthropic asks for) goes with the `Turn`, or with the `AgentIndisponible` of an API error,
into `agent_journal.request_id` (docs/18 A5); None with the fakes of the tests.
"""

from collections.abc import Generator, Iterable
from dataclasses import dataclass, field

from .config import AgentConfig


class AgentIndisponible(RuntimeError):
    """The LLM cannot be reached; nothing else is affected. `request_id`: of the request the
    API refused, when it answered."""

    def __init__(self, message: str, request_id: str | None = None):
        super().__init__(message)
        self.request_id = request_id


@dataclass
class Turn:
    content: list[dict]
    stop_reason: str
    usage: dict = field(default_factory=dict)  # input/output/cache_read/cache_creation
    modele: str = ""
    illisibles: frozenset[str] = frozenset()  # tool_use ids whose input was not JSON
    request_id: str | None = None  # of the API request (`req_…`), None for a fake

    @property
    def tool_uses(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")


TurnGen = Generator[str, None, Turn]


def request_id(*sources) -> str | None:
    """First identifier of API request found: `_request_id` of a response of the SDK,
    `request_id` of a stream (its `request-id` header) or of an `APIStatusError`."""
    for src in sources:
        for attr in ("_request_id", "request_id"):
            try:
                rid = getattr(src, attr, None)
            except Exception:  # a stream without response yet
                rid = None
            if isinstance(rid, str) and rid:
                return rid
    return None


def _usage(u) -> dict:
    return dict(
        input_tokens=getattr(u, "input_tokens", 0) or 0,
        output_tokens=getattr(u, "output_tokens", 0) or 0,
        cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
    )


class ClaudeLLM:
    """Claude with streaming, the prompt cache (system prompt and conversation) and the
    server-side fallback when a safety classifier declines. Thinking stays adaptive (the
    default of the current models), its depth set by `effort`."""

    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, cfg: AgentConfig | None = None, client=None):
        import anthropic  # optional dependency (extra `backend`)

        self.anthropic = anthropic
        self.cfg = cfg or AgentConfig()
        self.client = client or anthropic.Anthropic()

    @property
    def modele(self) -> str:
        return self.cfg.modele

    def turn(self, system: list[dict], tools: list[dict], messages: list[dict]) -> TurnGen:
        a = self.anthropic
        kwargs = dict(
            model=self.cfg.modele,
            max_tokens=self.cfg.max_tokens,
            system=system,
            messages=messages,
            output_config={"effort": self.cfg.effort},
            cache_control={"type": "ephemeral"},  # also caches the conversation so far
        )
        if tools:  # none for the summary of a compaction (docs/18 G2)
            # Large inputs stream as generated; the arguments are validated by Tools.run.
            kwargs["tools"] = [dict(t, eager_input_streaming=True) for t in tools]
        if self.cfg.fallbacks:
            kwargs.update(betas=[self.FALLBACK_BETA], fallbacks="default")
        stream = None
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                for event in stream:
                    if event.type == "text":
                        yield event.text
                final = stream.get_final_message()
        except ValueError as e:  # tool input that is not JSON at all
            return self._unreadable(stream, e)
        except a.AuthenticationError as e:
            raise AgentIndisponible(f"clé API refusée ({e.status_code})", request_id(e)) from e
        except a.RateLimitError as e:
            raise AgentIndisponible(
                "quota de l'API atteint, réessayer plus tard", request_id(e)
            ) from e
        except a.APIStatusError as e:
            raise AgentIndisponible(f"erreur de l'API ({e.status_code})", request_id(e)) from e
        except a.APIConnectionError as e:
            raise AgentIndisponible("API injoignable (réseau)") from e
        except (a.AnthropicError, TypeError) as e:  # TypeError: no credentials found
            raise AgentIndisponible(str(e).splitlines()[0]) from e
        content = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
        return Turn(content, final.stop_reason or "end_turn", _usage(final.usage), final.model,
                    request_id=request_id(final, stream))  # fmt: skip

    @staticmethod
    def _unreadable(stream, error: ValueError) -> Turn:
        """What was received before an unreadable tool input. Its text is already on the
        screen, so the turn is not asked again (docs/18 G1): the call goes back to the model
        with an error result, without its input."""
        try:
            snapshot = stream.current_message_snapshot
        except (AttributeError, AssertionError):  # nothing received yet
            snapshot = None
        content = [
            b.model_dump(mode="json", exclude_none=True, warnings=False)
            for b in getattr(snapshot, "content", None) or []
        ]
        if not content or content[-1].get("type") != "tool_use":
            raise AgentIndisponible("réponse du modèle illisible") from error
        content[-1]["input"] = {}
        bad = frozenset({content[-1]["id"]})
        return Turn(content, "tool_use", _usage(snapshot.usage), snapshot.model, bad,
                    request_id(stream))  # fmt: skip


class ScriptedLLM:
    """Fake LLM (CI, docs/16 §4 "client LLM factice"): plays scripted turns in order.

    Each step is a list of blocks: `"text"` (a str) or `("tool", name, input)`; a step with
    a tool call ends with `tool_use`, the others with `end_turn`. A step can also be an
    exception instance, raised to simulate an unavailable API. `calls` keeps what the agent
    sent (system, tools, messages) for the assertions.
    """

    modele = "scripted"

    def __init__(self, steps: Iterable):
        self.steps = list(steps)
        self.calls: list[dict] = []

    def turn(self, system: list[dict], tools: list[dict], messages: list[dict]) -> TurnGen:
        import copy

        self.calls.append(dict(system=system, tools=tools, messages=copy.deepcopy(messages)))
        if not self.steps:
            raise AgentIndisponible("script épuisé")
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        content, n = [], len(self.calls)
        for i, block in enumerate(step if isinstance(step, list) else [step]):
            if isinstance(block, str):
                yield block
                content.append({"type": "text", "text": block})
            else:
                _, name, args = block
                content.append({"type": "tool_use", "id": f"toolu_{n:02d}_{i}", "name": name,
                                "input": args})  # fmt: skip
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        usage = dict(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0,
                     cache_creation_input_tokens=0)  # fmt: skip
        return Turn(content, stop, usage, self.modele)
