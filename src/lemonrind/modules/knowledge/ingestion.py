"""Ingestion: turning a file, folder, web page or pasted text into searchable chunks.

The pipeline is the same for every kind of source: **get the text, chunk it, embed the chunks, save them**.
Only the first step differs. ``_ingest`` is that shared pipeline; the ``add_*`` methods each supply their own
way of getting the text.

The source is registered first, in the ``ingesting`` state, so a screen that lists sources shows it at once,
and it ends as ``ready`` or ``failed`` with a readable reason. Nothing is raised to the caller for ordinary
failures (an unreadable file, no embedding model, a dead web address): those are recorded on the source,
which is what the person looking at the screen needs to see.

A **folder is one source**, however many files it holds, so it appears as one entry and is deleted in one
action. Each file in it is read in its own ``try``, so one corrupt PDF does not sink the other forty-nine.

Python ideas used here:

* ``asyncio.to_thread`` for the blocking work of reading and parsing files (PDF parsing can take seconds and
  would freeze every other tab if run on the main thread).
* Passing a *function* as an argument (``get_text``) to share one pipeline between four sources.
* ``Path.rglob`` for walking a folder tree.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx2 as httpx

from lemonrind.config import Settings
from lemonrind.embeddings import Embedder
from lemonrind.lemonade.client import LemonadeClient, LemonadeError
from lemonrind.modules.knowledge.chunker import chunk_text
from lemonrind.modules.knowledge.extract import ExtractionError, extract_text, is_supported
from lemonrind.modules.knowledge.pictures import (
    PictureError,
    PictureModelError,
    describe_picture,
    is_picture,
    loaded_vision_model,
    shrink_picture,
)
from lemonrind.modules.knowledge.repository import (
    KnowledgeRepository,
    ModelMismatchError,
    Source,
    SourceType,
    mismatch_message,
)
from lemonrind.modules.knowledge.summaries import (
    MAX_WORDS,
    SummaryModelError,
    loaded_chat_model,
    searchable_text,
    write_summary,
)
from lemonrind.modules.knowledge.webpage import WebPageError, fetch_page_text

logger = logging.getLogger(__name__)

MAX_FOLDER_FILES = 1000  # a sane outer bound against pointing at a huge folder by accident


def fingerprint(path: Path) -> str:
    """A hash of a file's contents: a changed file gets a different one, whatever its date says."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def folder_files(folder: Path) -> dict[str, Path]:
    """The readable files of a folder (subfolders included) by their path inside it, e.g. ``notes/peas.md``."""
    return {
        p.relative_to(folder).as_posix(): p
        for p in sorted(folder.rglob("*"))
        if p.is_file() and (is_supported(p) or is_picture(p))
    }


@dataclass(frozen=True, slots=True)
class FolderChanges:
    """What checking a folder again found and did."""

    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0
    unreadable: int = 0

    @property
    def summary(self) -> str:
        if not (self.added or self.changed or self.removed):
            return (
                f"No changes ({self.unchanged} file{'s' if self.unchanged != 1 else ''} checked)."
            )
        parts = [
            f"{self.added} new",
            f"{self.changed} changed",
            f"{self.removed} removed",
            f"{self.unchanged} unchanged",
        ]
        if self.unreadable:
            parts.append(f"{self.unreadable} could not be read")
        return ", ".join(parts) + "."


class KnowledgeIngestor:
    def __init__(
        self,
        settings: Settings,
        repo: KnowledgeRepository,
        embedder: Embedder,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: LemonadeClient | None = None,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._embedder = embedder
        self._client = (
            client  # reads pictures; without one, a picture is refused with a clear message
        )
        self._transport = transport  # only tests pass one
        self._background: set[asyncio.Task] = (
            set()
        )  # summaries being written (kept so they are not garbage-collected)
        self.summarising: set[str] = set()  # source ids whose summaries are being written now
        self.checking: set[str] = set()  # folder source ids being checked for changes now

    # --- the four kinds of source ---------------------------------------------------------------------

    async def add_file(self, kb_id: str, path: Path) -> Source:
        if is_picture(path):
            return await self._add_picture(kb_id, path)
        return await self._ingest(
            kb_id,
            "file",
            str(path),
            path.name,
            lambda: asyncio.to_thread(extract_text, path),
            file=path,
        )

    async def add_website(self, kb_id: str, url: str) -> Source:
        async def get_text() -> str:
            title, text = await fetch_page_text(url, transport=self._transport)
            return f"{title}\n\n{text}" if title else text

        return await self._ingest(kb_id, "website", url.strip(), url.strip(), get_text)

    async def add_text(self, kb_id: str, name: str, text: str) -> Source:
        async def get_text() -> str:
            return text

        return await self._ingest(kb_id, "text", None, name.strip() or "Pasted text", get_text)

    async def add_folder(self, kb_id: str, folder: Path) -> Source:
        source = self._repo.create_source(kb_id, "folder", str(folder), folder.name or str(folder))
        try:
            files = folder_files(folder)
            if not files:
                raise ExtractionError("No supported files were found in this folder.")
            if len(files) > MAX_FOLDER_FILES:
                raise ExtractionError(
                    f"The folder has {len(files):,} supported files; the limit is {MAX_FOLDER_FILES:,}."
                )
            total, picture_problem, skipped_pictures = 0, None, 0
            for label, file in files.items():
                saved, problem = await self._read_folder_file(
                    kb_id, source.id, label, file, total, picture_problem
                )
                total += saved
                if problem is not None:
                    picture_problem = problem  # every other picture would fail the same way
                    skipped_pictures += 1
            if total == 0:
                raise ExtractionError(
                    picture_problem or "None of the files in this folder could be read."
                )
            note = None
            if skipped_pictures:
                note = f"{skipped_pictures} picture{'s' if skipped_pictures != 1 else ''} not read: {picture_problem}"
            self._repo.mark_ready(source.id, total, note)
            self._summarise_later(kb_id, source.id)
        except (ExtractionError, LemonadeError, ModelMismatchError) as error:
            self._repo.mark_failed(source.id, str(error))
        except Exception as error:  # a bug or an unexpected failure: still leave an honest record
            logger.exception("Folder ingestion failed")
            self._repo.mark_failed(source.id, f"{type(error).__name__}: {error}")
        return self._repo.get_source(source.id) or source

    async def _read_folder_file(
        self,
        kb_id: str,
        source_id: str,
        label: str,
        file: Path,
        first_index: int,
        picture_problem: str | None,
    ) -> tuple[int, str | None]:
        """Read one file of a folder into chunks and note its hash. Returns the chunks saved, and why a picture could
        not be read (``picture_problem`` given means pictures are already known to fail, so it is not tried).
        An unreadable file is skipped (0 chunks): one bad PDF does not sink the folder."""
        if is_picture(file):
            if picture_problem is not None:
                return 0, picture_problem
            try:
                text = await self._picture_text(file)
            except PictureModelError as error:
                return 0, str(error)
            except PictureError:
                return 0, None
        else:
            try:
                text = await asyncio.to_thread(extract_text, file)
            except ExtractionError:
                return 0, None
        saved = await self._save_chunks(kb_id, source_id, text, first_index, label)
        if saved:
            self._repo.record_document(source_id, label, await asyncio.to_thread(fingerprint, file))
        return saved, None

    # --- checking a folder again --------------------------------------------------------------------------

    async def check_folder(self, kb_id: str, source_id: str) -> FolderChanges:
        """Bring a folder source up to date: read new and changed files, drop deleted ones, keep the rest.

        Files are compared by a hash of their contents. A folder added before hashes were kept has none, so its first
        check reads every file again. Raises ``ExtractionError`` if the folder is no longer there.
        """
        source = self._repo.get_source(source_id)
        if source is None or source.source_type != "folder" or not source.reference:
            raise ExtractionError("That is not a folder source.")
        folder = Path(source.reference)
        if not folder.is_dir():
            raise ExtractionError(f"The folder {folder} is no longer there.")
        self.checking.add(source_id)
        try:
            files = folder_files(folder)
            if len(files) > MAX_FOLDER_FILES:
                raise ExtractionError(
                    f"The folder has {len(files):,} supported files; the limit is {MAX_FOLDER_FILES:,}."
                )
            stored = {
                document.label: document.fingerprint for document in self._repo.documents(source_id)
            }
            added = changed = unchanged = unreadable = 0
            picture_problem: str | None = None
            for label, file in files.items():
                digest = await asyncio.to_thread(fingerprint, file)
                if stored.get(label) == digest:
                    unchanged += 1
                    continue
                if label in stored:
                    changed += 1
                    self._repo.remove_document(source_id, label)
                else:
                    added += 1
                saved, problem = await self._read_folder_file(
                    kb_id,
                    source_id,
                    label,
                    file,
                    self._repo.next_chunk_index(source_id),
                    picture_problem,
                )
                picture_problem = problem or picture_problem
                if not saved:
                    unreadable += 1
            removed = 0
            for label in stored.keys() - files.keys():
                self._repo.remove_document(source_id, label)
                removed += 1
            note = f"Some pictures were not read: {picture_problem}" if picture_problem else None
            self._repo.mark_ready(source_id, self._repo.count_chunks(source_id), note)
        finally:
            self.checking.discard(source_id)
        self._summarise_later(kb_id, source_id)
        return FolderChanges(added, changed, removed, unchanged, unreadable)

    # --- summaries (see summaries.py) -------------------------------------------------------------------

    def _summarise_later(self, kb_id: str, source_id: str) -> None:
        """Write the missing summaries of a source in the background, if summaries are switched on."""
        if not self._settings.modules.knowledge.summarise or self._client is None:
            return
        task = asyncio.create_task(self.summarise_source(kb_id, source_id))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def wait_for_background(self) -> None:
        """Wait until summaries being written in the background are done (for tests, and a tidy shutdown)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    def pending_summaries(self, source_id: str) -> list[str]:
        """The documents of a source that still need a summary (pictures never do: their text is a description)."""
        source = self._repo.get_source(source_id)
        if source is None or source.status != "ready" or source.picture_text is not None:
            return []
        return [
            document.label
            for document in self._repo.documents(source_id)
            if document.summary is None
            and not (document.label and is_picture(Path(document.label)))
        ]

    async def summarise_source(self, kb_id: str, source_id: str) -> int:
        """Write a summary of each document of a source that has none, with a chat model that is already loaded.

        Returns how many were written. If none can be written now (no chat model loaded, say), the source keeps a note
        saying why, which the Summarise button clears by trying again.
        """
        if source_id in self.summarising or self._client is None:
            return 0
        self.summarising.add(source_id)
        written = 0
        try:
            pending = self.pending_summaries(source_id)
            if not pending:
                return 0
            source = self._repo.get_source(source_id)
            model = await loaded_chat_model(self._client)
            embedding_model = await self._embedder.model_name()
            for label in pending:
                text, cut = self._repo.document_text(source_id, label, MAX_WORDS)
                if not text.strip():
                    continue
                name = label or (source.display_name if source else "document")
                summary = await write_summary(self._client, model, name, text, cut)
                if not summary:
                    continue
                searchable = searchable_text(name, summary)
                [vector] = await self._embedder.embed_many([searchable])
                self._repo.set_summary(
                    kb_id, source_id, label, summary, searchable, vector, model=embedding_model
                )
                written += 1
            self._repo.set_summary_note(source_id, None)
        except SummaryModelError as error:
            self._repo.set_summary_note(source_id, str(error))
        except (LemonadeError, ModelMismatchError) as error:
            self._repo.set_summary_note(source_id, f"Summaries stopped: {error}")
        except (
            Exception
        ) as error:  # a bug: say so on the source rather than lose it in a background task
            logger.exception("Writing summaries failed")
            self._repo.set_summary_note(
                source_id, f"Summaries stopped: {type(error).__name__}: {error}"
            )
        finally:
            self.summarising.discard(source_id)
        return written

    # --- pictures ---------------------------------------------------------------------------------------

    async def _picture_text(self, path: Path) -> str:
        """What the loaded vision model says about a picture inside a folder. ``PictureModelError`` if no model can."""
        if self._client is None:
            raise PictureModelError("Pictures cannot be read here: no Lemonade connection.")
        await loaded_vision_model(
            self._client
        )  # raises PictureModelError when the loaded model cannot see
        image = await shrink_picture(path)
        text, _model = await describe_picture(self._client, image, path.name)
        return text

    async def _add_picture(self, kb_id: str, path: Path) -> Source:
        source = self._repo.create_source(kb_id, "file", str(path), path.name)
        return await self._read_picture(kb_id, source, path)

    async def reread_picture(self, kb_id: str, source_id: str) -> Source | None:
        """Read a picture source again with the model that is loaded now (its first reading was poor, say).

        Uses the shrunk copy kept in the knowledge base, so it works even after the original file has gone.
        """
        source = self._repo.get_source(source_id)
        if source is None or source.reference is None or not is_picture(Path(source.reference)):
            return None
        self._repo.begin_rereading(source_id)
        return await self._read_picture(kb_id, source, None)

    async def _read_picture(self, kb_id: str, source: Source, path: Path | None) -> Source:
        """Describe the picture, keep the description on the source, then chunk and embed it like any text."""
        try:
            if self._client is None:
                raise PictureError("Pictures cannot be read here: no Lemonade connection.")
            image = (
                await shrink_picture(path)
                if path is not None
                else self._repo.picture_image(source.id)
            )
            if image is None:
                raise PictureError(
                    "The picture is no longer kept here to read again. Add it again."
                )
            if path is not None:
                # kept before reading, so "Read again" works even if this first reading fails (the loaded model
                # cannot see pictures, say, and the person loads one that can)
                self._repo.set_picture(source.id, None, image)
            text, _model = await describe_picture(self._client, image, source.display_name)
            self._repo.set_picture(source.id, text)
            count = await self._save_chunks(kb_id, source.id, text, 0)
            if count == 0:
                raise PictureError("The description had no text.")
            self._repo.mark_ready(source.id, count)
        except (PictureError, ExtractionError, LemonadeError, ModelMismatchError) as error:
            self._repo.mark_failed(source.id, str(error))
        except Exception as error:
            logger.exception("Picture ingestion failed")
            self._repo.mark_failed(source.id, f"{type(error).__name__}: {error}")
        return self._repo.get_source(source.id) or source

    # --- the shared pipeline ---------------------------------------------------------------------------

    async def _ingest(
        self,
        kb_id: str,
        source_type: SourceType,
        reference: str | None,
        display_name: str,
        get_text: Callable[[], Awaitable[str]],
        *,
        file: Path | None = None,
    ) -> Source:
        source = self._repo.create_source(kb_id, source_type, reference, display_name)
        try:
            text = await get_text()
            count = await self._save_chunks(kb_id, source.id, text, 0)
            if count == 0:
                raise ExtractionError("The source had no readable text.")
            self._repo.mark_ready(source.id, count)
            digest = await asyncio.to_thread(fingerprint, file) if file is not None else ""
            self._repo.record_document(source.id, "", digest)
            self._summarise_later(kb_id, source.id)
        except (ExtractionError, WebPageError, LemonadeError, ModelMismatchError) as error:
            self._repo.mark_failed(source.id, str(error))
        except Exception as error:
            logger.exception("Ingestion failed")
            self._repo.mark_failed(source.id, f"{type(error).__name__}: {error}")
        return self._repo.get_source(source.id) or source

    async def _save_chunks(
        self, kb_id: str, source_id: str, text: str, first_index: int, label: str = ""
    ) -> int:
        """Chunk, embed (in batches) and store ``text``. Returns how many chunks were saved."""
        config = self._settings.modules.knowledge
        chunks = chunk_text(text, config.chunk_words, config.chunk_overlap)
        if not chunks:
            return 0
        model = await self._embedder.model_name()
        kb = self._repo.get_kb(kb_id)
        if kb is not None and kb.embedding_model and kb.embedding_model != model:
            # Refuse before spending time embedding: mixing models in one knowledge base would ruin its search.
            raise ModelMismatchError(mismatch_message(kb, model))
        vectors = await self._embedder.embed_many(chunks)
        self._repo.add_chunks(kb_id, source_id, first_index, chunks, vectors, label, model=model)
        return len(chunks)
