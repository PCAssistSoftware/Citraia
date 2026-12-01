"""Memory packs: the remembered facts as a small JSON file, to keep a copy or move them to another copy of the app.

A pack holds only each fact's text, whether it is pinned, and when it was first remembered. The embeddings are left
out because they only make sense to the model that made them; an import works them out again with the embedding
model set at the time. Every Citraia edition reads and writes this same format, so a pack can move between them::

    {"format": "citraia-memory-pack", "version": 1, "exported": "2026-11-29T17:00:00Z",
     "memories": [{"text": "The user lives in Norwich.", "pinned": true, "created": "2026-10-01T12:00:00Z"}]}

Python ideas used here:

* ``json`` for reading and writing, and plain dataclasses for what was read.
* ``datetime.fromisoformat`` reads the dates written by any edition (a trailing ``Z`` included).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from citraia.modules.memory.repository import Memory

FORMAT = "citraia-memory-pack"
# Packs exported before the app was renamed (from Lemon Rind) carry the old name, and are read the same way.
ACCEPTED_FORMATS = (FORMAT, "lemon-rind-memory-pack")
VERSION = 1
MAX_MEMORIES = 10_000


class PackError(ValueError):
    """A file that is not a memory pack this version can read; the message is fit to show the user."""


@dataclass(frozen=True, slots=True)
class PackEntry:
    text: str
    pinned: bool
    created: datetime | None


@dataclass(frozen=True, slots=True)
class ImportResult:
    added: int
    duplicates: int
    empty: int

    @property
    def summary(self) -> str:
        noun = "memory" if self.added == 1 else "memories"
        text = f"Imported {self.added} {noun}"
        if self.duplicates:
            text += f", skipped {self.duplicates} already remembered"
        if self.empty:
            text += f", ignored {self.empty} empty"
        return text + "."


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def write_pack(memories: Iterable[Memory], *, now: datetime | None = None) -> str:
    """The memories as pack JSON, oldest first."""
    entries = [
        {"text": m.content, "pinned": m.pinned, "created": _iso(m.created_at)}
        for m in sorted(memories, key=lambda m: m.created_at)
    ]
    pack = {
        "format": FORMAT,
        "version": VERSION,
        "exported": _iso(now or datetime.now(UTC)),
        "memories": entries,
    }
    return json.dumps(pack, indent=2, ensure_ascii=False)


def _date(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def read_pack(text: str) -> list[PackEntry]:
    """The entries of a pack, or ``PackError`` for anything else."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise PackError("That file is not a memory pack (it is not valid JSON).") from error
    if not isinstance(data, dict) or data.get("format") not in ACCEPTED_FORMATS:
        raise PackError("That file is not a Citraia memory pack.")
    version = data.get("version")
    if not isinstance(version, int) or version > VERSION:
        raise PackError("That memory pack was made by a newer version of Citraia.")
    items = data.get("memories")
    if not isinstance(items, list):
        raise PackError("That memory pack has no list of memories.")
    if len(items) > MAX_MEMORIES:
        raise PackError(f"That memory pack holds more than {MAX_MEMORIES:,} memories.")
    entries = []
    for item in items:
        if not isinstance(item, dict):
            continue
        fact = item.get("text")
        entries.append(
            PackEntry(
                text=fact if isinstance(fact, str) else "",
                pinned=item.get("pinned") is True,
                created=_date(item.get("created")),
            )
        )
    return entries
