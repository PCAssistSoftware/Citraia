"""The MCP screens: the terminal /mcp commands, the web servers screen, and the tool permission dialog."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

from nicegui.testing import User

from citraia.chats import ChatRepository
from citraia.config import Settings
from citraia.lemonade import ChatEvent, Finished, TextDelta, ToolCall, ToolCallsRequested
from citraia.lemonade.events import RequestStats
from citraia.lemonade.models import Health
from citraia.modules import McpModule, Module, Tool, build_registry
from citraia.modules.mcp import parse_servers
from citraia.modules.mcp.connection import RemoteTool
from citraia.storage import Database
from citraia.terminal.chatloop import ChatLoop
from citraia.webui.context import set_context
from citraia.webui.mcp_dialog import DIRECTORIES, TRUST_WARNING
from citraia.webui.page import register_pages
from tests.conftest import NullMemoryClient, open_section
from tests.test_chatloop import FakeClient, ScriptedConsole
from tests.test_webui import FakeLemonade, make_context

DEMO_SERVER = Path(__file__).parent / "mcp_demo_server.py"
DEMO_JSON = json.dumps(
    {"mcpServers": {"demo": {"command": sys.executable, "args": [str(DEMO_SERVER)]}}}
)


def mcp_module(modules) -> McpModule:
    return next(m for m in modules.modules if isinstance(m, McpModule))


# --- the terminal -------------------------------------------------------------------------------------------------


async def test_mcp_commands_import_list_switch_and_remove(tmp_path: Path):
    settings = Settings()
    settings.modules.mcp.connect_timeout_seconds = 30.0
    db = Database(":memory:")
    modules = build_registry(settings, tmp_path, db=db, client=NullMemoryClient())  # type: ignore[arg-type]
    console = ScriptedConsole(
        [
            "/mcp",
            f"/mcp import {DEMO_JSON}",
            "/mcp readonly demo on",
            "/mcp tool demo explode off",
            "/mcp tool demo",
            "/mcp ask demo off",
            "/mcp off demo",
            "/mcp on demo",
            "/mcp remove demo",
            "/mcp import not json",
            "/mcp on nobody",
            "/quit",
        ]
    )
    loop = ChatLoop(
        client=FakeClient(),  # type: ignore[arg-type]
        settings=settings,
        repo=ChatRepository(db),
        console=console,
        model="m",
        modules=modules,
    )
    await modules.start_enabled()
    try:
        await loop.run(resume=False)
    finally:
        await modules.stop_all()

    output = console.output
    assert "No MCP servers yet" in output
    assert "demo  connected" in output and "tools: echo, add, explode, pixel" in output
    assert "asks first" in output and "runs freely" in output  # before and after /mcp ask
    assert "asks first (not for read-only tools)" in output
    assert "explode (off)" in output and "Usage: /mcp tool NAME TOOL on|off" in output
    assert "demo  off" in output
    assert "Removed 'demo'." in output
    assert "not valid JSON" in output
    assert "No MCP server with that name" in output
    assert mcp_module(modules).repo.list() == []


async def test_the_terminal_asks_before_running_a_tool_that_needs_permission(tmp_path: Path):
    class Risky(Module):
        name, config_key, description = "Risky", "risky", "test"
        ran: list[str] = []

        def get_tools(self) -> list[Tool]:
            async def danger(arguments: dict) -> str:
                self.ran.append(arguments["what"])
                return "done"

            return [
                Tool(
                    "danger",
                    "Does something risky",
                    {"type": "object"},
                    danger,
                    None,
                    requires_approval=True,
                )
            ]

    class Asking:
        """A model that asks for the risky tool first, then writes its answer."""

        def __init__(self) -> None:
            self.calls = 0

        async def list_models(self, **kwargs) -> list:
            return []

        async def health(self) -> Health:
            return Health(status="ok")

        async def stream_chat(self, messages, model, **kwargs) -> AsyncIterator[ChatEvent]:
            self.calls += 1
            if self.calls == 1:
                yield ToolCallsRequested(
                    (ToolCall("c1", "danger", '{"what": "delete everything"}'),)
                )
                yield Finished(RequestStats(), "tool_calls")
            else:
                yield TextDelta("Finished.")
                yield Finished(RequestStats(), "stop")

    from citraia.modules import ModuleRegistry

    for answer, should_run in (("y", True), ("n", False), ("", False)):
        risky = Risky(Settings())
        risky.ran = []
        client = Asking()
        console = ScriptedConsole(["Please do it", answer, "/quit"])
        loop = ChatLoop(
            client=client,  # type: ignore[arg-type]
            settings=Settings(),
            repo=ChatRepository(Database(":memory:")),
            console=console,
            model="m",
            modules=ModuleRegistry([risky]),
        )

        await loop.run(resume=False)

        assert risky.ran == (["delete everything"] if should_run else [])
        assert "The assistant wants to run danger" in console.output
        assert loop.conversation.approve is None  # restored after the reply


# --- the web ------------------------------------------------------------------------------------------------------


async def test_the_web_screen_adds_a_server_from_pasted_json(user: User, tmp_path: Path):
    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("Paste the JSON from the server")
        user.find(marker="mcp-json").type(DEMO_JSON)
        user.find(marker="mcp-add").click()

        await user.should_see("demo")
        await user.should_see("Ask me before running its tools")
        assert [s.config.name for s in module.statuses()] == ["demo"]
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_the_web_screen_links_to_places_that_list_servers_and_warns_about_them(
    user: User, tmp_path: Path
):
    set_context(make_context(tmp_path, FakeLemonade()))
    register_pages()
    try:
        await open_section(user, "mcp")
        await user.should_see(TRUST_WARNING)
        for site, url in DIRECTORIES:
            (link,) = user.find(marker=f"mcp-find-{site}").elements
            assert link.props["href"] == url and link.props["target"] == "_blank"
    finally:
        set_context(None)


async def test_the_web_screen_adds_lemonades_own_tools_once(user: User, tmp_path: Path):
    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("Lemonade's own tools")
        user.find(marker="mcp-add-lemonade").click()
        await user.should_see("Added Lemonade's tools")

        (added,) = [s.config for s in module.statuses()]
        assert (added.name, added.transport) == ("lemonade", "http")
        assert added.url.endswith("/mcp")
        assert "/v1" not in added.url
        assert added.skip_read_only and added.require_approval  # asks, except for read-only tools

        user.find(marker="mcp-skip-read-only-lemonade").click()  # the switch is there, and it works
        assert not module.repo.get(added.id).skip_read_only  # type: ignore[union-attr]

        user.find(marker="mcp-add-lemonade").click()
        await user.should_see("already exists")
        assert len(module.statuses()) == 1
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_the_web_screen_switches_single_tools_off_and_on(user: User, tmp_path: Path):
    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await module.on_startup()
        (config,) = await module.add_servers(parse_servers(DEMO_JSON))
        await module.wait_settled(60)
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("4 of 4 tools on")
        user.find(marker="mcp-tools-demo").click()  # the list opens
        user.find(marker="mcp-tool-demo-explode").click()
        assert module.repo.get(config.id).disabled_tools == ("explode",)  # type: ignore[union-attr]
        assert "demo__explode" not in {t.name for t in module.get_tools()}
        await user.should_see("3 of 4 tools on")  # the count follows the switch
        user.find(marker="mcp-tool-demo-explode").click()
        assert module.repo.get(config.id).disabled_tools == ()  # type: ignore[union-attr]
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_the_web_screen_shows_a_server_that_connected_after_it_was_drawn(
    user: User, tmp_path: Path
):
    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await module.on_startup()
        await user.open("/")
        await open_section(user, "mcp")
        # A change made while the screen is open, outside its own buttons: the screen must catch up on its own.
        await module.add_servers(parse_servers(DEMO_JSON))
        await user.should_see("4 of 4 tools on", retries=150)
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_the_web_screen_is_not_left_showing_connecting_when_a_server_connects_between_two_checks(
    user: User, tmp_path: Path
):
    """A local server connects in a fraction of a second, so it can finish between two of the screen's
    once-a-second checks and never be seen "connecting"; the spinner used to stay until the page was reloaded."""
    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await module.on_startup()
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("Add servers")
        user.find(marker="mcp-json").type(DEMO_JSON)
        user.find(marker="mcp-add").click()
        await user.should_see("Connecting")  # drawn while it is still connecting

        (config,) = module.repo.list()
        connection = module._connections[config.id]
        task = connection._task
        assert task is not None
        task.cancel()  # stand in for a connection that finishes at once
        await asyncio.wait({task})
        connection.status = "connected"
        connection.tools = [RemoteTool("echo", "Repeat the text back.", {"type": "object"})]

        await user.should_see("1 of 1 tools on", retries=150)
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_the_web_screen_explains_bad_json(user: User, tmp_path: Path):
    context = make_context(tmp_path, FakeLemonade())
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("Add servers")  # the dialog is built by an async handler: wait for it
        user.find(marker="mcp-json").type("{broken")
        user.find(marker="mcp-add").click()

        await user.should_see("not valid JSON")
    finally:
        set_context(None)


class RiskyModule(Module):
    name, config_key, description = "Risky", "risky", "A tool that must be approved."

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.ran: list[dict] = []

    def get_tools(self) -> list[Tool]:
        async def danger(arguments: dict) -> str:
            self.ran.append(arguments)
            return "the risky thing happened"

        return [
            Tool(
                "danger",
                "Does something risky",
                {"type": "object"},
                danger,
                None,
                requires_approval=True,
            )
        ]


class AskingLemonade(FakeLemonade):
    """Asks for the risky tool on every message that has no tool result yet."""

    async def stream_chat(self, messages, model, **kwargs) -> AsyncIterator[ChatEvent]:
        stats = RequestStats(prompt_tokens=20, input_tokens=20, output_tokens=5)
        if any(m["role"] == "tool" for m in messages[-2:]):
            yield TextDelta("All done.")
            yield Finished(stats, "stop")
        else:
            yield ToolCallsRequested((ToolCall("c1", "danger", '{"target": "everything"}'),))
            yield Finished(stats, "tool_calls")


async def test_the_web_asks_permission_and_runs_the_tool_only_when_allowed(
    user: User, tmp_path: Path
):
    from citraia.modules import ModuleRegistry

    context = make_context(tmp_path, AskingLemonade())
    risky = RiskyModule(context.settings)
    context.modules = ModuleRegistry([risky])
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        user.find(marker="message-input").type("do the risky thing")
        user.find(marker="send").click()

        await user.should_see("Allow this tool?")
        await user.should_see("The assistant wants to run danger")
        await user.should_see("everything")  # the arguments are shown
        assert risky.ran == []  # nothing runs while the question is open
        user.find(marker="allow-once").click()

        await user.should_see("All done.")
        assert risky.ran == [{"target": "everything"}]
    finally:
        set_context(None)


# --- editing a server ----------------------------------------------------------------------------------------------


def test_a_server_is_written_as_the_json_that_adds_one_and_reads_back_the_same(tmp_path: Path):
    from citraia.modules.mcp import server_json
    from citraia.modules.mcp.repository import McpServerRepository, ServerDefinition

    repo = McpServerRepository(Database(":memory:"))
    stdio = repo.add(
        ServerDefinition(
            "pw",
            "stdio",
            command="npx",
            args=("@playwright/mcp@latest", "--headless"),
            env={"K": "v"},
        )
    )
    web = repo.add(
        ServerDefinition(
            "site", "http", url="https://example.com/mcp", headers={"Authorization": "Bearer x"}
        )
    )

    for config in (stdio, web):
        (definition,) = parse_servers(server_json(config))
        assert (definition.name, definition.transport, definition.command) == (
            config.name,
            config.transport,
            config.command,
        )
        assert definition.args == config.args
        assert definition.url == config.url
        assert dict(definition.env) == dict(config.env)
        assert dict(definition.headers) == dict(config.headers)


def test_changing_a_server_keeps_its_switches_and_refuses_a_name_that_is_taken():
    import pytest

    from citraia.modules.mcp import DuplicateServerError
    from citraia.modules.mcp.repository import McpServerRepository, ServerDefinition

    repo = McpServerRepository(Database(":memory:"))
    first = repo.add(ServerDefinition("pw", "stdio", command="npx", args=("a",)))
    repo.add(ServerDefinition("other", "stdio", command="npx"))
    repo.set_skip_read_only(first.id, True)
    repo.set_require_approval(first.id, False)
    repo.set_tool_enabled(first.id, "browser_close", False)
    repo.set_enabled(first.id, False)

    changed = repo.update(
        first.id, ServerDefinition("pw2", "stdio", command="npx", args=("b", "--x"))
    )

    assert changed is not None
    assert (changed.name, changed.args) == ("pw2", ("b", "--x"))
    assert changed.id == first.id
    assert changed.skip_read_only and not changed.require_approval and not changed.enabled
    assert changed.disabled_tools == ("browser_close",)
    with pytest.raises(DuplicateServerError):
        repo.update(first.id, ServerDefinition("other", "stdio", command="npx"))
    assert repo.update("no-such-id", ServerDefinition("z", "stdio", command="npx")) is None


async def test_the_web_screen_edits_a_server_and_reconnects_it(user: User, tmp_path: Path):
    from tests.conftest import elements

    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await module.on_startup()
        (config,) = await module.add_servers(parse_servers(DEMO_JSON))
        await module.wait_settled(60)
        module.set_tool_enabled(config.id, "explode", False)
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("3 of 4 tools on")

        user.find(marker="mcp-edit-demo").click()
        await user.should_see(marker="mcp-edit-json")
        (box,) = elements(user, "mcp-edit-json")
        edited = json.loads(box.value)  # the box holds the server as the JSON that adds one
        assert edited["mcpServers"]["demo"]["command"] == sys.executable
        edited["mcpServers"]["demo"]["env"] = {"EDITED": "yes"}
        box.value = json.dumps(edited)
        user.find(marker="dialog-ok").click()

        await user.should_see("Saved 'demo'")
        saved = module.repo.get(config.id)
        assert saved is not None and dict(saved.env) == {"EDITED": "yes"}
        assert saved.disabled_tools == ("explode",)  # the tool switch survived
        await module.wait_settled(60)
        await user.should_see(
            "3 of 4 tools on", retries=30
        )  # reconnected (the list redraws once a second), and still without that tool
    finally:
        await module.on_shutdown()
        set_context(None)


async def test_editing_a_server_explains_bad_json_and_keeps_the_dialog_open(
    user: User, tmp_path: Path
):
    from tests.conftest import elements

    context = make_context(tmp_path, FakeLemonade())
    module = mcp_module(context.modules)  # type: ignore[arg-type]
    set_context(context)
    register_pages()
    try:
        await module.on_startup()
        (config,) = await module.add_servers(parse_servers(DEMO_JSON))
        await user.open("/")
        await open_section(user, "mcp")
        await user.should_see("demo")

        user.find(marker="mcp-edit-demo").click()
        await user.should_see(marker="mcp-edit-json")
        (box,) = elements(user, "mcp-edit-json")
        box.value = "{not json"
        user.find(marker="dialog-ok").click()

        await user.should_see("not valid JSON")
        await user.should_see(marker="mcp-edit-json")  # still open, so nothing typed is lost
        assert module.repo.get(config.id).args == config.args  # type: ignore[union-attr]
    finally:
        await module.on_shutdown()
        set_context(None)
