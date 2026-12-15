"""Saved prompts on screen: the picker button's menu, the form that asks for a prompt's variables, and the Settings screen.

The three places all work on the same list (``PromptRepository``). The picker and ``/name`` *use* a prompt (its text goes
into the message box); the Settings screen *manages* them (add, edit, delete, export, import, bring the starters back).

Python / NiceGUI ideas used here:

* ``@ui.refreshable`` for the lists, so a change anywhere calls ``refresh()`` and the list redraws from the database.
* Dialogs are created under the page layout (``ui.context.client.layout``), never inside a refreshable block, because a
  refresh would delete a dialog that was still open (see ``dialogs.py``).
* ``element.props["hint"] = text`` sets a Quasar property without any quoting trouble when the text holds quotes.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from nicegui import ui
from nicegui.events import MultiUploadEventArguments

from citraia.prompts import PromptError, PromptRepository, SavedPrompt, Variable, variables
from citraia.prompts.pack import PackError, import_pack, write_pack
from citraia.webui.dialogs import ask_confirm, discard

MAX_PACK_BYTES = 5_000_000


def _on_page():
    """Use as ``with _on_page():`` so new elements become children of the page layout, which is never rebuilt."""
    return ui.context.client.layout


# --- the form that asks for a prompt's variables -----------------------------------------------------------------


async def ask_values(
    prompt: SavedPrompt, needed: list[Variable], values: dict[str, str], *, ok_text: str
) -> dict[str, str] | None:
    """Ask for the variables a prompt needs. Returns every value typed, or ``None`` if cancelled."""
    with _on_page(), ui.dialog() as dialog, ui.card().classes("w-[36rem] max-w-full"):
        ui.label(f"/{prompt.name}").classes("text-h6")
        if prompt.description:
            ui.label(prompt.description).classes("text-caption lr-muted")
        fields: dict[str, ui.textarea] = {}
        for index, variable in enumerate(needed):
            field = (
                ui.textarea(
                    variable.name,
                    value=values.get(variable.name, ""),
                    placeholder=variable.default or "",
                )
                .props("outlined autogrow" + (" autofocus" if index == 0 else ""))
                .classes("w-full")
                .mark(f"prompt-var-{variable.name}")
            )
            field.props["hint"] = (
                "Needed" if variable.required else f"Optional (otherwise: {variable.default})"
            )
            fields[variable.name] = field

        def submit() -> None:
            typed = {name: field.value or "" for name, field in fields.items()}
            absent = [v.name for v in needed if v.required and not typed[v.name].strip()]
            if absent:
                ui.notify(f"Fill in: {', '.join(absent)}", type="warning")
                return
            dialog.submit(typed)

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=lambda: dialog.submit(None)).props("flat").mark(
                "dialog-cancel"
            )
            ui.button(ok_text, on_click=submit).props("color=primary").mark("dialog-ok")
    result = await dialog
    discard(dialog)
    return result


# --- the picker menu beside the attach button --------------------------------------------------------------------


def build_prompt_menu(
    repo: PromptRepository,
    on_pick: Callable[[SavedPrompt], Awaitable[None]],
    on_manage: Callable[[], Awaitable[None]],
) -> ui.menu:
    """A menu with a search box and the saved prompts; call it inside ``with button:`` so it opens from the button."""
    with ui.menu().props("anchor='top left' self='bottom left'") as menu:
        search = (
            ui.input(placeholder="Search saved prompts")
            .props("dense outlined clearable")
            .classes("w-80 q-ma-xs")
            .mark("prompt-search")
        )

        @ui.refreshable
        def entries() -> None:
            words = (search.value or "").lower().split()
            shown = [
                p
                for p in repo.list_all()
                if all(w in f"{p.name} {p.description} {p.body}".lower() for w in words)
            ]
            if not shown:
                ui.label("No saved prompts match." if words else "No saved prompts yet.").classes(
                    "text-caption lr-muted q-pa-sm"
                )
            for prompt in shown:
                with (
                    ui.item(on_click=lambda p=prompt: pick(p))
                    .props("dense")
                    .classes("lr-prompt-item")
                    .mark(f"prompt-item-{prompt.name}")
                ):
                    with ui.item_section():
                        ui.item_label(f"/{prompt.name}")
                        if prompt.description:
                            ui.item_label(prompt.description).props("caption")

        async def pick(prompt: SavedPrompt) -> None:
            menu.close()
            await on_pick(prompt)

        async def manage() -> None:
            menu.close()
            await on_manage()

        # A plain column that scrolls: a scroll area needs a fixed height, so it would collapse in a menu.
        with ui.column().classes("w-80 gap-0 no-wrap").style("max-height: 18rem; overflow-y: auto"):
            entries()
        ui.separator()
        ui.item("Manage saved prompts...", on_click=manage).props("dense clickable").mark(
            "prompts-manage"
        )
        search.on_value_change(lambda: entries.refresh())

        def opening() -> None:
            search.value = ""  # each time the menu opens it starts with the whole list
            entries.refresh()

        menu.on("before-show", opening)
    return menu


# --- adding and editing a prompt ---------------------------------------------------------------------------------


async def edit_prompt(repo: PromptRepository, prompt: SavedPrompt | None = None) -> bool:
    """The form for a new prompt, or for changing ``prompt``. Returns ``True`` if something was saved."""
    with _on_page(), ui.dialog() as dialog, ui.card().classes("w-[42rem] max-w-full"):
        ui.label("Edit prompt" if prompt else "New prompt").classes("text-h6")
        name = (
            ui.input("Name", value=prompt.name if prompt else "", prefix="/")
            .props("outlined dense autofocus")
            .classes("w-full")
            .mark("prompt-name")
        )
        name.props["hint"] = "What you type to use it, for example /summarise"
        description = (
            ui.input("Description (optional)", value=prompt.description if prompt else "")
            .props("outlined dense")
            .classes("w-full")
            .mark("prompt-description")
        )
        body = (
            ui.textarea("Text", value=prompt.body if prompt else "")
            .props("outlined autogrow input-style='min-height: 8rem; max-height: 18rem'")
            .classes("w-full")
            .mark("prompt-body")
        )
        ui.label(
            "Write {{name}} where something is filled in each time, or {{name:default}} where it is optional. "
            "Whatever you type after /name fills the first one that is needed."
        ).classes("text-caption lr-muted")
        send_now = ui.switch("Send at once", value=prompt.send_now if prompt else False).mark(
            "prompt-send-now"
        )
        ui.label(
            "Off: the text goes in the message box so you can check it first. On: it is sent as soon as it is chosen."
        ).classes("text-caption lr-muted")

        def save() -> None:
            try:
                if prompt is None:
                    repo.add(
                        name.value or "",
                        body.value or "",
                        description=description.value or "",
                        send_now=bool(send_now.value),
                    )
                else:
                    repo.update(
                        prompt.id,
                        name.value or "",
                        body.value or "",
                        description=description.value or "",
                        send_now=bool(send_now.value),
                    )
            except PromptError as error:
                ui.notify(str(error), type="negative")
                return
            dialog.submit(True)

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat").mark(
                "dialog-cancel"
            )
            ui.button("Save", on_click=save).props("color=primary").mark("prompt-save")
    result = await dialog
    discard(dialog)
    return bool(result)


# --- the Settings screen -----------------------------------------------------------------------------------------


def build_prompts(repo: PromptRepository, on_change: Callable[[], None] = lambda: None) -> None:
    """Draw the Saved prompts section into the current container. It acts at once, so it has no Save button."""

    async def add() -> None:
        if await edit_prompt(repo):
            render.refresh()
            on_change()

    async def edit(prompt: SavedPrompt) -> None:
        if await edit_prompt(repo, prompt):
            render.refresh()
            on_change()

    async def delete(prompt: SavedPrompt) -> None:
        if await ask_confirm("Delete prompt", f"Delete /{prompt.name}?"):
            repo.delete(prompt.id)
            render.refresh()
            on_change()

    def export(prompts: list[SavedPrompt], name: str) -> None:
        ui.download.content(write_pack(prompts).encode("utf-8"), name, "application/json")

    def export_all() -> None:
        prompts = repo.list_all()
        if not prompts:
            ui.notify("There are no saved prompts to export.", type="warning")
            return
        export(prompts, f"citraia-prompts-{datetime.now():%Y-%m-%d}.json")

    async def bring_back_starters() -> None:
        added = repo.add_starters()
        ui.notify(
            f"Added {added} starter prompt{'s' if added != 1 else ''}."
            if added
            else "All the starter prompts are already there.",
            type="positive" if added else "info",
        )
        render.refresh()
        on_change()

    async def import_packs(event: MultiUploadEventArguments) -> None:
        for upload in event.files:
            folder = Path(tempfile.mkdtemp(prefix="citraia-upload-"))
            try:
                path = folder / Path(upload.name).name
                await upload.save(path)
                result = import_pack(repo, path.read_text(encoding="utf-8-sig"))
                ui.notify(result.summary, type="positive")
            except (PackError, UnicodeDecodeError) as error:
                message = (
                    str(error)
                    if isinstance(error, PackError)
                    else "That file is not a prompt pack."
                )
                ui.notify(message, type="negative")
            finally:
                shutil.rmtree(folder, ignore_errors=True)
        pack_uploader.reset()
        render.refresh()
        on_change()

    @ui.refreshable
    def render() -> None:
        prompts = repo.list_all()
        if not prompts:
            ui.label(
                "No saved prompts yet. Add one, or bring back the starter prompts below."
            ).classes("text-caption lr-muted")
        for prompt in prompts:
            needs = variables(prompt.body)
            with ui.row().classes("w-full items-center no-wrap gap-2 lr-prompt-row"):
                with ui.column().classes("gap-0 flex-grow").style("min-width: 0"):
                    with ui.row().classes("items-baseline gap-2"):
                        ui.label(f"/{prompt.name}").classes("text-weight-medium")
                        if needs:
                            ui.label(", ".join(v.name for v in needs)).classes(
                                "text-caption lr-muted"
                            )
                        if prompt.send_now:
                            ui.label("sends at once").classes("text-caption lr-warn")
                    ui.label(prompt.description or prompt.body).classes(
                        "text-caption lr-muted ellipsis"
                    )
                ui.button(icon="edit", on_click=lambda p=prompt: edit(p)).props(
                    "flat dense round"
                ).tooltip("Edit").mark(f"prompt-edit-{prompt.name}")
                ui.button(
                    icon="download",
                    on_click=lambda p=prompt: export([p], f"citraia-prompt-{p.name}.json"),
                ).props("flat dense round").tooltip("Export this prompt")
                ui.button(icon="delete", on_click=lambda p=prompt: delete(p)).props(
                    "flat dense round color=negative"
                ).tooltip("Delete").mark(f"prompt-delete-{prompt.name}")

    with ui.column().classes("w-full gap-2"):
        ui.label(
            "Reusable messages for any chat. Use the bookmark button beside the message box, or type / and the "
            "prompt's name."
        ).classes("text-caption lr-muted")
        ui.button("Add prompt", icon="add", on_click=add).props("color=primary").mark("prompt-add")
        render()
        with ui.row().classes("w-full items-center gap-2 q-mt-sm"):
            ui.button(
                "Add starter prompts", icon="auto_awesome", on_click=bring_back_starters
            ).props("outline").mark("prompt-starters")
            ui.label(
                "Brings back any starter that was deleted. Nothing you wrote is changed."
            ).classes("text-caption lr-muted")
        ui.label("Prompt packs").classes("text-weight-medium q-mt-md")
        ui.label(
            "Save every prompt to a file, or bring in a file saved earlier (from this or another copy of Citraia). "
            "A name that is already used is skipped."
        ).classes("text-caption lr-muted")
        ui.button("Export prompts", icon="download", on_click=export_all).props("outline").mark(
            "prompt-export"
        )
        pack_uploader = (
            ui.upload(
                on_multi_upload=import_packs,
                multiple=False,
                auto_upload=True,
                max_file_size=MAX_PACK_BYTES,
                label="Import: drop a prompt pack (.json) here or click to choose",
            )
            .props("accept=.json flat bordered")
            .classes("w-full")
            .mark("prompt-import")
        )
