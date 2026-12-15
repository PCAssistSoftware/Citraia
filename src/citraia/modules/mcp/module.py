"""The MCP servers module: use tools that other programs provide.

This module owns the live connections (``McpConnection``, one per enabled server) and presents what the
servers offer as ordinary ``Tool`` objects, so the tool loop treats them exactly like the built-in tools.

Things worth knowing:

* **Start-up never waits.** Connecting to a server can take a minute (the first run of an ``npx`` server downloads
  it). ``on_startup`` only *starts* the connections and returns, so the app is usable at once; a server's tools
  appear as soon as it has connected, and a message sent earlier simply sees fewer tools. One server failing
  (wrong command, bad token) never affects the others; it shows up as "failed" with the reason.
* **Changes are live and per server.** Adding, enabling, disabling, restarting or removing one server touches only
  that connection, with no restart of the app or of the other servers.
* **Tool names are prefixed** with the server's name (``postmark__send_email``), because two servers may both
  offer a tool called ``search``, and because it tells the model (and you, in the chat) where a call goes.
* **Tools ask permission by default.** An MCP tool can send an email or delete files, and a model can be
  tricked into calling it by text in a web page or document. Each server has a setting, on by default, to ask you
  before every call. (See the ``approve`` hook on ``Conversation``.)

Python ideas used here:

* Dynamic tools: ``get_tools`` builds its answer from whatever is connected *right now*, so the module needs no
  list of tools written in advance. A closure (``make_runner``) captures which server and tool each ``Tool``
  belongs to.
* ``asyncio.gather`` to stop all connections at the same time.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citraia.config import Settings
from citraia.modules.base import MCP_PREFIX, Module, RunChoices
from citraia.modules.mcp.connection import McpConnection, RemoteTool, Status
from citraia.modules.mcp.repository import (
    McpServerConfig,
    McpServerRepository,
    ServerDefinition,
)
from citraia.modules.tool import Tool, ToolError

MAX_TOOL_NAME = 64  # the limit chat APIs put on a function name

# Tools that do the same job as one of the app's own modules. While that module is on they are not offered: two
# tools for one job only confuse the model (and Lemonade's search would be chosen over the one you set up).
OVERLAPS_WEB_SEARCH = frozenset({"lemonade_web_search"})


@dataclass(frozen=True, slots=True)
class ServerStatus:
    """What a screen needs to show about one server."""

    config: McpServerConfig
    status: Status  # "stopped" also covers a disabled server
    error: str | None
    tool_names: tuple[str, ...]  # as the server calls them (without our prefix)
    tools: tuple[RemoteTool, ...] = ()  # the same tools in full (read-only or not), for the screens


def slugify(name: str) -> str:
    """``'My Server!'`` becomes ``'my_server'``: safe to use inside a function name."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "server"


def tool_name(slug: str, remote_name: str) -> str:
    """The name the model sees: server prefix, two underscores, the server's own name for the tool."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", remote_name)
    return f"{slug}__{cleaned}"[:MAX_TOOL_NAME]


class McpModule(Module):
    name = "MCP servers"
    config_key = "mcp"
    description = (
        "Connect to MCP servers (email, files, databases, ...) and use the tools they offer."
    )
    list_tools_in_settings = (
        False  # there can be dozens; the MCP servers section shows them per server
    )

    def __init__(
        self, settings: Settings, repo: McpServerRepository, *, log_dir: Path | None = None
    ) -> None:
        super().__init__(settings)
        self.repo = repo
        self._log_dir = log_dir
        self._connections: dict[str, McpConnection] = {}  # by server id
        self._running = False  # between on_startup and on_shutdown
        self._left_out: frozenset[str] = frozenset()  # server ids a scheduled job does without

    def for_run(self, choices: RunChoices) -> Module:
        left_out = frozenset(
            key.removeprefix(MCP_PREFIX) for key in choices.off if key.startswith(MCP_PREFIX)
        )
        if not left_out:
            return self
        view = copy.copy(self)  # shares the live connections
        view._left_out = left_out
        return view

    # --- lifecycle (the module hooks) ------------------------------------------------------------------------

    async def on_startup(self) -> None:
        self._running = True
        for config in self.repo.list():
            if config.enabled:
                self._connect(config)

    async def on_shutdown(self) -> None:
        self._running = False
        connections = list(self._connections.values())
        self._connections.clear()
        await asyncio.gather(*(connection.stop() for connection in connections))

    def _connect(self, config: McpServerConfig) -> None:
        mcp = self.settings.modules.mcp
        log_path = self._log_dir / f"mcp-{slugify(config.name)}.log" if self._log_dir else None
        connection = McpConnection(
            config,
            log_path=log_path,
            connect_timeout=mcp.connect_timeout_seconds,
            call_timeout=mcp.call_timeout_seconds,
        )
        self._connections[config.id] = connection
        connection.start()

    async def _disconnect(self, server_id: str) -> None:
        if connection := self._connections.pop(server_id, None):
            await connection.stop()

    # --- managing servers (used by the screens) -------------------------------------------------------------

    async def add_servers(self, definitions: list[ServerDefinition]) -> list[McpServerConfig]:
        """Store the servers (they ask permission before running tools) and connect them if the module runs."""
        added = []
        for definition in definitions:
            config = self.repo.add(definition)
            added.append(config)
            if self._running:
                self._connect(config)
        return added

    async def update_server(
        self, server_id: str, definition: ServerDefinition
    ) -> McpServerConfig | None:
        """Change how a server is reached and reconnect it with the new settings (if it is on and the module runs).

        The switches around it (on or off, the question before its tools, read-only, tools switched off) are kept.
        """
        config = self.repo.update(server_id, definition)
        if config is None:
            return None
        await self._disconnect(server_id)
        if self._running and config.enabled:
            self._connect(config)
        return config

    async def set_enabled(self, server_id: str, enabled: bool) -> None:
        self.repo.set_enabled(server_id, enabled)
        await self._disconnect(server_id)
        if enabled and self._running and (config := self.repo.get(server_id)):
            self._connect(config)

    def set_require_approval(self, server_id: str, require: bool) -> None:
        self.repo.set_require_approval(server_id, require)
        self._refresh_config(server_id)

    def set_skip_read_only(self, server_id: str, skip: bool) -> None:
        self.repo.set_skip_read_only(server_id, skip)
        self._refresh_config(server_id)

    def set_tool_enabled(self, server_id: str, tool: str, enabled: bool) -> None:
        self.repo.set_tool_enabled(server_id, tool, enabled)
        self._refresh_config(server_id)

    def _refresh_config(self, server_id: str) -> None:
        if (connection := self._connections.get(server_id)) and (
            config := self.repo.get(server_id)
        ):
            connection.config = config  # takes effect on the very next tool call

    async def restart(self, server_id: str) -> None:
        await self._disconnect(server_id)
        if self._running and (config := self.repo.get(server_id)) and config.enabled:
            self._connect(config)

    async def remove(self, server_id: str) -> None:
        await self._disconnect(server_id)
        self.repo.delete(server_id)

    def statuses(self) -> list[ServerStatus]:
        result = []
        for config in self.repo.list():
            connection = self._connections.get(config.id)
            result.append(
                ServerStatus(
                    config=config,
                    status=connection.status if connection else "stopped",
                    error=connection.error if connection else None,
                    tool_names=tuple(t.name for t in connection.tools) if connection else (),
                    tools=tuple(connection.tools) if connection else (),
                )
            )
        return result

    async def wait_settled(self, timeout: float | None = None) -> None:
        """Wait until every connection has finished connecting (successfully or not)."""
        await asyncio.gather(*(c.wait_settled(timeout) for c in list(self._connections.values())))

    # --- tools -----------------------------------------------------------------------------------------------

    def get_tools(self) -> list[Tool]:
        tools: list[Tool] = []
        used: set[str] = set()
        for connection in self._connections.values():
            if connection.status != "connected":
                continue
            # Worked out for every server, so leaving one out never changes another's tool names.
            slug = self._slug_for(connection.config, used)
            if connection.config.id in self._left_out:
                continue
            for remote in connection.tools:
                if remote.name in connection.config.disabled_tools:
                    continue  # switched off in Settings: the model never sees it
                if self.hidden_by_own_search(remote.name):
                    continue
                tools.append(self._make_tool(connection, slug, remote))
        return tools

    def hidden_by_own_search(self, remote_name: str) -> bool:
        """Is this a web search tool that is left out because the app's own web search is on?"""
        own_search_on = self.settings.modules.enabled.get(
            "web_search", True
        )  # on unless switched off
        return remote_name in OVERLAPS_WEB_SEARCH and own_search_on

    def _slug_for(self, config: McpServerConfig, used: set[str]) -> str:
        """The prefix for this server's tools, made unique if two servers' names slugify alike."""
        slug, number = slugify(config.name), 2
        while slug in used:
            slug, number = f"{slugify(config.name)}_{number}", number + 1
        used.add(slug)
        return slug

    def _make_tool(self, connection: McpConnection, slug: str, remote: RemoteTool) -> Tool:
        runner = self._runner(connection, remote.name)
        return Tool(
            name=tool_name(slug, remote.name),
            description=f"[{connection.config.name}] {remote.description}".strip(),
            parameters=remote.schema,
            func=runner,
            args_model=None,  # the server validates its own arguments
            requires_approval=connection.config.require_approval
            and not (connection.config.skip_read_only and remote.read_only),
        )

    @staticmethod
    def _runner(
        connection: McpConnection, remote_name: str
    ) -> Callable[[dict[str, Any]], Awaitable[str]]:
        async def run(arguments: dict[str, Any]) -> str:
            result = await connection.call_tool(remote_name, arguments)
            if result.is_error:
                raise ToolError(result.content)
            return result.content

        return run

    def server_name_for(self, tool: str) -> str | None:
        """Which server a (prefixed) tool name belongs to, for showing in a permission question."""
        used: set[str] = set()
        for connection in self._connections.values():
            slug = self._slug_for(connection.config, used)
            if any(tool_name(slug, remote.name) == tool for remote in connection.tools):
                return connection.config.name
        return None
