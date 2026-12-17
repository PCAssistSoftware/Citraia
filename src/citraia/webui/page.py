"""The chat page: header, chat list, messages, stats panel and the message box.

How NiceGUI works, in short:

* You describe the page in Python by creating widgets (``ui.label``, ``ui.button``...). NiceGUI turns that
  into a web page, and keeps a live connection to the browser. When Python changes a widget
  (``label.text = "..."``) the browser updates by itself; when the user clicks, your Python handler runs.
* Every browser tab gets its **own page**: ``index`` runs once per tab, so each tab has its own
  ``ChatPage`` object, its own conversation and its own state. (Blazor Server works the same way.)
* Handlers may be ``async``. While one handler is waiting (for the model, say) the app keeps serving
  every other tab and button.

Python ideas used here: a class that owns a page's state; ``asyncio.create_task`` and task cancellation (the
Stop button); ``try / except / else / finally``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
import time
import weakref
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from nicegui import Client, ui

from citraia.attachments import (
    ACCEPT,
    Attachment,
    AttachmentError,
    attached_url,
    attachments_dir,
    prepare,
)
from citraia.chats import (
    CONTINUE_PROMPT,
    ChatSession,
    Conversation,
    Reply,
    SteeringApplied,
    StoredMessage,
    ToolFinished,
    ToolStarted,
    build_system_prompt,
    format_duration,
)
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.events import RequestStats, TextDelta
from citraia.lemonade.models import ModelInfo, loaded_context_sizes
from citraia.lemonade.selection import (
    ModelSelectionError,
    default_is_missing,
    pick_chat_model,
)
from citraia.modules import (
    ImagesModule,
    KnowledgeModule,
    McpModule,
    SchedulerModule,
    SpeechModule,
)
from citraia.modules.knowledge import OPTION_KEY as KNOWLEDGE_OPTION
from citraia.modules.memory import MemoryModule
from citraia.modules.plan import PLAN_TOOL, plan_from_arguments
from citraia.modules.tool import ToolError
from citraia.prompts import SavedPrompt, fill, missing, variables
from citraia.webui import slash
from citraia.webui.auth import log_out, login_enabled
from citraia.webui.avatar import Avatar
from citraia.webui.brand import wordmark_html
from citraia.webui.bubbles import (
    AssistantBubble,
    add_command_note,
    add_date_divider,
    add_summary_marker,
    add_user_message,
    user_view,
    view_for,
)
from citraia.webui.context import AppContext, get_context
from citraia.webui.dialogs import ask_confirm, ask_image_size, ask_tool_approval
from citraia.webui.dictation import MIC_JS, DictationButton, join_dictation
from citraia.webui.inspectors import (
    show_logs,
    show_system_prompt,
    show_tools_sent,
    show_turn_context,
)
from citraia.webui.model_ui import (
    GroupedSelect,
    add_group_styling,
    fill_model_select,
    is_header,
    show_context_breakdown,
    show_model_details,
)
from citraia.webui.prompts_ui import ask_values, build_prompt_menu
from citraia.webui.settings_dialog import open_settings
from citraia.webui.settings_sections import ModelChoices
from citraia.webui.sidebar import ChatList
from citraia.webui.stats import SessionTotals, StatsPanel
from citraia.webui.styles import CSS, JS, SEARCH_JS
from citraia.webui.usage_dialog import show_usage
from citraia.webui.voice_out import (
    VOICE_JS,
    ReadAloud,
    SpeechStream,
    pieces_for,
    reading_enabled,
)

logger = logging.getLogger(__name__)

HEALTH_POLL_SECONDS = 20

# theme setting -> (what NiceGUI's dark mode wants, icon for the toolbar button, next theme in the cycle)
THEMES: dict[str, tuple[bool | None, str, str]] = {
    "system": (None, "brightness_auto", "light"),
    "light": (False, "light_mode", "dark"),
    "dark": (True, "dark_mode", "system"),
}


class ChatPage:
    def __init__(self, context: AppContext, client: Client) -> None:
        self.context = context
        self.client = client
        self.conversation = Conversation(
            client=context.client,
            repo=context.repo,
            system_prompt=build_system_prompt(context.settings),
            model="",
            tools=context.modules,
            context=context.modules,
            max_rounds=context.settings.modules.max_tool_rounds,
            compaction_percent=context.settings.assistant.compaction_percent,
            compaction_keep_turns=context.settings.assistant.compaction_keep_turns,
        )
        self.conversation.time_awareness = True  # the model is always told the real date and time
        self.conversation.max_output_tokens = context.settings.assistant.max_reply_tokens
        ui_settings = context.settings.ui
        self.avatar = Avatar(
            ui_settings.avatar_enabled, ui_settings.avatar_cat, ui_settings.avatar_style
        )
        self.stats_panel = StatsPanel(
            modules=lambda: context.modules.modules if context.modules else (),
            on_tab_change=self._stats_tab_changed,
            server_stats=context.client.system_stats,
        )
        self.totals = SessionTotals()
        self._last_stats: RequestStats | None = None
        self._context_tokens: int | None = None
        self._context_window: int | None = None
        self._chat_models: list[str] = []
        self._models: list[
            ModelInfo
        ] = []  # every downloaded model, for the picker and the details popup
        self._model_choices = ModelChoices()  # for the drop-downs in Settings
        self._context_windows: dict[str, int] = {}
        self._healthy = False
        self._busy = False
        self._bubbles: weakref.WeakValueDictionary[str, AssistantBubble] = (
            weakref.WeakValueDictionary()
        )  # by voice id, so the player can tell a bubble its answer is being read
        self._delivered_note: str | None = (
            None  # a queued message the assistant has just been given
        )
        self._picker_followed = (
            False  # the picker is showing a watched scheduled run's model (read-only)
        )
        self._model_told: set[str] = (
            set()
        )  # model problems already shown on this page: each is said once
        self._task: asyncio.Task | None = None
        self._replying = (
            False  # a chat reply is running (not a picture being drawn), so it can be interrupted
        )
        self._interrupt_message: str | None = (
            None  # what to send as soon as the interrupted reply has ended
        )
        self._sending_interruption = False
        self._continuable: AssistantBubble | None = (
            None  # the newest reply that has a Continue button
        )
        self._last_day: date | None = None
        self._ignore_model_change = False
        # An image model picked in the model list: what you type is then drawn, not chatted about. The chat model
        # stays as it was, so picking a chat model again carries on where the chat left off.
        self._image_model: str | None = None
        self._ignore_kb_change = False
        self._pending: Attachment | None = (
            None  # a picture or document waiting to go with the next message
        )
        self._allowed_tools: set[str] = set()  # tools the user allowed for the rest of this chat
        scheduler = self._module(SchedulerModule)
        self._runs_seen = scheduler.runs_finished if scheduler else 0
        self._starts_seen = scheduler.runs_started if scheduler else 0
        self._stop_following: Callable[[], None] | None = (
            None  # set while watching a running job's chat
        )
        self.conversation.approve = self._approve_tool
        self.commands = slash.SlashCommands(
            client=context.client,
            modules=context.modules,
            base_url=context.settings.lemonade.base_url,
            current_model=lambda: self.conversation.model,
            memory=self._memory_module,
            new_chat=self._new_chat,
            switch_model=self._switch_model_by_command,
            prompts=context.prompts.list_all,
        )

    # --- building the page -------------------------------------------------------------------------------

    async def build(self) -> None:
        ui.add_css(CSS)
        ui.add_head_html(JS)
        ui.add_head_html(MIC_JS)
        ui.add_head_html(VOICE_JS)
        ui.add_head_html(SEARCH_JS)
        ui.colors(primary="#2F6BFF")
        self.dark = ui.dark_mode(THEMES[self.context.settings.ui.theme][0])

        self._build_header()
        self._build_drawers()
        self.messages = ui.column().classes("lr-column gap-3 q-pa-md")
        with self.messages:
            self._empty_hint()
        self._build_footer()
        ui.timer(HEALTH_POLL_SECONDS, self._poll_health)
        ui.timer(5, self._check_scheduled_runs)
        ui.timer(1.5, self._update_job_note)

        await (
            self.client.connected()
        )  # wait until the browser is really there before doing slow work
        await self._startup()

    def _build_header(self) -> None:
        with ui.header().props("bordered").classes("items-center gap-2 q-px-sm"):
            ui.button(icon="menu", on_click=lambda: self.left.toggle()).props("flat dense round")
            self.model_select = (
                GroupedSelect({}, on_change=self._model_selected)
                .props("dense outlined options-dense behavior=menu")
                .classes("w-64 gt-xs")
                .mark("model-select")
            )
            add_group_styling(self.model_select)
            self.model_info_button = ui.button(icon="info_outline", on_click=self._show_model_info)
            self.model_info_button.props("flat dense round").classes("gt-xs").mark("model-info")
            self.model_info_button.tooltip("Model details")
            with ui.row().classes("items-center no-wrap gap-1") as self.loading_row:
                ui.spinner(size="sm")
                self.loading_label = ui.label().classes("text-caption")
            # One line that is cut off with "..." if it is long (the whole text is in the tooltip), and left out on a
            # narrow window, where it would push the header's buttons onto a second row.
            self.job_note = ui.label().classes("text-caption lr-muted gt-sm lr-one-line")
            self.job_note.style("max-width: 28rem").mark("job-running-note")
            # element.tooltip() returns the element itself, so keep the tooltip to change its text later.
            with self.job_note:
                self.job_note_tip = ui.tooltip("").mark("job-running-tip")
            self.job_note.set_visibility(False)
            self.loading_row.set_visibility(False)
            # The middle of the header: a chat's own title, or, while there is no named chat (at start-up and on a new
            # chat), the Citraia logo and name. _update_title swaps between the two.
            self.title = (
                ui.label("")
                .classes("text-subtitle1 text-weight-medium ellipsis flex-grow text-center q-mx-sm")
                .style(
                    "min-width: 0"
                )  # lets a long title shrink to an ellipsis instead of pushing the buttons out
            )
            self.title_brand = ui.row().classes("flex-grow justify-center q-mx-sm").mark("brand")
            with self.title_brand:
                ui.html(wordmark_html(26), sanitize=False)
            self.title.set_visibility(False)

            self.health_button = ui.button(on_click=self._poll_health).props("flat dense no-caps")
            with self.health_button:
                self.health_dot = ui.icon("circle", size="xs")
                self.health_text = ui.label().classes("gt-sm q-ml-xs")
            self._show_health(False)

            ui.button(
                icon="manage_search", on_click=lambda: ui.run_javascript("lrFind.toggle()")
            ).props("flat dense round").tooltip("Find in this chat (Ctrl+F)").mark("find-in-chat")
            self.theme_button = ui.button(on_click=self._cycle_theme).props("flat dense round")
            self.theme_button.tooltip("Light / dark / follow the system").mark("theme")
            self._apply_theme_icon()
            ui.button(icon="settings", on_click=lambda: self._open_settings()).props(
                "flat dense round"
            ).tooltip("Settings").mark("settings")
            ui.button(icon="insights", on_click=lambda: self.right.toggle()).props(
                "flat dense round"
            ).tooltip("Stats / Modules")
            if (
                login_enabled()
            ):  # only when a password is set: otherwise there is nothing to log out of
                ui.button(icon="logout", on_click=log_out).props("flat dense round").tooltip(
                    "Log out"
                ).mark("logout")

    def _build_drawers(self) -> None:
        # value=None means "open only when the window is wide enough"; on a phone both start closed and the
        # header buttons open them over the page. (value=True would force them open, overlapping each other.)
        ui_settings = self.context.settings.ui
        self.left = ui.left_drawer(value=None, bordered=True).props(
            f"width={ui_settings.left_panel_width} breakpoint=900"
        )
        with self.left:
            # The cat sits at the top of the chat list or of the stats panel (Settings > Interface).
            self.avatar_left = ui.column().classes("w-full gap-0 shrink-0")
            self.chat_list = ChatList(
                self.context,
                current_id=lambda: (
                    self.conversation.session.id if self.conversation.session else None
                ),
                on_new=self._new_chat,
                on_open=self._open_chat,
                on_changed=self._chat_changed,
                on_deleted=self._chat_deleted,
                on_open_match=self._open_chat_at,
            )
            self.chat_list.build()
        self.right = ui.right_drawer(value=None, bordered=True).props(
            f"width={ui_settings.right_panel_width} breakpoint=1200"
        )
        ui.on(
            "lr_resize", self._panel_resized, throttle=0.05
        )  # sent by the drag handles (see styles.py)
        with self.right:
            self.avatar_right = ui.column().classes("w-full gap-0 shrink-0")
            # The numbers at the top, the "what is the model given?" buttons pinned to the bottom of the panel.
            with (
                ui.column()
                # self-start/shrink-0: be as tall as the content, not squeezed to the drawer's height, so the sticky
                # Stats / Modules switch at the top stays in view for the whole length of a long list
                .classes("w-full no-wrap gap-0 self-start shrink-0")
                .style("min-height: calc(100vh - 15rem)")
            ):
                self.stats_panel.build()
                ui.space()
                ui.separator()
                with ui.column().classes("w-full gap-0 q-pt-xs items-start") as self.view_buttons:
                    for label, icon, handler, marker in (
                        ("View system prompt", "article", self._view_prompt, "view-prompt"),
                        (
                            "View turn context",
                            "playlist_add",
                            self._view_turn_context,
                            "view-turn-context",
                        ),
                        ("View tools sent", "construction", self._view_tools, "view-tools"),
                        ("View logs", "receipt_long", self._view_logs, "view-logs"),
                        ("View usage", "bar_chart", self._view_usage, "view-usage"),
                    ):
                        ui.button(label, icon=icon, on_click=handler).props(
                            "flat dense no-caps"
                        ).mark(marker)
                with ui.column().classes("w-full gap-0 q-pt-xs items-start") as self.manage_buttons:
                    ui.button(
                        "Manage in Settings",
                        icon="settings",
                        on_click=lambda: self._open_settings("modules"),
                    ).props("flat dense no-caps").mark("manage-modules")
                self.manage_buttons.set_visibility(False)
        with self._avatar_slot():
            self.avatar.build()

    def _avatar_slot(self) -> ui.element:
        return (
            self.avatar_right
            if self.context.settings.ui.avatar_position == "right"
            else self.avatar_left
        )

    def _panel_resized(self, event) -> None:
        """A drag handle moved: set that panel's width (kept within sensible limits) and remember it when the drag ends."""
        side, width = event.args["side"], int(event.args["width"])
        ui_settings = self.context.settings.ui
        if side == "left":
            ui_settings.left_panel_width = width = max(200, min(560, width))
            self.left.props(f"width={width}")
        else:
            ui_settings.right_panel_width = width = max(220, min(520, width))
            self.right.props(f"width={width}")
        if event.args.get("done"):
            self.context.save_settings()

    def _stats_tab_changed(self, tab: str) -> None:
        """The Modules tab swaps the "view" buttons for a way into Settings."""
        self.view_buttons.set_visibility(tab == "stats")
        self.manage_buttons.set_visibility(tab == "modules")

    def _build_footer(self) -> None:
        # One centred column holds everything (the footer itself lays its children out in a row).
        with (
            ui.footer().classes("items-end justify-center"),
            ui.column().classes("lr-column no-wrap gap-0"),
        ):
            # What is attached to the next message: a small picture or a file chip, with a way to remove it.
            self.attach_row = ui.row().classes("w-full items-center no-wrap gap-2 q-px-md q-pt-xs")
            self.attach_row.set_visibility(False)
            self.attach_note = ui.label().classes("w-full text-caption text-negative q-px-md")
            self.attach_note.set_visibility(False)
            # A message typed while the assistant is still working: shown here until it is handed over.
            self.queued_row = ui.row().classes("w-full items-center no-wrap gap-2 q-px-md q-pt-xs")
            self.queued_row.set_visibility(False)
            self.queued_row.mark("queued-row")
            with self.queued_row:
                ui.icon("schedule_send", size="xs").props("color=grey")
                self.queued_label = ui.label().classes("text-caption lr-muted ellipsis flex-grow")
                ui.button(icon="close", on_click=self._cancel_queued).props(
                    "flat round dense size=sm"
                ).tooltip("Do not send this").mark("queued-cancel")
            # While a slash command is being typed: the commands that match, to click on.
            self.command_row = ui.column().classes("w-full gap-0 q-px-md q-pt-xs lr-commands")
            self.command_row.set_visibility(False)
            self.command_row.mark("command-suggestions")
            with ui.row().classes("w-full items-end no-wrap q-px-sm q-pt-xs lr-composer"):
                # Saved prompts: a searchable list that puts the chosen prompt's text in the message box.
                self.prompts_button = ui.button(icon="bookmarks")
                self.prompts_button.props("flat round dense").tooltip("Saved prompts").mark(
                    "prompts-button"
                )
                with self.prompts_button:
                    build_prompt_menu(
                        self.context.prompts,
                        self._use_saved_prompt,
                        lambda: self._open_settings("prompts"),
                    )
                self.upload = (
                    ui.upload(
                        on_multi_upload=self._on_upload,
                        auto_upload=True,
                        multiple=False,
                        max_file_size=25_000_000,
                        on_rejected=lambda: self._show_attach_error(
                            "That file is too large (the limit is 25 MB)."
                        ),
                    )
                    .props(f"accept={ACCEPT}")
                    .classes("hidden")
                )
                self.mic = DictationButton(
                    self._dictated,
                    get_text=lambda: self.input.value or "",
                    set_text=self._set_dictation,
                    live=lambda: self.context.settings.modules.speech.live,
                    on_recording=self._mic_changed,
                )
                self.mic.set_visible(self._speech_on())
                self.voice = ReadAloud(self._voice_changed)
                self.attach_button = ui.button(
                    icon="attach_file", on_click=lambda: self.upload.run_method("pickFiles")
                )
                self.attach_button.props("flat round dense").tooltip(
                    "Attach a picture or a document"
                ).mark("attach")
                # Which knowledge base answers this chat (as in the other editions); hidden while that module is off.
                self.kb_select = (
                    ui.select({"": "No knowledge base"}, value="", on_change=self._kb_selected)
                    .props("dense outlined options-dense")
                    .classes("w-48 gt-xs")
                    .mark("kb-select")
                )
                self.kb_select.tooltip("Knowledge base for this chat")
                self.kb_select.set_visibility(False)
                self.input = (
                    ui.textarea(placeholder="Type a message, or / for commands...")
                    .props("outlined dense autogrow input-style='max-height: 12rem'")
                    .classes("flex-grow lr-composer-input")
                    .mark("message-input")
                )
                # Enter sends; Shift+Enter (and the other modifier keys) still insert a new line.
                self.input.on("keydown.enter.exact.prevent", self._enter_pressed)
                self.input.on("keydown", lambda: self.avatar.brain.typing(), throttle=1.0)
                self.input.on_value_change(self._show_command_suggestions)
                self.input.on_value_change(self._update_interrupt_button)
                self.interrupt_button = ui.button(icon="bolt", on_click=self._interrupt_clicked)
                self.interrupt_button.props("round outline color=primary").classes(
                    "lr-composer-interrupt"
                ).mark("interrupt")
                self.interrupt_button.set_visibility(False)
                with self.interrupt_button:
                    ui.tooltip("Interrupt: stop this reply and send your message now")
                self.send_button = ui.button(icon="arrow_upward", on_click=self._send_clicked)
                self.send_button.props("round color=primary").classes("lr-composer-send").mark(
                    "send"
                )
                with self.send_button:  # one tooltip whose words change, never a new one per reply
                    self.send_tip = ui.tooltip("Send (Enter)").mark("send-tip")
                # How full the model's memory is: a ring beside the Send button with the percentage inside. Hover
                # for the exact numbers; click for the full breakdown.
                self.context_ring = ui.circular_progress(
                    value=0, min=0, max=100, size="2.6rem", show_value=False
                )
                self.context_ring.props("thickness=0.18 track-color=grey-4 instant-feedback")
                self.context_ring.classes("cursor-pointer self-center")
                self.context_ring.on("click", self._show_context_breakdown)
                self.context_ring.mark("context-meter")
                with self.context_ring:
                    self.context_percent = ui.label("").classes("lr-ring-text")
                    self.context_tip = ui.tooltip("").mark("context-tip")
                self.context_ring.set_visibility(False)

    def _empty_hint(self, *, running: bool = False) -> None:
        self.hint = ui.column().classes("w-full items-center q-pa-xl gap-1")
        with self.hint:
            if running:
                ui.spinner(size="xl")
                ui.label("This scheduled job is still running").classes("text-subtitle1")
                ui.label(
                    "Its answer appears here when it finishes. You can carry on with other chats meanwhile."
                ).classes("text-caption lr-muted")
                return
            ui.icon("chat_bubble_outline", size="xl").classes("lr-muted")
            ui.label("Start a conversation").classes("text-subtitle1")
            ui.label("Your chat is saved when the first reply arrives.").classes(
                "text-caption lr-muted"
            )

    # --- start-up: model, health, the latest chat ------------------------------------------------------------

    async def _startup(self) -> None:
        self.context.repo.prune_empty_folders()  # folders left empty by an earlier version or a crash
        self.chat_list.render.refresh()
        await self._refresh_lemonade(announce_problems=True)
        # (a scheduled run that is still going is skipped: it is empty until it finishes)
        if latest := next(
            (s for s in self.context.repo.list_sessions() if "running" not in s.tags), None
        ):
            self._open_chat(latest)
        self._refresh_kb_select()  # also when there is no chat to open yet

    async def _refresh_lemonade(self, *, announce_problems: bool) -> None:
        """Ask Lemonade who it is, pick the model, and load it if needed."""
        client = self.context.client
        try:
            health = await client.health()
            models = await client.list_models()
        except LemonadeError as error:
            if self._gone():
                return
            self._show_health(False)
            self.avatar.brain.set_model_ready(False)
            if announce_problems:
                ui.notify(str(error), type="negative", multi_line=True, close_button="✕")
            return
        if (
            self._gone()
        ):  # the tab was closed or reloaded while Lemonade was answering: nothing left to update
            return
        self._show_health(health.is_ok)
        loaded = {m.model_name for m in health.all_models_loaded}
        self.avatar.brain.set_model_ready(
            bool(self.conversation.model) and self.conversation.model in loaded
        )

        self._models = list(models)
        self._chat_models = [m.id for m in models if m.category == "chat"]
        self._model_choices = ModelChoices(
            chat=self._chat_models,
            embedding=[m.id for m in models if m.category == "embedding"],
            image=[m.id for m in models if m.category == "image"],
            transcription=[m.id for m in models if m.is_transcription],
            realtime=[m.id for m in models if m.is_realtime],
            speech_out=[m.id for m in models if m.is_tts],
        )
        # What a loaded model was started with wins over its largest size.
        self._context_windows = {
            **{m.id: m.context_window for m in models if m.context_window},
            **loaded_context_sizes(health),
        }
        if self.conversation.model:  # already chosen on an earlier check: just keep the list fresh
            self._set_model_options(self._picked())
            return

        default = self.context.settings.lemonade.chat_model
        try:
            model = pick_chat_model("", health, models, default=default)
        except ModelSelectionError as error:
            # This check runs again at every health poll while no model is chosen, so say it once, not every time.
            self._tell_once(str(error), type="negative")
            self._set_model_options("")
            return
        if default_is_missing(default, models):
            self._tell_once(
                f"Your default model '{default}' is no longer on this Lemonade, so {model} is being used. Pick "
                "another from the model list, or change the default in Settings > Lemonade.",
                type="warning",
            )
        self.conversation.model = model
        self._set_model_options(model)
        if model not in loaded:
            await self._load_model(model)
        else:
            self.avatar.brain.set_model_ready(True)
        self._update_context_label()

    def _tell_once(self, message: str, *, type: Literal["negative", "warning"]) -> None:
        """Show a notice unless this page has already shown exactly this one."""
        if message in self._model_told:
            return
        self._model_told.add(message)
        ui.notify(message, type=type, multi_line=True, close_button="✕", timeout=15000)

    def _gone(self) -> bool:
        """Has this page been closed? Updating a widget of a closed page makes NiceGUI log an error."""
        return self.model_select.is_deleted or self.client.id not in Client.instances

    def _set_model_options(self, current: str) -> None:
        if self._gone():
            return
        # set_options(..., value=) would fire on_change; the flag tells _model_selected to ignore it.
        self._ignore_model_change = True
        fill_model_select(self.model_select, self._models, current)
        self._ignore_model_change = False

    async def _load_model(self, name: str) -> None:
        """Load a model with an honest stopwatch: Lemonade reports no load progress, so we show elapsed seconds."""
        started = time.monotonic()
        self.loading_row.set_visibility(True)
        load = asyncio.create_task(self.context.client.load_model(name))
        try:
            while not load.done():
                if not self._gone():  # the load carries on even if the tab is closed meanwhile
                    self.loading_label.text = (
                        f"Loading {name}... {int(time.monotonic() - started)}s"
                    )
                await asyncio.wait({load}, timeout=1)
            await load  # re-raises LemonadeError if the load failed
            await self._learn_loaded_sizes()
            if not self._gone():
                self.avatar.brain.set_model_ready(True)
        except LemonadeError as error:
            if not self._gone():
                ui.notify(str(error), type="negative", multi_line=True, close_button="✕")
        finally:
            if not self._gone():
                self.loading_row.set_visibility(False)

    async def _learn_loaded_sizes(self) -> None:
        """Note the context size a model was just loaded with, without waiting for the next health check."""
        try:
            health = await self.context.client.health()
        except LemonadeError:
            return  # the next health check will pick it up
        self._context_windows.update(loaded_context_sizes(health))

    def _running_jobs(self) -> list:
        """The scheduled runs going now (empty when the Scheduler module is off or idle)."""
        module = self._module(SchedulerModule)
        return module.live.running() if module is not None else []

    def _update_job_note(self) -> None:
        """Beside the model picker: which scheduled job is running, and with which model."""
        if self._gone():
            return
        runs = self._running_jobs()
        self.avatar.brain.job_running(bool(runs))  # a job is work too: wake the avatar for it
        if not runs:
            self.job_note.set_visibility(False)
            return
        text = "Job running: " + ", ".join(
            f"{run.name or 'scheduled job'} ({run.model or 'choosing a model'})" for run in runs
        )
        self.job_note.text = text
        self.job_note_tip.text = text
        self.job_note.set_visibility(True)

    async def _ok_to_switch_while_jobs_run(self, name: str) -> bool:
        """Loading another model can push a running job's model out of Lemonade's memory, so ask first.

        Picking the model the job itself is using needs no question. Nothing is blocked: Lemonade may have room for
        both, which this app cannot know.
        """
        others = [run for run in self._running_jobs() if run.model != name]
        if not others:
            return True
        using = "; ".join(
            f"{run.name or 'A scheduled job'} is using {run.model or 'a model'}" for run in others
        )
        return await ask_confirm(
            "A scheduled job is running",
            f"{using}. Loading {name} may stop it. Switch anyway?",
            ok_text="Switch anyway",
        )

    def _show_followed_model(self, model: str) -> None:
        """While you watch a running job, the picker shows the job's model and cannot be changed."""
        self._picker_followed = True
        self._set_model_options(model or self._picked())
        self.model_select.disable()

    def _end_followed_model(self) -> None:
        """Back to your own model (safe to call when nothing was being followed)."""
        if not self._picker_followed:
            return
        self._picker_followed = False
        self._set_model_options(self._picked())
        if not self._busy:
            self.model_select.enable()

    def _picked(self) -> str:
        """What the model list shows: the image model if one is picked, otherwise the chat model."""
        return self._image_model or self.conversation.model

    def _is_image_model(self, name: str) -> bool:
        return any(m.id == name and m.category == "image" for m in self._models)

    def _show_drawing_mode(self) -> None:
        self.input.props(
            f"placeholder='{'Describe the picture to draw...' if self._image_model else 'Type a message, or / for commands...'}'"
        )

    async def _model_selected(self, event) -> None:
        name = event.value
        if self._ignore_model_change or not name or name == self._picked():
            return
        # While a running job is being watched the picker is read-only and shows the job's model. The change that puts
        # that model there reaches this handler a moment later, after ``_ignore_model_change`` has been switched off
        # again (NiceGUI runs an async handler as a separate task), so it is recognised by the flag and by being
        # out of date: the box no longer shows the value this event carries.
        if self._picker_followed or name != self.model_select.value:
            return
        if is_header(name) or not await self._switch_model(name):
            self._set_model_options(self._picked())  # the picker goes back to what it was

    async def _switch_model(self, name: str) -> bool:
        """Use another model (chat, or an image model for drawing). ``False`` when it did not switch."""
        if self._busy:
            ui.notify("Wait for the current reply to finish first.", type="warning")
            return False
        if not self._is_image_model(name) and not await self._ok_to_switch_while_jobs_run(name):
            return False  # the person said no
        if self._is_image_model(name):
            images = self._module(ImagesModule)
            if images is None or not images.enabled:
                ui.notify(
                    "Switch the Images module on in Settings > Modules to draw pictures.",
                    type="warning",
                )
                return False
            self._image_model = name
            self._show_drawing_mode()  # the message box now says "Describe the picture to draw..."
            return True
        if self._image_model is not None:
            self._image_model = None
            self._show_drawing_mode()
        self.conversation.model = name
        self.context.settings.lemonade.chat_model = name  # remember the choice for next time
        self.context.save_settings()
        await self._load_model(name)
        self._update_context_label()
        return True

    async def _switch_model_by_command(self, name: str) -> bool:
        """``/model <name>``: switch as the picker would, then show the new choice in the picker."""
        if self._picker_followed:
            ui.notify(
                "You are watching a scheduled job's chat; open another chat first.", type="warning"
            )
            return False
        switched = await self._switch_model(name)
        self._set_model_options(self._picked())
        return switched

    # --- health ----------------------------------------------------------------------------------------------

    async def _poll_health(self) -> None:
        if self._busy:
            return
        await self._refresh_lemonade(announce_problems=False)

    def _show_health(self, healthy: bool) -> None:
        self._healthy = healthy
        self.health_dot.props(f"color={'positive' if healthy else 'negative'}")
        self.health_text.text = "Lemonade healthy" if healthy else "Lemonade unreachable"

    # --- chats: open, new, changed, deleted --------------------------------------------------------------------

    def _new_chat(self) -> None:
        if self._busy:
            ui.notify("Wait for the current reply to finish first.", type="warning")
            return
        if not self.conversation.is_saved:
            # Nothing to reset: this already is a new chat. Say so, or the button looks as if it did nothing.
            ui.notify("This is already a new chat.", timeout=1500)
            self.input.run_method("focus")
            return
        self._unfollow()
        self._allowed_tools.clear()
        self.voice.stop()
        self.conversation.new()
        self._show_messages([])
        self._reset_stats(None)
        self.chat_list.render.refresh()
        self._update_title()

    def _open_chat_at(self, session: ChatSession, message_id: int, search: str) -> None:
        """Open a chat from a search result: scroll to the message that matched and mark the words in it."""
        self._open_chat(session, jump_to=message_id, search=search)

    def _open_chat(
        self, session: ChatSession, *, jump_to: int | None = None, search: str = ""
    ) -> None:
        if self._busy:
            ui.notify("Wait for the current reply to finish first.", type="warning")
            return
        self._unfollow()
        self._allowed_tools.clear()
        self.voice.stop()
        messages = self.conversation.open(session)
        self._show_messages(messages, running="running" in session.tags)
        if "running" in session.tags:
            self._follow_live(session)
        self._reset_stats(messages)
        self.chat_list.render.refresh()
        self._update_title()
        if jump_to is not None:
            ui.run_javascript(f"lrJumpTo({jump_to}, {json.dumps(search.split())})")
        else:
            ui.run_javascript("lrClearHighlight(); lrScrollDown(true)")

    def _chat_changed(self) -> None:
        self.conversation.refresh_session()
        self._update_title()

    def _chat_deleted(self, session_id: str) -> None:
        if self.conversation.session and self.conversation.session.id == session_id:
            self._new_chat()

    def _update_title(self) -> None:
        session = self.conversation.session
        self.title.text = session.title if session else ""
        self.title.set_visibility(
            session is not None
        )  # a saved chat shows its title, anything else the logo
        self.title_brand.set_visibility(session is None)
        self._refresh_kb_select()

    def _show_messages(self, messages: list[StoredMessage], *, running: bool = False) -> None:
        """Replace everything in the message area with the given stored messages.

        ``running`` is for a scheduled job's chat while the job is still working (it has no messages yet).
        """
        self.messages.clear()
        self._last_day = None
        thinking_open = self.context.settings.ui.thinking_open_by_default
        with self.messages:
            if not any(m.role in ("user", "assistant") for m in messages):
                self._empty_hint(running=running)
            # A reply that used tools is stored as several messages (assistant, tool results, assistant...).
            # They all belong to one bubble, which ends when the next user message begins.
            bubble: AssistantBubble | None = None
            for message in messages:
                if message.role == "user":
                    bubble = None
                    self._divider_if_new_day(message.created_at)
                    view = user_view(message.content)
                    add_user_message(view.text, message.created_at, view, message.id)
                elif message.role == "assistant":
                    if bubble is None:
                        self._divider_if_new_day(message.created_at)
                        bubble = self._new_bubble(
                            thinking_open=thinking_open, created_at=message.created_at
                        )
                    bubble.mark_message(message.id)
                    bubble.show_stored(message)
                elif message.role == "tool" and bubble is not None:
                    bubble.show_stored_tool_result(message)
                summary_ends_here = (
                    self.conversation.session is not None
                    and message.id == self.conversation.session.summary_upto
                )
                if (
                    summary_ends_here
                ):  # everything above this line is only sent to the model as a summary
                    add_summary_marker(self.conversation.session.summary)  # type: ignore[union-attr]
                    bubble = None
        self.stats_panel.set_tool_calls(bubble.tool_chips() if bubble else [])

    def _divider_if_new_day(self, moment) -> None:
        day = moment.astimezone().date()
        if day != self._last_day:
            add_date_divider(moment)
            self._last_day = day

    # --- stats -------------------------------------------------------------------------------------------------

    def _reset_stats(self, messages: list[StoredMessage] | None) -> None:
        """Recompute the totals and the context size from a chat's stored messages."""
        self.totals = SessionTotals()
        last: RequestStats | None = None
        for message in messages or []:
            if message.stats is not None:
                self.totals.add(message.stats)
                last = message.stats
        self._set_last_stats(last)

    def _set_last_stats(self, stats: RequestStats | None) -> None:
        self._last_stats = stats
        self._context_tokens = (stats.prompt_tokens + stats.output_tokens) if stats else None
        self.stats_panel.update(stats, self.totals)
        self._update_context_label()

    def _update_context_label(self) -> None:
        window = self._context_windows.get(self.conversation.model)
        self.conversation.context_window = (
            window  # lets the conversation summarise old messages in time
        )
        shown = self._context_tokens is not None and bool(window)
        self.context_ring.set_visibility(shown)
        if not shown or window is None or self._context_tokens is None:
            self.context_tip.text = ""
            return
        fraction = min(1.0, self._context_tokens / window)
        percent = round(100 * fraction)
        self.context_tip.text = (
            f"Context used: {self._context_tokens:,} / {window:,} tokens ({percent}%). "
            "Click for the breakdown."
        )
        self.context_percent.text = f"{percent}%"
        self.context_ring.value = percent
        self.context_ring.props(
            f"color={'negative' if fraction > 0.9 else 'warning' if fraction > 0.75 else 'primary'}"
        )

    async def _show_model_info(self) -> None:
        await show_model_details(self.context.client, self._models, self._picked())

    async def _show_context_breakdown(self) -> None:
        await show_context_breakdown(
            self.context.client,
            self.conversation,
            window=self._context_windows.get(self.conversation.model),
            tokens_now=self._context_tokens,
            typing=self.input.value or "",
        )

    # --- attachments -----------------------------------------------------------------------------------------

    def _images_folder(self):
        return attachments_dir(self.context.settings_file.parent)

    def _speech_on(self) -> bool:
        speech = self._module(SpeechModule)
        return speech is not None and speech.enabled

    def _reads_every_reply(self) -> bool:
        """Is "read every reply aloud" on (and the Speech module with it)?"""
        return self._speech_on() and self.context.settings.modules.speech.read_aloud

    def _new_bubble(self, **options: Any) -> AssistantBubble:
        """An assistant bubble, with a speaker button when the Speech module is on."""
        bubble = AssistantBubble(
            on_read=self._read_bubble if reading_enabled() else None,
            on_pause=self._pause_bubble if reading_enabled() else None,
            **options,
        )
        self._bubbles[bubble.voice_id] = bubble
        return bubble

    def _read_bubble(self, bubble: AssistantBubble) -> None:
        """The speaker button on an answer: read it aloud, or stop if it is being read now."""
        if self.voice.id == bubble.voice_id:
            self.voice.stop()
            return
        pieces = pieces_for(bubble.answer_text)
        if not pieces:
            ui.notify("There is nothing in this answer to read aloud.", timeout=2500)
            return
        self.voice.begin(bubble.voice_id)
        for piece in pieces:
            self.voice.add(piece)
        self.voice.close()

    def _mic_changed(self, recording: bool) -> None:
        """The microphone went on or off: the avatar listens while it is on."""
        if recording:
            self.avatar.brain.dictation_started()
        else:
            self.avatar.brain.dictation_ended()

    def _pause_bubble(self, bubble: AssistantBubble) -> None:
        """The pause button on an answer being read: hold the voice where it is, or carry on."""
        if self.voice.id == bubble.voice_id:
            self.voice.toggle_pause()

    def _voice_changed(self, kind: str, voice_id: str) -> None:
        """The player started or finished a reading: the avatar and the speaker button follow."""
        if kind == "start":
            self.avatar.brain.voice_started()
        elif kind == "end":
            self.avatar.brain.voice_ended()
        if bubble := self._bubbles.get(voice_id):
            if kind in ("start", "resume", "pause"):
                bubble.set_reading(True, paused=kind == "pause")
            else:
                bubble.set_reading(False)

    def _dictated(self, text: str) -> None:
        """Words from the microphone go into the message box, after anything already typed, ready to edit."""
        if self._gone():
            return
        self.input.value = join_dictation(self.input.value or "", text)
        self.input.run_method("focus")

    def _set_dictation(self, text: str) -> None:
        """Live dictation rewrites the message box as words arrive (drafts are replaced by finished sentences)."""
        if not self._gone():
            self.input.value = text

    async def _on_upload(self, event) -> None:
        """A file was chosen: save it, then read it (a picture is shrunk, a document turned into text)."""
        self._show_attach_error("")
        upload = event.files[0]
        folder = Path(tempfile.mkdtemp(prefix="citraia-attach-"))
        try:
            path = (
                folder / Path(upload.name).name
            )  # .name drops any directory part of the file name
            await upload.save(path)
            try:
                self._pending = await asyncio.to_thread(prepare, path, self._images_folder())
            except AttachmentError as error:
                self._pending = None
                self._show_attach_error(str(error))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            self.upload.reset()
        self._render_pending()

    def _render_pending(self) -> None:
        """Draw the little preview of what is attached (or hide it), and re-check whether Send is allowed."""
        self.attach_row.clear()
        pending = self._pending
        self.attach_row.set_visibility(pending is not None)
        if pending is not None:
            with self.attach_row:
                if pending.is_image and pending.path is not None:
                    ui.image(attached_url(pending.path)).classes("rounded-borders").style(
                        "width: 44px; height: 44px; object-fit: cover"
                    )
                else:
                    ui.icon("attach_file").classes("lr-muted")
                ui.label(pending.name).classes("text-caption ellipsis").style("max-width: 18rem")
                ui.button(icon="close", on_click=self._remove_pending).props(
                    "flat round dense size=sm"
                ).tooltip("Remove the attachment").mark("attach-remove")
        self._update_attach_state()

    def _remove_pending(self) -> None:
        self._pending = None
        self._show_attach_error("")
        self._render_pending()

    def _restore_attachment(self, attachment: Attachment | None) -> None:
        """A message that was not saved goes back into the box, and so does what was attached to it."""
        if attachment is not None:
            self._pending = attachment
            self._render_pending()

    def _show_attach_error(self, message: str) -> None:
        self.attach_note.text = message
        self.attach_note.set_visibility(bool(message))

    def _vision_ok(self) -> bool:
        model = next((m for m in self._models if m.id == self.conversation.model), None)
        return bool(model and model.supports_vision)

    def _attachment_blocked(self) -> bool:
        """A picture is attached but the chosen model cannot see it."""
        return self._pending is not None and self._pending.is_image and not self._vision_ok()

    @staticmethod
    def _vision_warning() -> str:
        return "The selected model doesn't support image input - pick a vision-capable model or remove the attached picture."

    def _update_attach_state(self) -> None:
        """Warn and hold Send back while a picture is attached and the model cannot see it."""
        blocked = self._attachment_blocked()
        if blocked:
            self._show_attach_error(self._vision_warning())
        elif self.attach_note.text == self._vision_warning():
            self._show_attach_error("")
        self.send_button.set_enabled(
            self._busy or not blocked
        )  # the button is also Stop while a reply streams

    # --- sending -------------------------------------------------------------------------------------------------

    async def _enter_pressed(self) -> None:
        """Enter sends; while a reply is being worked on it queues the message instead (and never stops the reply)."""
        if not self._busy:
            await self._send_clicked()
            return
        text = (self.input.value or "").strip()
        if not text:
            return
        if (command := slash.parse(text)) is not None:  # a command is answered now, even mid-reply
            self.input.value = ""
            await self._run_command(text, *command)
            return
        text = slash.unescape(text)
        self.conversation.queue_steering(text)
        self.input.value = ""
        self._delivered_note = None
        self._render_queued()

    def _cancel_queued(self) -> None:
        """The cross on the strip: take back the waiting messages and put them in the box again."""
        waiting = self.conversation.cancel_steering()
        if waiting:
            draft = (self.input.value or "").strip()
            self.input.value = "\n\n".join([*waiting, *([draft] if draft else [])])
        self._render_queued()

    def _render_queued(self) -> None:
        waiting = self.conversation.pending_steering
        if self._delivered_note is not None:
            self.queued_label.text = f"Handed to the assistant: {self._delivered_note}"
        elif waiting:
            self.queued_label.text = (
                f"Queued, goes to the assistant at its next step: {' / '.join(waiting)}"
            )
        self.queued_row.set_visibility(bool(waiting) or self._delivered_note is not None)
        self._update_interrupt_button()

    def _update_interrupt_button(self) -> None:
        """Shown while a reply is running and there is something to interrupt it with: typed, or already queued."""
        has_words = bool((self.input.value or "").strip() or self.conversation.pending_steering)
        self.interrupt_button.set_visibility(self._replying and has_words)

    async def _interrupt_clicked(self) -> None:
        """Stop the reply, keeping what it has done, and send the new message (and any queued ones) straight away."""
        if not self._replying or self._task is None or self._task.done():
            return
        text = (self.input.value or "").strip()
        if text and (command := slash.parse(text)) is not None:  # a command does not stop anything
            self.input.value = ""
            await self._run_command(text, *command)
            return
        words = [*self.conversation.cancel_steering(), *([slash.unescape(text)] if text else [])]
        if not words:
            return
        self._interrupt_message = "\n\n".join(words)
        self.input.value = ""
        self._delivered_note = None
        self._render_queued()
        self.conversation.interrupt()
        self._task.cancel()

    async def _after_turn(self, completed: bool, text: str) -> None:
        """Deal with messages typed while the reply ran: show the ones the assistant was given, send the rest."""
        applied = self.conversation.take_applied_steering()
        unsent = self.conversation.cancel_steering()
        self._delivered_note = None
        self._render_queued()
        kept = completed or self.conversation.turn_kept
        if applied and kept:
            with self.messages:
                now = datetime.now(UTC)
                for note in applied:
                    add_user_message(note, now, view_for(note, None))
        else:
            unsent = [*applied, *unsent]  # the turn did not keep them: nothing is lost
        if self._interrupt_message is not None:
            await self._send_interruption(completed, text, unsent)
            return
        if not unsent:
            return
        draft = (self.input.value or "").strip()
        waiting = "\n\n".join(unsent)
        if completed and not draft:
            self.input.value = waiting
            await self._send_clicked()  # goes through the usual checks (model, picture, drawing)
        else:  # stopped, failed or you are already typing: put it back for you to send when ready
            self.input.value = "\n\n".join([waiting, *([draft] if draft else [])])

    async def _send_interruption(self, completed: bool, text: str, unsent: list[str]) -> None:
        """Send what interrupted the last reply. If that reply was not kept at all, its question goes along again."""
        interrupted, self._interrupt_message = not completed, self._interrupt_message
        message = "\n\n".join([*unsent, self._interrupt_message or ""])
        self._interrupt_message = None
        kept = completed or self.conversation.turn_kept
        if not kept:
            message = f"{text}\n\n{message}"
        draft = (self.input.value or "").strip()
        if not kept and draft == text.strip():
            draft = ""  # the reply failed as it was interrupted, which put the question back: it is in already
        if draft:  # typed in the moment between: it goes too, rather than being lost
            message = f"{message}\n\n{draft}"
        self.input.value = f"/{message}" if message.startswith("/") else message
        self._sending_interruption = interrupted and kept
        try:
            await self._send_clicked()  # goes through the usual checks (model, picture)
        finally:
            self._sending_interruption = False

    async def _send_clicked(self) -> None:
        """The send button doubles as the Stop button while a reply is streaming."""
        if self._busy:
            if self._task is not None:
                self._task.cancel()
            return
        text = (self.input.value or "").strip()
        if not text:
            return
        if (command := slash.parse(text)) is not None:  # for the app, not the model
            self.input.value = ""
            await self._run_command(text, *command)
            return
        text = slash.unescape(text)  # "//..." sends a message that really starts with a slash
        if self._image_model is not None:
            await self._draw(text)
            return
        if not self.conversation.model:
            ui.notify("No chat model is selected yet.", type="warning")
            return
        if self._attachment_blocked():
            ui.notify(self._vision_warning(), type="warning")
            return
        attachment, self._pending = self._pending, None
        self._render_pending()
        self.input.value = ""
        await self._send(text, attachment)

    # --- slash commands (see slash.py) -------------------------------------------------------------------------

    def _memory_module(self) -> MemoryModule | None:
        memory = self._module(MemoryModule)
        return memory if memory is not None and memory.enabled else None

    async def _run_command(self, typed: str, name: str, rest: str) -> None:
        """Answer a slash command with a note in the chat: shown here only, never saved or sent to the model."""
        self.command_row.set_visibility(False)
        prompt = slash.resolve_prompt(name, self.context.prompts.list_all())
        if prompt is not None:  # one of the person's saved prompts: its text goes in the box
            await self._use_saved_prompt(prompt, rest)
            return
        answer = await self.commands.run(name, rest)
        if answer is None or self._gone():
            return
        with self.messages:
            add_command_note(typed, answer)
        ui.run_javascript("lrScrollDown(true)")

    async def _use_saved_prompt(self, prompt: SavedPrompt, rest: str = "") -> None:
        """Put a saved prompt's text in the message box, asking for any variable that has no value yet.

        Whatever was typed after ``/name`` fills the first variable (or, for a prompt with none, is added under the
        text). A prompt marked "send at once" is sent straight away, but only when the box is empty and the assistant
        is not busy, so nothing is ever sent together with something half typed.
        """
        needed = variables(prompt.body)
        values = slash.prompt_values(prompt, rest)
        if missing(prompt.body, values):
            will_send = prompt.send_now and not self._busy and not (self.input.value or "").strip()
            answered = await ask_values(
                prompt, needed, values, ok_text="Send" if will_send else "Insert"
            )
            if answered is None or self._gone():
                return
            values = answered
        text = fill(prompt.body, values)
        if not needed and rest:
            text = f"{text}\n\n{rest}"
        draft = (self.input.value or "").strip()
        if prompt.send_now and not self._busy and not draft:
            self.input.value = ""
            # A prompt that begins with a slash would otherwise be taken for a command.
            await self._send_text(f"/{text}" if text.lstrip().startswith("/") else text)
            return
        self.input.value = f"{draft}\n\n{text}" if draft else text
        self.input.run_method("focus")

    async def _send_text(self, text: str) -> None:
        """Send ``text`` as if it had been typed and Send pressed."""
        self.input.value = text
        await self._send_clicked()

    def _show_command_suggestions(self, event) -> None:
        typed = event.value or ""
        matches = slash.suggestions(
            typed, self.context.prompts.list_all() if typed.startswith("/") else ()
        )
        self.command_row.clear()
        self.command_row.set_visibility(bool(matches))
        with self.command_row:
            for command in matches:
                with (
                    ui.row()
                    .classes("w-full items-center no-wrap gap-2 cursor-pointer lr-command")
                    .on("click", lambda c=command: self._pick_command(c))
                ):
                    ui.label(command.usage).classes("text-weight-medium")
                    ui.label(command.summary).classes("text-caption lr-muted ellipsis")

    def _pick_command(self, command: slash.Command) -> None:
        """Clicking a suggestion: put the command in the box (with a space when it takes something more)."""
        self.input.value = f"/{command.name}" + (" " if "<" in command.usage else "")
        self.input.run_method("focus")

    async def _continue_reply(self, bubble: AssistantBubble) -> None:
        """The Continue button on a reply that stopped at the output limit: ask the model to carry on."""
        if self._busy:
            return
        bubble.hide_continue()
        await self._send(CONTINUE_PROMPT)

    async def _send(self, text: str, attachment: Attachment | None = None) -> None:
        self._set_busy(True)
        self.avatar.brain.turn_started()
        if self._continuable is not None and not self._continuable.root.is_deleted:
            self._continuable.hide_continue()  # a newer message makes the old button stale
        self._continuable = None
        self.stats_panel.set_plan(None)  # a new message starts without the last plan
        thinking_open = self.context.settings.ui.thinking_open_by_default
        with self.messages:
            if not self.hint.is_deleted:
                self.hint.delete()
            now = datetime.now(UTC)
            self._divider_if_new_day(now)
            add_user_message(text, now, view_for(text, attachment))
            bubble = self._new_bubble(thinking_open=thinking_open)
        ui.run_javascript("lrScrollDown(true)")
        reading = self._reads_every_reply()
        stream = SpeechStream() if reading else None
        interruption, self._sending_interruption = self._sending_interruption, False
        self.avatar.brain.voiced = reading
        if reading:
            self.voice.begin(bubble.voice_id)

        async def run() -> Reply:
            # NiceGUI remembers "which container am I building inside" per task, and a new task starts
            # with none. Entering the message area here lets the bubble's callbacks use ui.* calls.
            def on_event(event) -> None:
                if self._gone():
                    return  # the tab was closed: the turn carries on and is saved, there is just no one to show it to
                bubble.on_event(event)
                self.avatar.brain.on_event(event)
                if stream is not None and isinstance(event, TextDelta):
                    for piece in stream.feed(event.text):
                        self.voice.add(piece)
                if isinstance(event, ToolStarted | ToolFinished):
                    self.stats_panel.set_tool_calls(bubble.tool_chips())
                if (
                    isinstance(event, ToolFinished)
                    and event.call.name == PLAN_TOOL
                    and not event.result.is_error
                    and (plan := plan_from_arguments(event.call.arguments)) is not None
                ):
                    self.stats_panel.set_plan(plan)
                elif isinstance(event, SteeringApplied):
                    self._delivered_note = event.text
                    self._render_queued()

            # Read afresh each time, so a change in Settings applies to the very next message.
            self.conversation.max_output_tokens = self.context.settings.assistant.max_reply_tokens
            with self.messages:
                return await self.conversation.send(
                    text, on_event, attachment=attachment, interruption=interruption
                )

        self.conversation.turn_kept = False
        self._task = asyncio.create_task(run())
        self._replying = True
        self._update_interrupt_button()
        completed = False
        try:
            reply = await self._task
        except asyncio.CancelledError:
            if not self._task.cancelled():
                raise  # the whole page is being torn down: let that happen
            if not self._closed_during_turn("was stopped"):  # Stop or Interrupt: keep what arrived
                self.avatar.brain.turn_stopped()
                if self._interrupt_message is not None:
                    bubble.mark_interrupted(kept=self.conversation.turn_kept)
                    if not self.conversation.turn_kept:
                        self._restore_attachment(attachment)
                else:
                    bubble.mark_stopped()
                if self._interrupt_message is None and not self.conversation.turn_kept:
                    self.input.value = (
                        text  # nothing was kept: put the message back so it can be re-sent
                    )
                    self._restore_attachment(attachment)
        except LemonadeError as error:
            if not self._closed_during_turn(f"failed ({error})"):
                bubble.show_error(str(error))
                self.avatar.brain.turn_finished(ok=False)
                self.input.value = text  # not saved: put the message back so it can be re-sent
                self._restore_attachment(attachment)
        except Exception as error:  # a bug: show it in the chat instead of leaving the page stuck
            if not self._gone():
                bubble.show_error(f"Something went wrong: {error}")
                self.avatar.brain.turn_finished(ok=False)
            raise  # logged either way, so the bug is not lost
        else:
            if self._closed_during_turn("finished"):
                return
            bubble.finish(reply, lambda: self._continue_reply(bubble))
            self.avatar.brain.turn_finished(ok=True)
            if stream is not None:
                for piece in stream.finish():
                    self.voice.add(piece)
                self.voice.close()
            if reply.text and reply.finish_reason == "length":
                self._continuable = bubble
            for stats in reply.round_stats or (
                reply.stats,
            ):  # one entry per request (tools: several)
                self.totals.add(stats)
            if reply.stats is not None:  # the per-request numbers above carry no reply time
                self.totals.seconds += reply.stats.reply_seconds
            self._set_last_stats(reply.stats)
            completed = True
        finally:
            self._task = None
            self._replying = False
            if not self._gone():
                self._update_interrupt_button()
            if reading and not completed:
                self.voice.stop()  # stopped, failed or abandoned: nothing more will be said
            if not self._gone():
                self._set_busy(False)
                self.conversation.refresh_session()
                self._update_title()
                self.chat_list.render.refresh()
                self.input.run_method("focus")
        if not self._gone():
            await self._after_turn(completed, text)

    def _closed_during_turn(self, outcome: str) -> bool:
        """Was the tab closed or reloaded while a reply ran? Then skip the page updates and just note it.

        NiceGUI deletes a page a few seconds after its tab goes away, but the reply's task carries on, and the
        conversation saves the exchange itself. Touching the deleted page's widgets would only raise errors.
        """
        if not self._gone():
            return False
        logger.debug(
            "The page was closed while a reply ran (it %s); page updates skipped.", outcome
        )
        return True

    async def _draw(self, prompt: str) -> None:
        """Draw a picture from ``prompt`` with the image model picked in the list, and save it as an exchange."""
        images = self._module(ImagesModule)
        model = self._image_model
        if images is None or not images.enabled or model is None:
            ui.notify(
                "Switch the Images module on in Settings > Modules to draw pictures.",
                type="warning",
            )
            return
        if self._pending is not None:
            ui.notify(
                "A picture or file cannot go with a drawing request. Remove it first.",
                type="warning",
            )
            return
        config = self.context.settings.modules.images
        size = await ask_image_size(prompt, model, config.width, config.height, config.max_side)
        if size is None:
            return  # cancelled: the description stays in the box
        self.input.value = ""
        self._set_busy(True)
        with self.messages:
            if not self.hint.is_deleted:
                self.hint.delete()
            now = datetime.now(UTC)
            self._divider_if_new_day(now)
            add_user_message(prompt, now)
            bubble = self._new_bubble()
        ui.run_javascript("lrScrollDown(true)")

        # Drawing sends no tokens back, so there is nothing to stream: show an honest stopwatch instead.
        self._task = asyncio.create_task(
            images.draw(prompt, model=model, width=size[0], height=size[1])
        )
        started = time.monotonic()
        completed = False
        try:
            while not self._task.done():
                if not self._gone():
                    bubble.show_progress(
                        f"Drawing with {model}... {int(time.monotonic() - started)}s"
                    )
                await asyncio.wait({self._task}, timeout=1)
            drawn = self._task.result()
        except asyncio.CancelledError:
            if not self._task.cancelled():
                raise  # the whole page is being torn down: let that happen
            if not self._closed_during_turn("was stopped"):  # the Stop button
                bubble.mark_stopped()
                self.avatar.brain.turn_stopped()
                self.input.value = prompt
        except (ToolError, LemonadeError) as error:
            if not self._closed_during_turn(f"failed ({error})"):
                bubble.show_error(str(error))
                self.avatar.brain.turn_finished(ok=False)
                self.input.value = prompt
        else:
            # Saved first: the picture is kept even when the tab was closed while it was drawn.
            self.conversation.record_drawing(prompt, drawn.markdown)
            completed = True
            if not self._closed_during_turn("finished"):
                bubble.show_text(drawn.markdown)
                self.avatar.brain.turn_finished(ok=True)
        finally:
            self._task = None
            if not self._gone():
                self._set_busy(False)
                self._update_title()
                self.chat_list.render.refresh()
                self.input.run_method("focus")
        if not self._gone():
            await self._after_turn(completed, prompt)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self.send_button.props("icon=stop color=negative")
            self.send_tip.text = "Stop"
            self.input.props('placeholder="Type to queue a message for the assistant (Enter)"')
            self.model_select.disable()
        else:
            self.send_button.props("icon=arrow_upward color=primary")
            self.send_tip.text = "Send (Enter)"
            self.input.props('placeholder="Type a message, or / for commands..."')
            self.model_select.enable()
        self._update_attach_state()

    # --- settings and theme -----------------------------------------------------------------------------------

    async def _open_settings(self, section: str = "lemonade") -> None:
        outcome = await open_settings(
            self.context, self._model_choices, self.conversation, initial=section
        )
        if self._gone():
            return  # the tab was closed with Settings open: the dialog's wait ended, nothing was saved
        for note in outcome.notes:
            ui.notify(note, type="info", multi_line=True, close_button="✕", timeout=8000)
        self._refresh_kb_select()  # the knowledge base attached to this chat may have changed
        if outcome.open_chat:
            self._open_chat_by_id(outcome.open_chat)
        if outcome.saved:
            ui_settings = self.context.settings.ui
            self.avatar.apply(
                enabled=ui_settings.avatar_enabled,
                cat=ui_settings.avatar_cat,
                style=ui_settings.avatar_style,
            )
            self.avatar.move_to(self._avatar_slot())
            self.conversation.set_system_prompt(build_system_prompt(self.context.settings))
            self.conversation.max_rounds = self.context.settings.modules.max_tool_rounds
            assistant = self.context.settings.assistant
            self.conversation.compaction_percent = assistant.compaction_percent
            self.conversation.compaction_keep_turns = assistant.compaction_keep_turns
            if self.context.modules is not None:
                await self.context.modules.reconcile()  # start or stop modules switched on or off
            self.mic.set_visible(self._speech_on())
            self._apply_theme()
            ui.notify("Settings saved", type="positive")

    async def _view_prompt(self) -> None:
        await show_system_prompt(self.conversation)

    async def _view_turn_context(self) -> None:
        await show_turn_context(self.conversation, self.input.value or "")

    def _view_tools(self) -> None:
        show_tools_sent(self.conversation)

    def _view_logs(self) -> None:
        show_logs(self.context)

    def _view_usage(self) -> None:
        show_usage(self.context, self._open_chat_by_id)

    def _open_chat_by_id(self, session_id: str) -> None:
        if session := self.context.repo.get_session(session_id):
            self._open_chat(session)

    def _unfollow(self) -> None:
        if self._stop_following is not None:
            self._stop_following()
            self._stop_following = None
        self._end_followed_model()

    def _follow_live(self, session: ChatSession) -> None:
        """Show a running scheduled job as it works: catch up on what has happened, then follow new events."""
        module = self._module(SchedulerModule)
        live = module.live.get(session.id) if module is not None else None
        if live is None:
            return  # nothing to watch (the run just ended, or the app was restarted): the hint stays
        with self.messages:
            if not self.hint.is_deleted:
                self.hint.delete()
            add_user_message(live.prompt, live.started_at)
            bubble = self._new_bubble(
                thinking_open=self.context.settings.ui.thinking_open_by_default
            )
            for event in list(live.events):
                bubble.on_event(event, live.when(event))  # type: ignore[arg-type]
            bubble.repaint()
        ui.run_javascript("lrScrollDown(true)")
        self._show_followed_model(live.model)

        def gone() -> bool:
            return self.messages.is_deleted or self.client.id not in Client.instances

        def on_event(event: object) -> None:
            if gone():
                self._unfollow()
                return
            if live.model and self._picker_followed and self.model_select.value != live.model:
                self._show_followed_model(
                    live.model
                )  # the run has chosen its model since you opened it
            # the job runs in another task, which has no page context of its own
            with self.messages:
                bubble.on_event(event)  # type: ignore[arg-type]
                bubble.repaint_soon()

        def on_finished() -> None:
            if not gone():
                self._end_followed_model()
                asyncio.get_running_loop().create_task(self._after_live_run())

        self._stop_following = live.subscribe(on_event, on_finished)

    async def _after_live_run(self) -> None:
        """The run being watched has ended: after a moment (for the module to record it), show the saved chat."""
        await asyncio.sleep(0.6)
        if self.messages.is_deleted:
            return
        with self.messages:
            self._check_scheduled_runs()

    def _check_scheduled_runs(self) -> None:
        """Runs started by the scheduler happen in the background: when one finishes, show its chat in the list."""
        module = self._module(SchedulerModule)
        if module is None:
            return
        started = module.runs_started
        if (
            started != self._starts_seen
        ):  # a run began: its chat is already in the list, tagged "running"
            self._starts_seen = started
            self.chat_list.render.refresh()
        if module.runs_finished == self._runs_seen:
            return
        self._runs_seen = module.runs_finished
        self.chat_list.render.refresh()
        if module.last_outcome is not None:
            name, outcome = module.last_outcome
            viewing = self.conversation.session
            if (
                not self._busy
                and viewing is not None
                and viewing.id == outcome.session_id
                and (finished := self.context.repo.get_session(viewing.id)) is not None
            ):
                self._open_chat(
                    finished
                )  # you were looking at the empty chat: show what it holds now
            took = (
                f" (took {format_duration(outcome.seconds)})" if outcome.seconds is not None else ""
            )
            ui.notify(
                f"Scheduled job '{name}': {outcome.status}{took}",
                type="positive" if outcome.status == "ok" else "warning",
            )

    def _module(self, kind):
        """The registered module of this class, or ``None``."""
        modules = self.context.modules
        if modules is None:
            return None
        return next((m for m in modules.modules if isinstance(m, kind)), None)

    async def _approve_tool(self, call) -> bool:
        """Ask before a tool that needs permission runs. "Allow for this chat" lasts until the chat changes."""
        if call.name in self._allowed_tools:
            return True
        if self._closed_during_turn(f"asked to run {call.name}, refused as no one can answer"):
            return False
        mcp = self._module(McpModule)
        server = mcp.server_name_for(call.name) if mcp else None
        answer = await ask_tool_approval(call.name, server, self.conversation.describe_call(call))
        if answer == "chat":
            self._allowed_tools.add(call.name)
        return answer in ("once", "chat")

    def _refresh_kb_select(self) -> None:
        """Fill the footer's knowledge-base drop-down and select the one attached to this chat."""
        module = self._module(KnowledgeModule)
        shown = module is not None and module.enabled
        self.kb_select.set_visibility(shown)
        if not shown or module is None:
            return
        options = {"": "No knowledge base", **{kb.id: kb.name for kb in module.repo.list_kbs()}}
        attached = self.conversation.options.get(KNOWLEDGE_OPTION, "")
        self._ignore_kb_change = (
            True  # set_options(value=) fires on_change, which would save what we just read
        )
        self.kb_select.set_options(options, value=attached if attached in options else "")
        self._ignore_kb_change = False

    def _kb_selected(self, event) -> None:
        if self._ignore_kb_change:
            return
        self.conversation.set_option(KNOWLEDGE_OPTION, event.value or None)

    def _cycle_theme(self) -> None:
        settings = self.context.settings.ui
        settings.theme = THEMES[settings.theme][2]  # type: ignore[assignment]  # always one of the three names
        self.context.save_settings()
        self._apply_theme()

    def _apply_theme(self) -> None:
        value, _, _ = THEMES[self.context.settings.ui.theme]
        if value is None:
            self.dark.auto()
        elif value:
            self.dark.enable()
        else:
            self.dark.disable()
        self._apply_theme_icon()

    def _apply_theme_icon(self) -> None:
        self.theme_button.props(f"icon={THEMES[self.context.settings.ui.theme][1]}")


async def index(client: Client) -> None:
    """The page served at ``/``: one new ``ChatPage`` for every browser tab."""
    await ChatPage(get_context(), client).build()


def register_pages() -> None:
    """Attach the page to the app. A function, so tests can register it again after NiceGUI resets."""
    ui.page("/")(index)
