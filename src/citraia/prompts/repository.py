"""Storing saved prompts (reusable messages, shared by every chat) in SQLite.

A saved prompt has a name (which is also its slash word, ``/summarise``), a short description, the text, and a switch
for sending it at once instead of putting it in the message box for checking first.

Python ideas used here:

* The same repository pattern as the chat and memory repositories: plain methods around SQL, parameters only.
* ``sqlite3.IntegrityError`` is how the database reports a name that is already taken (the column is ``UNIQUE``
  and case-insensitive), turned into a message fit to show.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime

from citraia.prompts.starters import STARTERS
from citraia.storage import Database

NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
STARTERS_FLAG = "saved-prompt-starters-added"


class PromptError(ValueError):
    """A prompt that cannot be saved; the message is fit to show the user."""


@dataclass(frozen=True, slots=True)
class SavedPrompt:
    id: str
    name: str
    description: str
    body: str
    send_now: bool
    created_at: datetime


def now_utc() -> datetime:
    return datetime.now(UTC)


_SELECT = "SELECT id, name, description, body, send_now, created_at FROM saved_prompts"


def _from_row(row: sqlite3.Row) -> SavedPrompt:
    return SavedPrompt(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        body=row["body"],
        send_now=bool(row["send_now"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class PromptRepository:
    def __init__(
        self,
        db: Database,
        *,
        reserved: Collection[str] = (),
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._db = db
        self._reserved = {
            name.lower() for name in reserved
        }  # the app's own commands: a saved prompt may not use them
        self._clock = clock

    # --- checking ----------------------------------------------------------------------------------------------

    def clean_name(self, name: str) -> str:
        """The name without a leading slash or spaces, or ``PromptError`` if it cannot be used."""
        name = name.strip().removeprefix("/").strip()
        if not NAME_PATTERN.match(name):
            raise PromptError(
                "A name starts with a letter and uses only letters, numbers, - and _ (up to 32 characters)."
            )
        if name.lower() in self._reserved:
            raise PromptError(f"/{name} is one of the app's own commands. Choose another name.")
        return name

    # --- reading -----------------------------------------------------------------------------------------------

    def get(self, prompt_id: str) -> SavedPrompt | None:
        row = self._db.conn.execute(f"{_SELECT} WHERE id = ?", (prompt_id,)).fetchone()
        return _from_row(row) if row else None

    def find(self, name: str) -> SavedPrompt | None:
        row = self._db.conn.execute(
            f"{_SELECT} WHERE name = ?", (name.strip().lstrip("/"),)
        ).fetchone()
        return _from_row(row) if row else None

    def list_all(self) -> list[SavedPrompt]:
        rows = self._db.conn.execute(f"{_SELECT} ORDER BY name COLLATE NOCASE")
        return [_from_row(row) for row in rows]

    # --- changing ----------------------------------------------------------------------------------------------

    def add(
        self,
        name: str,
        body: str,
        *,
        description: str = "",
        send_now: bool = False,
        created_at: datetime | None = None,
    ) -> SavedPrompt:
        name = self.clean_name(name)
        body = body.strip()
        if not body:
            raise PromptError("A prompt needs some text.")
        prompt_id = str(uuid.uuid4())
        created = (created_at or self._clock()).isoformat()
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "INSERT INTO saved_prompts (id, name, description, body, send_now, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (prompt_id, name, description.strip(), body, int(send_now), created),
                )
        except sqlite3.IntegrityError as error:
            raise PromptError(f"A prompt named /{name} already exists.") from error
        saved = self.get(prompt_id)
        assert saved is not None
        return saved

    def update(
        self, prompt_id: str, name: str, body: str, *, description: str = "", send_now: bool = False
    ) -> SavedPrompt:
        name = self.clean_name(name)
        body = body.strip()
        if not body:
            raise PromptError("A prompt needs some text.")
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE saved_prompts SET name = ?, description = ?, body = ?, send_now = ? WHERE id = ?",
                    (name, description.strip(), body, int(send_now), prompt_id),
                )
        except sqlite3.IntegrityError as error:
            raise PromptError(f"A prompt named /{name} already exists.") from error
        saved = self.get(prompt_id)
        if saved is None:
            raise PromptError("That prompt no longer exists.")
        return saved

    def delete(self, prompt_id: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM saved_prompts WHERE id = ?", (prompt_id,))

    # --- the starter prompts -----------------------------------------------------------------------------------

    def add_starters(self) -> int:
        """Add each starter prompt whose name is free (the button that brings back deleted ones). Returns how many."""
        added = 0
        for starter in STARTERS:
            if self.find(starter.name) is None and starter.name.lower() not in self._reserved:
                self.add(starter.name, starter.body, description=starter.description)
                added += 1
        return added

    def seed_starters_once(self) -> int:
        """Put the starters in the first time only, so a prompt the user deletes stays deleted."""
        with self._db.transaction() as conn:
            done = conn.execute(
                "SELECT 1 FROM app_flags WHERE name = ?", (STARTERS_FLAG,)
            ).fetchone()
            if done:
                return 0
            conn.execute("INSERT INTO app_flags (name) VALUES (?)", (STARTERS_FLAG,))
        return self.add_starters()
