"""A scheduled job can have its own tool choices: what it does without, and which search service it uses."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx
from nicegui.testing import User

from citraia.config import Settings
from citraia.modules import McpModule, build_registry
from citraia.modules.base import MCP_PREFIX, RunChoices
from citraia.modules.mcp import McpServerRepository, ServerDefinition
from citraia.modules.web_reader import WebReaderModule
from citraia.modules.web_search import WebSearchModule
from citraia.storage import Database
from citraia.webui.context import set_context
from citraia.webui.page import register_pages
from tests.conftest import open_section
from tests.test_scheduler import FakeLemonade, a_job, make_module, make_repo, make_runner, reply
from tests.test_scheduler_ui import scheduler
from tests.test_webui import make_context

DEMO_SERVER = Path(__file__).parent / "mcp_demo_server.py"


def names(registry) -> set[str]:
    return {schema["function"]["name"] for schema in registry.schemas()}


def test_a_job_keeps_its_choices_and_a_job_without_any_gets_the_defaults():
    repo = make_repo()
    plain = a_job(repo)
    assert plain.tools_off == frozenset() and plain.search_engine == ""

    repo.update(
        plain.id,
        name=plain.name,
        cron=plain.cron,
        prompt=plain.prompt,
        model="",
        allow_unattended_tools=False,
        next_run_at=None,
        tools_off=frozenset({"web_search", f"{MCP_PREFIX}abc"}),
        search_engine="Exa",
    )

    saved = repo.get(plain.id)
    assert saved is not None
    assert saved.tools_off == {"web_search", "mcp:abc"} and saved.search_engine == "Exa"


def test_editing_a_job_without_mentioning_its_choices_leaves_them():
    module, repo, _, _ = make_module()
    job = module.add_job(
        "Digest", "0 9 * * 1", "x", tools_off=frozenset({"memory"}), search_engine="Exa"
    )

    module.edit_job(
        job.id,
        name="Digest",
        schedule="0 9 * * 1",
        prompt="y",
        model="",
        allow_unattended_tools=False,
    )

    saved = repo.get(job.id)
    assert saved is not None
    assert saved.tools_off == {"memory"} and saved.search_engine == "Exa"


def test_leaving_a_module_out_narrows_what_a_job_is_offered_and_nothing_else(tmp_path: Path):
    settings = Settings()
    registry = build_registry(settings, tmp_path, db=Database(":memory:"), client=FakeLemonade())

    narrowed = registry.for_run(RunChoices(off=frozenset({"web_search", "memory"})))

    assert {"web_search", "remember", "recall"} <= names(registry)  # the chat's tools are unchanged
    assert names(narrowed) == names(registry) - {"web_search", "remember", "recall"}
    assert "memory" not in {m.config_key for m in narrowed.modules}  # so it adds no text either
    assert registry.for_run(RunChoices()) is registry


async def test_one_mcp_server_can_be_left_out_without_renaming_the_others(tmp_path: Path):
    settings = Settings()
    settings.modules.mcp.connect_timeout_seconds = 30.0
    module = McpModule(settings, McpServerRepository(Database(":memory:")))
    demo = ServerDefinition("Demo", "stdio", command=sys.executable, args=(str(DEMO_SERVER),))
    twin = ServerDefinition("demo!", "stdio", command=sys.executable, args=(str(DEMO_SERVER),))
    await module.on_startup()
    try:
        first, _ = await module.add_servers([demo, twin])
        await module.wait_settled(60)

        view = module.for_run(RunChoices(off=frozenset({MCP_PREFIX + first.id})))

        offered = {t.name for t in view.get_tools()}
        assert "demo_2__echo" in offered and "demo__echo" not in offered
        assert "demo__echo" in {t.name for t in module.get_tools()}
    finally:
        await module.on_shutdown()


async def test_a_jobs_own_search_service_is_used_without_changing_the_settings():
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(200, json={"results": []})

    settings = Settings()
    settings.modules.web_search.exa_api_key = "test-key"
    module = WebSearchModule(settings, transport=httpx.MockTransport(handler))

    view = module.for_run(RunChoices(search_engine="Exa"))
    await view.get_tools()[0].run('{"query": "x"}')
    await module.get_tools()[0].run('{"query": "x"}')

    assert asked[0].endswith("exa.ai") and not asked[1].endswith("exa.ai")
    assert settings.modules.web_search.engine == "SearXNG"
    reader = WebReaderModule(settings).for_run(RunChoices(search_engine="Exa"))
    assert reader.engine_override == "Exa"  # type: ignore[attr-defined]


async def test_a_run_sends_the_model_only_the_jobs_tools(tmp_path: Path):
    settings = Settings()
    client = FakeLemonade(reply("Done."), reply("Done."))
    registry = build_registry(settings, tmp_path, db=Database(":memory:"), client=client)
    runner, _, _ = make_runner(client, registry, settings)
    repo = make_repo()

    job = a_job(repo, tools_off=frozenset({"web_search", "memory"}))
    outcome = await runner.run(job)

    assert outcome.status == "ok"
    sent = {schema["function"]["name"] for schema in client.requests[0]["tools"]}
    assert "web_search" not in sent and "remember" not in sent and "read_webpage" in sent


async def test_the_job_form_ticks_every_tool_and_saves_what_is_unticked(user: User, tmp_path: Path):
    context = make_context(tmp_path, FakeLemonade())
    context.modules = build_registry(
        context.settings, tmp_path, db=context.db, client=FakeLemonade()
    )
    module = scheduler(context.modules)
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "scheduler")
        user.find(marker="job-new").click()
        await user.should_see("Tools this job can use")

        def element(marker: str):
            (found,) = user.find(marker=marker).elements
            return found

        assert element("job-tool-web_search").value and element("job-tool-memory").value
        assert element("job-engine").value == ""
        user.find(marker="job-name").type("TV")
        user.find(marker="job-prompt").type("Check the listings")
        element("job-tool-memory").value = False
        element("job-engine").value = "Exa"
        user.find(marker="job-save").click()

        for _ in range(40):
            if module.repo.list():
                break
            await asyncio.sleep(0.05)
        (job,) = module.repo.list()
        assert job.tools_off == {"memory"} and job.search_engine == "Exa"
        await user.should_see("Has its own tool choices, searches with Exa.")
    finally:
        set_context(None)
