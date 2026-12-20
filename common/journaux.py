"""Logging of the services (docs/18 A5), shared by the backend and the Pi.

`configurer()` replaces the `logging.basicConfig` of the entry points. The format comes from
`SERREIA_LOG_FORMAT` (or the `format` argument, which wins):

- `texte` (default): unchanged, `%(asctime)s %(levelname)s %(name)s %(message)s`;
- `json`: one JSON object per line and per event, for journald or a log collector:
  `ts` (ISO 8601 UTC), `niveau`, `logger`, `message`, `exception` (formatted traceback) when
  there is one, `request_id` while an HTTP request of the API is being served (set by the
  `RequestMetrics` middleware of `backend/api/sante.py` through `REQUEST_ID`).

Like `basicConfig`, nothing changes when the root logger already has handlers (tests). An
unknown format falls back to `texte` with a warning: the Pi must not stop for a log format.
`edge/` imports this module, never `backend/`.
"""

import json
import logging
import os
from contextvars import ContextVar
from datetime import UTC, datetime

ENV = "SERREIA_LOG_FORMAT"
FORMATS = ("texte", "json")
FORMAT_TEXTE = "%(asctime)s %(levelname)s %(name)s %(message)s"

# Identifier of the HTTP request being served (X-Request-ID), None outside a request.
REQUEST_ID: ContextVar[str | None] = ContextVar("serreia_request_id", default=None)


class FormatJson(logging.Formatter):
    """One line of JSON per record; non-ASCII characters kept as they are."""

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "niveau": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            out["exception"] = record.exc_text
        if record.stack_info:
            out["pile"] = self.formatStack(record.stack_info)
        if (rid := REQUEST_ID.get()) is not None:
            out["request_id"] = rid
        return json.dumps(out, ensure_ascii=False, default=str)


def format_of(valeur: str | None = None) -> str:
    """`texte` or `json` from a value (else `SERREIA_LOG_FORMAT`); "" or unset: `texte`."""
    v = (valeur if valeur is not None else os.environ.get(ENV, "")).strip().lower()
    return v or "texte"


def formatter(fmt: str, texte: str = FORMAT_TEXTE) -> logging.Formatter:
    return FormatJson() if fmt == "json" else logging.Formatter(texte)


def configurer(
    niveau: int = logging.INFO, format: str | None = None, texte: str = FORMAT_TEXTE
) -> str:
    """Root logger on stderr in the chosen format; returns the format applied. `texte`: the
    line format of the text mode (the one-shot tools keep theirs)."""
    fmt = format_of(format)
    inconnu = fmt not in FORMATS
    if inconnu:
        fmt = "texte"
    handler = logging.StreamHandler()
    handler.setFormatter(formatter(fmt, texte))
    logging.basicConfig(level=niveau, handlers=[handler])
    if inconnu:
        logging.getLogger(__name__).warning(
            "%s=%r inconnu (texte ou json) : journaux en texte", ENV, format_of(format)
        )
    return fmt
