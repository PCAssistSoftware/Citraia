"""A scheduled job can draw on a knowledge base: passages for its prompt, a search tool, and a clear stop if it cannot."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from nicegui.testing import User

from citraia.modules import ModuleRegistry
from citraia.modules.base import RunChoices
from citraia.modules.knowledge.module import OPTION_KEY
from citraia.webui.context import set_context
from citraia.webui.page import register_pages
from tests import test_knowledge
from tests.conftest import elements, must, open_section
from tests.test_job_tools import names
from tests.test_knowledge import make_world
from tests.test_scheduler import FakeLemonade, a_job, make_module, make_repo, make_runner, reply
from tests.test_scheduler_ui import scheduler
from tests.test_webui import make_context


@pytest.fixture(autouse=True)
def _knowledge_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper that builds the knowledge world reads its folder from the knowledge tests' module."""
    monkeypatch.setattr(test_knowledge, "KB_FOLDER", tmp_path / "knowledge")


async def world_with_notes():
    settings, repo, ingestor, module = make_world()
    kb = repo.create_kb("Menus")
    await ingestor.add_text(kb.id, "friday", "pizza food on friday night")
    other = repo.create_kb("Maps")
    await ingestor.add_text(other.id, "city", "norwich city town centre")
    return settings, repo, module, kb, other


def test_a_job_keeps_its_knowledge_base_and_editing_without_mentioning_it_leaves_it():
    module, repo, _, _ = make_module()
    job = module.add_job("Digest", "0 9 * * 1", "x", knowledge_base_id="kb-1")
    assert repo.get(job.id).knowledge_base_id == "kb-1"  # type: ignore[union-attr]

    module.edit_job(
        job.id,
        name="Digest",
        schedule="0 9 * * 1",
        prompt="y",
        model="",
        allow_unattended_tools=False,
    )
    assert repo.get(job.id).knowledge_base_id == "kb-1"  # type: ignore[union-attr]

    module.edit_job(
        job.id,
        name="Digest",
        schedule="0 9 * * 1",
        prompt="y",
        model="",
        allow_unattended_tools=False,
        knowledge_base_id="",
    )
    assert repo.get(job.id).knowledge_base_id == ""  # type: ignore[union-attr]


async def test_only_a_job_with_a_knowledge_base_gets_the_search_tool_and_only_for_its_own():
    _, _, module, kb, other = await world_with_notes()
    registry = ModuleRegistry([module])

    assert "search_knowledge_base" not in names(registry)
    assert "search_knowledge_base" not in names(registry.for_run(RunChoices()))
    view = registry.for_run(RunChoices(knowledge_base=kb.id))
    assert "search_knowledge_base" in names(view)

    tool = next(t for t in view.get_enabled_tools() if t.name == "search_knowledge_base")
    found = (await tool.run('{"query": "pizza food"}')).content
    assert "pizza food on friday night" in found and "[Source: friday]" in found
    other_kb = (
        await tool.run('{"query": "norwich city"}')
    ).content  # the other one is out of reach
    assert "norwich" not in other_kb.lower()


async def test_a_run_gets_passages_for_its_prompt_and_the_search_tool():
    _, _, module, kb, _ = await world_with_notes()
    registry = ModuleRegistry([module])
    client = FakeLemonade(reply("Done."))
    runner, chats, _ = make_runner(client, registry)
    job = a_job(make_repo(), prompt="What food is on on friday? pizza", knowledge_base_id=kb.id)

    outcome = await runner.run(job)

    assert outcome.status == "ok" and outcome.session_id is not None
    request = client.requests[0]
    sent = " ".join(str(m.get("content")) for m in request["messages"])
    assert "knowledge base called 'Menus'" in sent and "pizza food on friday night" in sent
    assert "search_knowledge_base" in sent
    assert "search_knowledge_base" in {s["function"]["name"] for s in request["tools"]}
    session = chats.get_session(outcome.session_id)
    assert session is not None and dict(session.options)[OPTION_KEY] == kb.id


async def test_a_run_without_a_knowledge_base_is_unchanged():
    _, _, module, _, _ = await world_with_notes()
    client = FakeLemonade(reply("Done."))
    runner, chats, _ = make_runner(client, ModuleRegistry([module]))

    outcome = await runner.run(a_job(make_repo()))

    assert outcome.status == "ok" and outcome.session_id is not None
    assert not client.requests[0]["tools"]
    session = chats.get_session(outcome.session_id)
    assert session is not None and OPTION_KEY not in dict(session.options)


async def test_a_run_stops_with_the_reason_when_its_knowledge_base_cannot_be_used():
    _, repo, module, kb, _ = await world_with_notes()
    registry = ModuleRegistry([module])
    cases = {
        "missing": ("no-such-id", "has been deleted"),
        "empty": (repo.create_kb("Empty").id, "no sources ready"),
    }
    for knowledge_base_id, expected in cases.values():
        client = FakeLemonade(reply("Done."))
        runner, chats, _ = make_runner(client, registry)

        outcome = await runner.run(a_job(make_repo(), knowledge_base_id=knowledge_base_id))

        assert outcome.status == "failed" and not client.requests
        assert outcome.session_id is not None
        last = chats.list_messages(outcome.session_id)[-1].content
        assert expected in last or any(
            expected in m.content for m in chats.list_messages(outcome.session_id)
        )

    module.settings.modules.enabled["knowledge"] = False
    client = FakeLemonade(reply("Done."))
    runner, chats, _ = make_runner(client, registry)
    outcome = await runner.run(a_job(make_repo(), knowledge_base_id=kb.id))
    assert outcome.status == "failed" and not client.requests


async def test_the_job_form_lists_the_knowledge_bases_and_saves_the_choice(
    user: User, tmp_path: Path
):
    _, _, module, kb, _ = await world_with_notes()
    context = make_context(tmp_path, FakeLemonade())
    context.modules = ModuleRegistry([module, *must(context.modules).modules])
    scheduler_module = scheduler(context.modules)
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "scheduler")
        user.find(marker="job-new").click()
        await user.should_see("Knowledge base for this job")

        (select,) = elements(user, "job-knowledge-base")
        assert select.value == ""
        user.find(marker="job-name").type("Menus")
        user.find(marker="job-prompt").type("Plan the week")
        select.value = kb.id
        user.find(marker="job-save").click()

        for _ in range(40):
            if scheduler_module.repo.list():
                break
            await asyncio.sleep(0.05)
        (job,) = scheduler_module.repo.list()
        assert job.knowledge_base_id == kb.id
        await user.should_see("Draws on a knowledge base.")
    finally:
        set_context(None)
