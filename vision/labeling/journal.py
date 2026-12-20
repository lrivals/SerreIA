"""Journal of the greenhouse labeling loop (docs/18 V11): one JSON event per line.

    {"date": "...", "evenement": "selection", "image_id": "...", "camera": "...", "ts": "...",
     "priorite": 0.45, "raisons": [...], "taches": "taches_<date>.json"}
    {"date": "...", "evenement": "annotation", "image_id": "...", "split": "test",
     "groupe": "<camera>/<day>", "boites": 3, "crops": 2, "empreinte": "<sha1>", ...}
    {"date": "...", "evenement": "annulee", "image_id": "...", ...}

Append-only: what was selected and annotated, when, from which tasks or export file. The
split of an image (and of its camera/day group) is read back from it, so it never changes.
"""

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def append(path: Path, events: Iterable[dict], now: datetime | None = None) -> int:
    """Appends the events, each stamped with `date`; returns their number."""
    date = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    lines = [json.dumps({"date": date, **e}, ensure_ascii=False) + "\n" for e in events]
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.writelines(lines)
    return len(lines)


def image_ids(events: Iterable[dict], evenement: str) -> set[str]:
    return {e["image_id"] for e in events if e.get("evenement") == evenement}


def last_by_image(events: Iterable[dict], evenement: str) -> dict[str, dict]:
    """Latest event of a kind per image."""
    return {e["image_id"]: e for e in events if e.get("evenement") == evenement}
