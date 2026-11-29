"""Knowledge bases: checking a folder again for changes, and summaries written by a loaded chat model."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from lemonrind.config import Settings
from lemonrind.embeddings import Embedder
from lemonrind.lemonade import Finished, TextDelta
from lemonrind.lemonade.events import RequestStats
from lemonrind.lemonade.models import Health, LoadedModel, ModelInfo
from lemonrind.modules.knowledge import KnowledgeIngestor, KnowledgeRepository
from lemonrind.modules.knowledge.extract import ExtractionError
from tests.test_memory import FakeMemoryClient


class SummaryClient(FakeMemoryClient):
    """A Lemonade with an embedding model and a chat model that may or may not be loaded."""

    def __init__(self, *, loaded: bool = True) -> None:
        super().__init__()
        self.loaded = loaded
        self.requests: list[list[dict]] = []

    async def health(self) -> Health:
        loaded = [LoadedModel(model_name="Fake-Chat")] if self.loaded else []
        return Health(status="ok", all_models_loaded=loaded)

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return [
            ModelInfo(id="Fake-Chat", labels=["chat"], downloaded=True),
            ModelInfo(id="embed", labels=["embeddings"], downloaded=True),
        ]

    async def stream_chat(self, messages, model, **kwargs) -> AsyncIterator:
        assert model == "Fake-Chat"  # only the loaded model is used, never another
        self.requests.append(list(messages))
        name = messages[1]["content"].splitlines()[0]
        yield TextDelta(f"A short summary of {name.removeprefix('Document: ')}.")
        yield Finished(RequestStats(prompt_tokens=10, input_tokens=10, output_tokens=5), "stop")


def world(tmp_path: Path, client: SummaryClient, *, summarise: bool = True):
    settings = Settings()
    settings.modules.knowledge.summarise = summarise
    repo = KnowledgeRepository(tmp_path / "knowledge")
    embedder = Embedder(settings, client)  # type: ignore[arg-type]
    ingestor = KnowledgeIngestor(settings, repo, embedder, client=client)  # type: ignore[arg-type]
    return repo, ingestor, repo.create_kb("Garden")


async def test_a_summary_is_written_in_the_background_and_searched_like_a_chunk(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client)

    source = await ingestor.add_text(
        kb.id, "Peas", "Sow peas in March. They like cool weather. " * 20
    )
    await ingestor.wait_for_background()

    [document] = repo.documents(source.id)
    assert document.summary == "A short summary of Peas."
    texts = [chunk.content for chunk, _ in repo.searchable_chunks(kb.id)]
    assert "Summary of Peas: A short summary of Peas." in texts
    assert repo.count_chunks(source.id) == repo.get_source(source.id).chunk_count  # type: ignore[union-attr]
    assert "Sow peas in March" in client.requests[0][1]["content"]


async def test_with_no_chat_model_loaded_summaries_wait_and_the_button_writes_them_later(
    tmp_path: Path,
):
    client = SummaryClient(loaded=False)
    repo, ingestor, kb = world(tmp_path, client)

    source = await ingestor.add_text(kb.id, "Beans", "Runner beans need tall canes.")
    await ingestor.wait_for_background()

    waiting = repo.get_source(source.id)
    assert waiting is not None and "no chat model is loaded" in (waiting.summary_note or "")
    assert ingestor.pending_summaries(source.id) == [""]
    assert client.requests == []  # nothing was loaded to write it

    client.loaded = True  # the person loads a model, then presses Summarise
    assert await ingestor.summarise_source(kb.id, source.id) == 1
    done = repo.get_source(source.id)
    assert done is not None and done.summary_note is None
    assert ingestor.pending_summaries(source.id) == []


async def test_summaries_can_be_switched_off(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client, summarise=False)

    source = await ingestor.add_text(kb.id, "Beans", "Runner beans need tall canes.")
    await ingestor.wait_for_background()

    assert client.requests == []
    assert ingestor.pending_summaries(source.id) == [""]  # still possible by hand


def make_folder(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


async def test_checking_a_folder_reads_new_and_changed_files_and_drops_deleted_ones(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client)
    folder = make_folder(
        tmp_path / "notes",
        {
            "peas.txt": "Sow peas in March.",
            "beans.txt": "Beans need canes.",
            "sub/kale.txt": "Kale is hardy.",
        },
    )
    source = await ingestor.add_folder(kb.id, folder)
    await ingestor.wait_for_background()
    assert {d.label for d in repo.documents(source.id)} == {"peas.txt", "beans.txt", "sub/kale.txt"}
    assert all(d.summary for d in repo.documents(source.id))

    unchanged = await ingestor.check_folder(kb.id, source.id)
    assert (unchanged.added, unchanged.changed, unchanged.removed, unchanged.unchanged) == (
        0,
        0,
        0,
        3,
    )
    assert unchanged.summary == "No changes (3 files checked)."

    (folder / "peas.txt").write_text("Sow peas in April this year.", encoding="utf-8")
    (folder / "beans.txt").unlink()
    (folder / "leeks.txt").write_text("Leeks go in in June.", encoding="utf-8")
    changes = await ingestor.check_folder(kb.id, source.id)
    await ingestor.wait_for_background()

    assert (changes.added, changes.changed, changes.removed, changes.unchanged) == (1, 1, 1, 1)
    assert changes.summary == "1 new, 1 changed, 1 removed, 1 unchanged."
    texts = [chunk.content for chunk, _ in repo.searchable_chunks(kb.id)]
    assert any("April" in t for t in texts) and not any("March" in t for t in texts)
    assert not any("canes" in t for t in texts)  # the deleted file's chunks and summary are gone
    assert any("Leeks go in" in t for t in texts)
    documents = {d.label: d for d in repo.documents(source.id)}
    assert set(documents) == {"peas.txt", "sub/kale.txt", "leeks.txt"}
    assert all(
        d.summary for d in documents.values()
    )  # the changed and new files were summarised again
    after = repo.get_source(source.id)
    assert after is not None and after.chunk_count == repo.count_chunks(source.id) == 3


async def test_a_folder_added_before_hashes_were_kept_is_read_again_once(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client, summarise=False)
    folder = make_folder(tmp_path / "notes", {"peas.txt": "Sow peas in March."})
    source = await ingestor.add_folder(kb.id, folder)
    file = repo._file(kb.id)  # stand in for an older knowledge base: no document records
    with file.db.transaction() as conn:
        conn.execute("DELETE FROM documents")

    first = await ingestor.check_folder(kb.id, source.id)
    second = await ingestor.check_folder(kb.id, source.id)

    assert (first.changed, first.unchanged) == (1, 0)
    assert (second.changed, second.unchanged) == (0, 1)


async def test_checking_a_folder_that_has_gone_says_so(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client, summarise=False)
    folder = make_folder(tmp_path / "notes", {"peas.txt": "Sow peas in March."})
    source = await ingestor.add_folder(kb.id, folder)
    (folder / "peas.txt").unlink()
    folder.rmdir()

    with pytest.raises(ExtractionError, match="no longer there"):
        await ingestor.check_folder(kb.id, source.id)


async def test_a_long_document_is_summarised_from_its_beginning(tmp_path: Path):
    client = SummaryClient()
    repo, ingestor, kb = world(tmp_path, client, summarise=False)
    source = await ingestor.add_text(kb.id, "Long", "word " * 9000)

    text, cut = repo.document_text(source.id, "", 100)
    assert cut and len(text.split()) == 100
    await ingestor.summarise_source(kb.id, source.id)
    assert "only the first part" in client.requests[0][1]["content"]


# --- the Settings screen ------------------------------------------------------------------------------------


async def open_with_folder(user, tmp_path: Path, client: SummaryClient):
    from lemonrind.modules import KnowledgeModule, build_registry
    from lemonrind.modules.knowledge import OPTION_KEY
    from lemonrind.webui.context import set_context
    from lemonrind.webui.page import register_pages
    from tests.conftest import open_section
    from tests.test_settings_sections import settle
    from tests.test_webui import FakeLemonade, make_context

    context = make_context(tmp_path, FakeLemonade())
    context.modules = build_registry(context.settings, tmp_path, db=context.db, client=client)  # type: ignore[arg-type]
    module = next(m for m in context.modules.modules if isinstance(m, KnowledgeModule))  # type: ignore[union-attr]
    kb = module.repo.create_kb("Garden")
    folder = make_folder(
        tmp_path / "notes", {"peas.txt": "Sow peas in March.", "kale.txt": "Kale is hardy."}
    )
    await module.ingestor.add_folder(kb.id, folder)
    await module.ingestor.wait_for_background()
    chat = context.repo.create_session()
    context.repo.add_message(chat.id, "user", "hi")
    context.repo.add_message(chat.id, "assistant", "hello")
    context.repo.set_option(chat.id, OPTION_KEY, kb.id)
    set_context(context)
    register_pages()
    await user.open("/")
    await user.should_see("Lemonade healthy")
    await settle()
    await open_section(user, "knowledge")
    return context, set_context


async def test_the_screen_offers_checking_a_folder_and_shows_its_summaries(user, tmp_path: Path):
    context, set_context = await open_with_folder(user, tmp_path, SummaryClient())
    try:
        await user.should_see(marker="kb-summarise-switch")
        await user.should_see("View summaries (2)")
        user.find(marker="kb-view-summaries").click()
        await user.should_see("A short summary of kale.txt.")
        user.find(marker="kb-check-folder").click()
        await user.should_see("No changes (2 files checked).")
    finally:
        set_context(None)


async def test_the_screen_says_why_summaries_are_missing_and_offers_to_write_them(
    user, tmp_path: Path
):
    context, set_context = await open_with_folder(user, tmp_path, SummaryClient(loaded=False))
    try:
        await user.should_see("no chat model is loaded")
        await user.should_see(marker="kb-summarise")
    finally:
        set_context(None)
