"""Prompt packs: saved prompts as a small JSON file, to keep a copy or move them to another copy of the app.

Every Citraia edition reads and writes this same format, so a pack can move between them::

    {"format": "citraia-prompt-pack", "version": 1, "exported": "2026-12-15T17:00:00Z",
     "prompts": [{"name": "summarise", "description": "Summarise some text",
                  "text": "Summarise {{text}}", "send_now": false}]}

Python ideas used here: ``json`` for reading and writing, and plain dataclasses for what was read.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from citraia.prompts.repository import PromptError, PromptRepository, SavedPrompt

FORMAT = "citraia-prompt-pack"
VERSION = 1
MAX_PROMPTS = 2_000


class PackError(ValueError):
    """A file that is not a prompt pack this version can read; the message is fit to show the user."""


@dataclass(frozen=True, slots=True)
class PackEntry:
    name: str
    description: str
    text: str
    send_now: bool


@dataclass(frozen=True, slots=True)
class ImportResult:
    added: int
    duplicates: int
    invalid: int

    @property
    def summary(self) -> str:
        noun = "prompt" if self.added == 1 else "prompts"
        text = f"Imported {self.added} {noun}"
        if self.duplicates:
            text += f", skipped {self.duplicates} whose name is already used"
        if self.invalid:
            text += f", ignored {self.invalid} that could not be used"
        return text + "."


def write_pack(prompts: Iterable[SavedPrompt], *, now: datetime | None = None) -> str:
    """The prompts as pack JSON, by name."""
    moment = (now or datetime.now(UTC)).astimezone(UTC).isoformat().replace("+00:00", "Z")
    entries = [
        {"name": p.name, "description": p.description, "text": p.body, "send_now": p.send_now}
        for p in sorted(prompts, key=lambda p: p.name.lower())
    ]
    pack = {"format": FORMAT, "version": VERSION, "exported": moment, "prompts": entries}
    return json.dumps(pack, indent=2, ensure_ascii=False)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def read_pack(text: str) -> list[PackEntry]:
    """The entries of a pack, or ``PackError`` for anything else."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise PackError("That file is not a prompt pack (it is not valid JSON).") from error
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise PackError("That file is not a Citraia prompt pack.")
    version = data.get("version")
    if not isinstance(version, int) or version > VERSION:
        raise PackError("That prompt pack was made by a newer version of Citraia.")
    items = data.get("prompts")
    if not isinstance(items, list):
        raise PackError("That prompt pack has no list of prompts.")
    if len(items) > MAX_PROMPTS:
        raise PackError(f"That prompt pack holds more than {MAX_PROMPTS:,} prompts.")
    return [
        PackEntry(
            name=_text(item.get("name")),
            description=_text(item.get("description")),
            text=_text(item.get("text")),
            send_now=item.get("send_now") is True,
        )
        for item in items
        if isinstance(item, dict)
    ]


def import_pack(repo: PromptRepository, text: str) -> ImportResult:
    """Add the pack's prompts; a name that is already used (or cannot be used) is skipped, never overwritten."""
    added = duplicates = invalid = 0
    for entry in read_pack(text):
        if repo.find(entry.name) is not None:
            duplicates += 1
            continue
        try:
            repo.add(entry.name, entry.text, description=entry.description, send_now=entry.send_now)
        except PromptError:
            invalid += 1
        else:
            added += 1
    return ImportResult(added, duplicates, invalid)
