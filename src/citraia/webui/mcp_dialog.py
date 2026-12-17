"""The MCP servers section of Settings: add servers by pasting their JSON, see whether they are connected, switch them.

MCP servers' documentation gives you a JSON block to paste into other apps; pasting that same block here is the
whole "add a server" step. Each server is then listed with its live state (connecting, connected with N tools,
or failed with the reason), and can be switched on or off, restarted, removed, or told to run its tools without
asking first. Everything takes effect at once, for that server only.

Python / NiceGUI ideas used here:

* ``ui.switch(value=..., on_change=...)`` with ``lambda`` default arguments (``c=config``) to capture the
  current loop item.
* A ``ui.timer`` that redraws the list while any server is still connecting, as in the knowledge screen.
"""

from __future__ import annotations

from nicegui import ui

from citraia.modules.mcp import (
    DuplicateServerError,
    McpModule,
    ServerImportError,
    ServerStatus,
    lemonade_gateway,
    parse_servers,
    server_json,
)
from citraia.webui.dialogs import ask_confirm, discard

EXAMPLE = (
    '{"mcpServers": {"everything": {"command": "npx", "args": ["-y", '
    '"@modelcontextprotocol/server-everything"]}}}'
)

# Sites that list MCP servers, linked to in place of a list of our own that would need keeping up to date.
DIRECTORIES = (
    ("github.com/mcp", "https://github.com/mcp"),
    ("mcpservers.org", "https://mcpservers.org/"),
    ("mcpmarket.com", "https://mcpmarket.com/"),
)
TRUST_WARNING = (
    "Only add a server you trust. One added as a command is a program that runs on the computer "
    "Citraia is on, and any server's tools can act on your behalf. Being listed on these sites does "
    "not make a server safe."
)


def build_mcp(module: McpModule) -> None:
    """Draw the section into the current container (the Settings dialog puts it in a panel)."""

    def snapshot() -> tuple:
        """What the list shows: when this changes, the list is out of date."""
        return tuple(
            (s.config.id, s.config.enabled, s.status, s.error, s.tool_names)
            for s in module.statuses()
        )

    drawn: tuple = ()

    @ui.refreshable
    def servers() -> None:
        nonlocal drawn
        drawn = snapshot()
        statuses = module.statuses()
        if not statuses:
            ui.label("No servers yet. Paste a server's JSON below.").classes(
                "text-caption lr-muted"
            )
        for item in statuses:
            server_row(item)

    def server_row(item: ServerStatus) -> None:
        config = item.config
        with ui.column().classes("w-full gap-0 q-pa-sm lr-tool"):
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.switch(
                    value=config.enabled,
                    on_change=lambda e, c=config: toggle(c.id, e.value),
                ).tooltip("Connect to this server")
                # min-width 0 lets this column shrink below its text, so a long command line wraps instead of
                # pushing the row wider than the dialog
                with ui.column().classes("gap-0 flex-grow").style("min-width: 0"):
                    ui.label(config.name).classes("text-weight-medium")
                    ui.label(config.summary).classes("text-caption lr-muted lr-wrap")
                if item.status == "connecting":
                    ui.spinner(size="sm")
                ui.button(icon="refresh", on_click=lambda c=config: restart(c.id)).props(
                    "flat dense round"
                ).tooltip("Reconnect")
                ui.button(icon="edit", on_click=lambda c=config: edit(c)).props(
                    "flat dense round"
                ).tooltip("Edit this server's command, arguments or address").mark(
                    f"mcp-edit-{config.name}"
                )
                ui.button(icon="delete", on_click=lambda c=config: remove(c)).props(
                    "flat dense round color=negative"
                ).tooltip("Remove this server")
            if not config.enabled:
                ui.label("Off").classes("text-caption lr-muted")
            elif item.status == "connecting":
                ui.label("Connecting... (the first run of an npx server downloads it)").classes(
                    "text-caption lr-warn"
                )
            elif item.status == "failed":
                ui.label(item.error or "Failed").classes("text-caption text-negative lr-wrap")
            elif item.status == "connected":
                summary = ui.label(connected_text(item.tool_names, config.disabled_tools)).classes(
                    "text-caption text-positive"
                )
                if item.tools:
                    tool_list(item, summary)
            ui.switch(
                "Ask me before running its tools",
                value=config.require_approval,
                on_change=lambda e, c=config: module.set_require_approval(c.id, e.value),
            ).props("dense")
            ui.switch(
                "...but not for tools it marks as read-only (they change nothing)",
                value=config.skip_read_only,
                on_change=lambda e, c=config: module.set_skip_read_only(c.id, e.value),
            ).props("dense").mark(f"mcp-skip-read-only-{config.name}")

    def connected_text(tool_names: tuple[str, ...], disabled: tuple[str, ...]) -> str:
        if not tool_names:
            return "Connected. No tools"
        on = sum(
            1
            for name in tool_names
            if name not in disabled and not module.hidden_by_own_search(name)
        )
        return f"Connected. {on} of {len(tool_names)} tools on"

    def tool_list(item: ServerStatus, summary: ui.label) -> None:
        """One switch per tool: a tool switched off is never offered to the model."""
        config = item.config

        def switch_tool(server_id: str, name: str, on: bool) -> None:
            module.set_tool_enabled(server_id, name, on)
            if current := module.repo.get(
                server_id
            ):  # keep the count above right without redrawing (and closing) the list
                summary.set_text(connected_text(item.tool_names, current.disabled_tools))

        with (
            ui.expansion("Choose tools")
            .props("dense")
            .classes("w-full")
            .mark(f"mcp-tools-{config.name}")
        ):
            for remote in item.tools:
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    covered = module.hidden_by_own_search(remote.name)
                    ui.switch(
                        value=remote.name not in config.disabled_tools and not covered,
                        on_change=lambda e, c=config, n=remote.name: switch_tool(c.id, n, e.value),
                    ).props("dense disable" if covered else "dense").mark(
                        f"mcp-tool-{config.name}-{remote.name}"
                    )
                    with ui.column().classes("gap-0 flex-grow").style("min-width: 0"):
                        ui.label(
                            remote.name + ("  (read-only)" if remote.read_only else "")
                        ).classes("text-weight-medium")
                        first_line = remote.description.split("\n", 1)[0]
                        if covered:
                            first_line = "Not offered while Citraia's own web search is on (Settings > Modules)."
                        ui.label(first_line[:160]).classes("text-caption lr-muted lr-wrap")

    async def toggle(server_id: str, enabled: bool) -> None:
        await module.set_enabled(server_id, enabled)
        servers.refresh()

    async def restart(server_id: str) -> None:
        await module.restart(server_id)
        servers.refresh()

    async def remove(config) -> None:
        if await ask_confirm("Remove server", f"Remove '{config.name}'?", ok_text="Remove"):
            await module.remove(config.id)
            servers.refresh()

    async def edit(config) -> None:
        """Change a server's command, arguments, variables or address. It is written as the same JSON block that
        adds a server; the switches around it (on or off, asking first, read-only, tools switched off) are kept."""
        # Under the page's layout, not under the list: the list is redrawn while a server connects, which would
        # delete a dialog that lived inside it.
        with (
            ui.context.client.layout,
            ui.dialog() as dialog,
            ui.card().classes("w-full").style("max-width: 42rem"),
        ):
            ui.label(f"Edit {config.name}").classes("text-h6")
            ui.label(
                "The same JSON that adds a server. Change the name only if you want its tools to be named "
                "differently. It reconnects when you save."
            ).classes("text-caption lr-muted")
            box = (
                ui.textarea(value=server_json(config))
                .props("outlined autogrow input-class=lr-tool-text")
                .classes("w-full")
                .mark("mcp-edit-json")
            )
            problem = (
                ui.label().classes("text-caption text-negative lr-wrap").mark("mcp-edit-error")
            )

            async def save() -> None:
                try:
                    definitions = parse_servers(box.value or "", default_name=config.name)
                    if len(definitions) != 1:
                        raise ServerImportError(
                            "Edit one server at a time: the JSON must hold exactly one."
                        )
                    updated = await module.update_server(config.id, definitions[0])
                except (ServerImportError, DuplicateServerError) as error:
                    problem.text = str(error)
                    return
                dialog.submit(updated is not None)

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat").mark(
                    "dialog-cancel"
                )
                ui.button("Save", on_click=save).mark("dialog-ok")
        saved = await dialog
        discard(dialog)
        if saved:
            ui.notify(f"Saved '{config.name}' and reconnected it.", type="positive")
            servers.refresh()

    async def import_json() -> None:
        try:
            added = await module.add_servers(parse_servers(json_input.value or ""))
        except (ServerImportError, DuplicateServerError) as error:
            ui.notify(str(error), type="negative", multi_line=True, close_button="✕")
            return
        json_input.value = ""
        ui.notify(f"Added {len(added)} server(s). They ask before running tools.", type="positive")
        servers.refresh()

    async def add_lemonade() -> None:
        lemonade = module.settings.lemonade
        try:
            await module.add_servers([lemonade_gateway(lemonade.base_url, lemonade.api_key)])
        except (ServerImportError, DuplicateServerError) as error:
            ui.notify(str(error), type="negative", multi_line=True, close_button="✕")
            return
        ui.notify(
            "Added Lemonade's tools. They ask before running, except the read-only ones.",
            type="positive",
        )
        servers.refresh()

    def poll() -> None:
        """Redraw when a server's state has changed since the list was drawn (connected, failed, reconnecting).

        Comparing with what was drawn, rather than watching for the "connecting" moment, matters because a local
        server connects in a fraction of a second, so it can be done between two checks and would never be seen
        connecting, leaving the spinner on screen.
        """
        if snapshot() != drawn:
            servers.refresh()

    with ui.column().classes("w-full gap-2"):
        ui.label(
            "MCP servers give the assistant extra tools: email, files, databases, calendars and more."
        ).classes("text-caption lr-muted")
        ui.label("Lemonade's own tools").classes("text-weight-medium")
        ui.label(
            "The Lemonade server you are connected to offers tools of its own: speech to text "
            "(Whisper), picture drawing and asking its other models. One click adds them. Some of "
            "them load other models, which can swap the one that is loaded."
        ).classes("text-caption lr-muted")
        ui.button("Add Lemonade's tools", on_click=add_lemonade).props("outline").mark(
            "mcp-add-lemonade"
        )
        ui.separator()
        ui.label("Add servers").classes("text-weight-medium")
        with ui.row().classes("items-center gap-3"):
            ui.label("Find servers:").classes("text-caption lr-muted")
            for site, url in DIRECTORIES:
                ui.link(site, url, new_tab=True).classes("text-caption").mark(f"mcp-find-{site}")
        ui.label(TRUST_WARNING).classes("text-caption lr-warn")
        ui.label(
            'Paste the JSON from the server\'s documentation (the "mcpServers" block). Example:'
        ).classes("text-caption lr-muted")
        ui.label(EXAMPLE).classes("lr-tool-text")
        json_input = (
            ui.textarea(placeholder="Paste server JSON here")
            .props("outlined autogrow")
            .classes("w-full")
            .mark("mcp-json")
        )
        ui.button("Add", on_click=import_json).props("color=primary").mark("mcp-add")
        ui.separator()
        ui.label("Your servers").classes("text-weight-medium")
        servers()

    ui.timer(1.0, poll)
