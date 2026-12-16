"""The form sections of the Settings dialog, one function each.

Every ``build_*`` function draws its section into the current container and returns an **applier**: a function that
reads the widgets and writes the values into the settings. The dialog calls all the appliers when Save is pressed, so
Cancel changes nothing, and a bad value (an unusable folder, say) is reported without closing the dialog.

An applier may return a short note ("Restart the app for the new address to take effect."); the page shows them after
saving. It may raise ``SettingsError`` (or let pydantic's validation error through) to say "do not save".

The sections follow the other editions' Settings: Lemonade, Assistant, Persona, Interface, Storage, Web search, File
system access, Image generation, Memory, Auto-backup, Modules, then the screens for knowledge bases, MCP servers and the
scheduler (those live in their own files, because they act on the database at once).

Python / NiceGUI ideas used here:

* **Returning a closure.** Each builder returns an inner function that remembers the widgets it created. The dialog never
  needs to know what is inside a section.
* ``ui.slider`` with a label that follows its value (``bind_text_from``).
* ``None`` for "not set": a blank number box means "use the model's own default", stored as ``None``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from nicegui import ui

from citraia import config
from citraia.config import Settings
from citraia.modules import AutoBackupModule, Module, ModuleRegistry
from citraia.modules.backup import BackupError
from citraia.modules.memory import MemoryModule
from citraia.modules.speech import VOICES
from citraia.webui.avatar import FIGURES, POSITIONS, STYLES
from citraia.webui.memories_dialog import build_memories
from citraia.webui.voice_out import sample_js

Applier = Callable[[], str | None]

PERSONA_TONES = ["Default", "Casual", "Formal", "Warm", "Concise", "Direct", "Chat-like"]
PERSONA_LENGTHS = ["Default", "Concise", "Detailed", "One paragraph", "One sentence"]
PERSONA_EMOJI = ["Default", "None", "Sparing", "Frequent"]
PERSONA_VOCABULARY = ["Default", "Simple", "Academic"]
THEME_LABELS = {"system": "Follow my system", "light": "Light", "dark": "Dark"}


class SettingsError(ValueError):
    """A value cannot be used. The message is fit to show the user."""


@dataclass(frozen=True, slots=True)
class ModelChoices:
    """The models Lemonade has downloaded, by kind, for the drop-downs."""

    chat: list[str] = field(default_factory=list)
    embedding: list[str] = field(default_factory=list)
    image: list[str] = field(default_factory=list)
    transcription: list[str] = field(default_factory=list)
    realtime: list[str] = field(default_factory=list)
    speech_out: list[str] = field(default_factory=list)


def _note(text: str) -> None:
    ui.label(text).classes("text-caption lr-muted")


def secret_input(label: str, value: str) -> ui.input:
    """A box for an API key: hidden as dots, with an eye button to show what was typed."""
    return ui.input(label, value=value, password=True, password_toggle_button=True).props(
        "outlined"
    )


def _banner_if_off(module: Module | None) -> None:
    """The reminder the other editions show on a section whose module is switched off."""
    if module is not None and not module.enabled:
        ui.label(
            "This module is currently disabled - see Modules to enable it. This section still works either way."
        ).classes("text-caption lr-warn")


def _options(choices: list[str], current: str, blank_label: str) -> dict[str, str]:
    options = {"": blank_label, **{name: name for name in choices}}
    if current and current not in options:  # a model chosen earlier that Lemonade no longer lists
        options[current] = current
    return options


def _optional_int(value: float | None) -> int | None:
    return None if value in (None, "") else int(value)  # type: ignore[arg-type]


# --- Lemonade -------------------------------------------------------------------------------------------------


def build_lemonade(settings: Settings, models: ModelChoices) -> Applier:
    lemonade = settings.lemonade
    base_url = ui.input("Base URL (requires restart)", value=lemonade.base_url).props("outlined")
    base_url.classes("w-full").mark("lemonade-url")
    api_key = secret_input("API key (optional, requires restart)", lemonade.api_key)
    api_key.classes("w-full").mark("lemonade-key")
    _note("Lemonade does not ask for a key unless it was started with one.")
    chat_model = (
        ui.select(
            _options(models.chat, lemonade.chat_model, "(whatever Lemonade has loaded)"),
            value=lemonade.chat_model,
            label="Default chat model",
        )
        .classes("w-full")
        .mark("lemonade-chat-model")
    )
    embedding_model = (
        ui.select(
            _options(
                models.embedding,
                lemonade.embedding_model,
                "(the first embedding model Lemonade has)",
            ),
            value=lemonade.embedding_model,
            label="Default embedding model",
        )
        .classes("w-full")
        .mark("lemonade-embedding-model")
    )
    _note(
        "Memories and knowledge bases are stored as numbers made by the embedding model, so after changing it the "
        "ones already saved will match less well. Takes effect after a restart."
    )

    def apply() -> str | None:
        notes = []
        if (
            base_url.value.strip() != lemonade.base_url.strip()
            or (api_key.value or "") != lemonade.api_key
        ):
            notes.append("Restart the app for the new Lemonade address or key to take effect.")
        if (embedding_model.value or "") != lemonade.embedding_model:
            notes.append("Restart the app to use the new embedding model.")
        lemonade.base_url = base_url.value
        lemonade.chat_model = chat_model.value or ""
        lemonade.embedding_model = embedding_model.value or ""
        lemonade.api_key = api_key.value or ""
        return " ".join(notes) or None

    return apply


# --- Assistant, Persona, Interface -------------------------------------------------------------------------


def build_assistant(settings: Settings) -> Applier:
    prompt = ui.textarea("System prompt", value=settings.assistant.system_prompt)
    prompt.props("outlined autogrow").classes("w-full").mark("assistant-prompt")
    _note(
        "The base instructions given to the model at the start of every request. Your persona, pinned memories and the "
        "summary of a long chat are added after it. Use 'View system prompt' in the right-hand panel to see the result."
    )

    reply_limit = (
        ui.number(
            "Longest reply (tokens)",
            value=settings.assistant.max_reply_tokens,
            min=256,
            max=131_072,
            precision=0,
        )
        .props("outlined dense")
        .classes("w-full")
        .mark("assistant-max-reply")
    )
    _note(
        "The most the model may write in one reply, counting its thinking too. A reply that reaches it is cut off "
        "(a Continue button appears). A model that thinks a lot needs a bigger number; a longer reply takes longer "
        "to write. Allowed: 256 to 131,072. The default is 65,536. Applies from the next message."
    )

    def apply() -> str | None:
        number = reply_limit.value
        if number is None or not (256 <= number <= 131_072):
            return "Longest reply must be between 256 and 131,072 tokens."
        settings.assistant.system_prompt = prompt.value
        settings.assistant.max_reply_tokens = int(number)
        return None

    return apply


def build_persona(settings: Settings) -> Applier:
    _note(
        "Who the assistant is, who it is talking to and how it writes. Anything left blank, at Default or switched "
        "off adds nothing to the prompt."
    )
    persona = settings.persona
    identity = ui.textarea("Identity (who the assistant is)", value=persona.identity)
    identity.props("outlined autogrow").classes("w-full").mark("persona-identity")
    about = ui.textarea("About you (what it should know about you)", value=persona.about_user)
    about.props("outlined autogrow").classes("w-full").mark("persona-about")

    ui.label("Writing style").classes("text-subtitle1 text-weight-medium q-mt-md")
    _note(
        "How the assistant writes in your chats. Scheduled jobs ignore these choices, so a report does not come back "
        "in chat slang. A style is a request to the model, not a hard rule: use Longest reply (in Assistant) for a limit."
    )
    with ui.row().classes("w-full no-wrap gap-2"):
        tone = ui.select(PERSONA_TONES, value=persona.tone, label="Tone").classes("flex-grow")
        length = ui.select(PERSONA_LENGTHS, value=persona.verbosity, label="Length").classes(
            "flex-grow"
        )
    with ui.row().classes("w-full no-wrap gap-2"):
        emoji = ui.select(PERSONA_EMOJI, value=persona.emoji_usage, label="Emoji").classes(
            "flex-grow"
        )
        vocabulary = ui.select(
            PERSONA_VOCABULARY, value=persona.vocabulary, label="Vocabulary"
        ).classes("flex-grow")
    vocabulary.mark("persona-vocabulary")

    ui.label("Formatting to avoid").classes("text-caption lr-muted q-mt-sm")
    with ui.row().classes("w-full gap-4"):
        no_markdown = ui.switch("No Markdown", value=persona.no_markdown).mark(
            "persona-no-markdown"
        )
        no_headers = ui.switch("No headers", value=persona.no_headers).mark("persona-no-headers")
        no_tables = ui.switch("No tables", value=persona.no_tables).mark("persona-no-tables")
        no_lists = ui.switch("No lists", value=persona.no_lists).mark("persona-no-lists")
    ui.label("Habits to avoid").classes("text-caption lr-muted")
    with ui.row().classes("w-full gap-4"):
        no_flattery = ui.switch("No flattery or praise", value=persona.no_flattery).mark(
            "persona-no-flattery"
        )
        no_em_dashes = ui.switch("No em dashes", value=persona.no_em_dashes).mark(
            "persona-no-em-dashes"
        )
        no_contrast = ui.switch(
            'No "not just X, it\'s Y"', value=persona.no_contrast_phrasing
        ).mark("persona-no-contrast")

    instructions = ui.textarea("Other instructions", value=persona.custom_instructions)
    instructions.props("outlined autogrow").classes("w-full")

    def apply() -> str | None:
        persona.identity = identity.value or ""
        persona.about_user = about.value or ""
        persona.tone = tone.value
        persona.verbosity = length.value
        persona.emoji_usage = emoji.value
        persona.vocabulary = vocabulary.value
        persona.no_markdown = bool(no_markdown.value)
        persona.no_headers = bool(no_headers.value)
        persona.no_tables = bool(no_tables.value)
        persona.no_lists = bool(no_lists.value)
        persona.no_flattery = bool(no_flattery.value)
        persona.no_em_dashes = bool(no_em_dashes.value)
        persona.no_contrast_phrasing = bool(no_contrast.value)
        persona.custom_instructions = instructions.value or ""
        return None

    return apply


def build_interface(settings: Settings) -> Applier:
    theme = ui.select(THEME_LABELS, value=settings.ui.theme, label="Theme").classes("w-full")
    theme.mark("settings-theme")
    thinking = ui.switch(
        "Thinking panel open by default", value=settings.ui.thinking_open_by_default
    ).mark("settings-thinking")
    _note("Expand a reply's reasoning panel automatically instead of starting collapsed.")
    ui.label("Avatar").classes("text-subtitle2 q-mt-md")
    avatar_on = ui.switch("Show the avatar", value=settings.ui.avatar_enabled).mark(
        "settings-avatar"
    )
    _note(
        "An animated avatar, a lemon or a cat, that shows what the assistant is doing: listening while you type, "
        "thinking, speaking as the reply arrives, and asleep when no model is loaded or nothing has happened for a while."
    )
    avatar_cat = (
        ui.select(FIGURES, value=settings.ui.avatar_cat, label="Avatar")
        .classes("w-full")
        .mark("settings-avatar-cat")
    )
    avatar_style = (
        ui.select(STYLES, value=settings.ui.avatar_style, label="Look")
        .classes("w-full")
        .mark("settings-avatar-style")
    )
    avatar_position = (
        ui.select(POSITIONS, value=settings.ui.avatar_position, label="Where it sits")
        .classes("w-full")
        .mark("settings-avatar-position")
    )

    def apply() -> str | None:
        settings.ui.theme = theme.value
        settings.ui.thinking_open_by_default = thinking.value
        settings.ui.avatar_enabled = avatar_on.value
        settings.ui.avatar_cat = avatar_cat.value
        settings.ui.avatar_style = avatar_style.value
        settings.ui.avatar_position = avatar_position.value
        return None

    return apply


# --- Storage ---------------------------------------------------------------------------------------------------


def human_size(size: int) -> str:
    """A size in friendly units, counted the way this computer's own file manager counts them.

    Windows counts 1 KB as 1,024 bytes; Linux and macOS count 1 kB as 1,000. Using the same rule as the file manager
    means the figures here match the ones you see there (a file of 222,500 bytes is "222.5 KB" on Linux).
    """
    base = 1024 if sys.platform == "win32" else 1000
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < base or unit == "GB":
            return f"{int(value)} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= base
    return f"{value:.1f} GB"  # unreachable; keeps the type checker content


def folder_size(path: Path) -> int:
    """Total bytes in a file or folder (0 if it does not exist). Unreadable files count as 0."""
    if path.is_file():
        return path.stat().st_size
    total = 0
    for item in path.rglob("*") if path.is_dir() else []:
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def storage_breakdown(data_dir: Path) -> tuple[list[tuple[str, int]], int]:
    """The rows for "What is using the space", and the total: every row adds up to the total.

    The database is the main file plus its two side files (``-wal`` and ``-shm``). Whatever the named rows do not
    cover (the settings file, the session secret, anything else) is shown as "Other", so nothing is left unexplained.
    """
    database = sum(
        folder_size(path)
        for path in data_dir.glob(config.DATABASE_FILE_NAME + "*")
        if path.is_file()
    )
    rows = [
        ("Database", database),
        ("Knowledge bases", folder_size(data_dir / "knowledge")),
        ("Generated images", folder_size(data_dir / "images")),
        ("Attached pictures", folder_size(data_dir / "attachments")),
        ("Workspace files", folder_size(data_dir / "workspace")),
        ("Logs", folder_size(data_dir / "logs")),
    ]
    total = folder_size(data_dir)
    other = total - sum(size for _, size in rows)
    if other > 0:
        rows.append(("Other (settings and the rest)", other))
    return rows, total


def build_storage(data_dir: Path) -> Applier:
    default = config.default_data_dir()
    pointer = config.read_data_location(default)
    overridden = data_dir.resolve() != (pointer or default)

    ui.label("Data folder in use").classes("text-caption lr-muted")
    ui.label(str(data_dir)).classes("lr-tool-text").mark("storage-current")
    _note("It holds the database, settings, generated images, workspace files and logs.")
    if overridden:
        ui.label(
            "This session was started with --data-dir or CITRAIA_DATA_DIR, which wins over the setting below."
        ).classes("text-caption lr-warn")
    location = ui.input(
        "Use this data folder from the next start (blank = the default)",
        value=str(pointer) if pointer else "",
    ).props("outlined")
    location.classes("w-full").mark("storage-folder")
    _note(
        f"The default is {default}. Changing it does not move anything: copy the contents of the current folder to the "
        "new one first (a backup zip is a handy way), or start fresh there. Requires restart."
    )

    ui.label("What is using the space").classes("text-weight-medium q-mt-sm")
    rows, total = storage_breakdown(data_dir)
    for label, size in rows:
        with ui.row().classes("w-full justify-between"):
            ui.label(label)
            ui.label(human_size(size)).classes("lr-muted")
    with ui.row().classes("w-full justify-between"):
        ui.label("Everything").classes("text-weight-medium")
        ui.label(human_size(total)).classes("text-weight-medium").mark("storage-total")

    def apply() -> str | None:
        text = (location.value or "").strip()
        wanted = Path(os.path.expandvars(text)).expanduser().resolve() if text else None
        if wanted == pointer or (wanted is None and pointer is None):
            return None
        if wanted is not None and wanted != default:
            try:
                wanted.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise SettingsError(f"That folder cannot be used: {error}") from error
        config.write_data_location(default, wanted)
        return "Restart the app to use the new data folder (nothing was moved)."

    return apply


# --- Web search, File system access, Image generation ----------------------------------------------------------


ENGINES = {
    "SearXNG": "SearXNG (your own server, no key; pages are fetched directly)",
    "Exa": "Exa (needs a key; pages are fetched directly)",
    "Context.dev": "Context.dev (needs a key; also reads pages)",
    "Tavily": "Tavily (needs an API key)",
    "Firecrawl": "Firecrawl (needs an API key; reads JavaScript pages and can crawl a site)",
}


def build_web_search(
    settings: Settings, module: Module | None, reader: Module | None = None
) -> Applier:
    _banner_if_off(module)
    if reader is not None and not reader.enabled:
        _note(
            "The Web reader module (read_webpage, crawl_website) uses these settings too and is switched off."
        )
    config_ = settings.modules.web_search
    engine = ui.select(ENGINES, value=config_.engine, label="Search and page-reading service")
    engine.classes("w-full").mark("websearch-engine")
    _note(
        "One choice serves both the web_search tool and the Web reader's read_webpage tool. Swapping the "
        "service never changes what the assistant sees, only who answers."
    )
    url = (
        ui.input("SearXNG base URL", value=config_.searxng_url).props("outlined").classes("w-full")
    )
    url.mark("websearch-url")
    _note("Needs the JSON output format switched on (search.formats in its settings.yml).")
    results = (
        ui.number(
            "Results per search (SearXNG, Exa and Context.dev)",
            value=config_.max_results,
            min=1,
            max=20,
            precision=0,
        )
        .props("outlined dense")
        .classes("w-full")
        .mark("websearch-results")
    )
    exa = secret_input("Exa API key", config_.exa_api_key)
    exa.classes("w-full").mark("websearch-exa-key")
    context = secret_input("Context.dev API key", config_.context_api_key)
    context.classes("w-full").mark("websearch-context-key")
    tavily = secret_input("Tavily API key", config_.tavily_api_key)
    tavily.classes("w-full").mark("websearch-tavily-key")
    firecrawl = secret_input(
        "Firecrawl API key (also switches on the crawl_website tool)",
        config_.firecrawl_api_key,
    )
    firecrawl.classes("w-full").mark("websearch-firecrawl-key")
    _note(
        "Keys are stored in settings.json in the data folder and sent only to that service. Content from any "
        "service is treated as untrusted: invisible and look-alike characters are stripped before the model reads it."
    )

    def apply() -> str | None:
        config_.engine = engine.value
        config_.searxng_url = url.value or ""
        config_.max_results = int(results.value or config_.max_results)
        config_.exa_api_key = (exa.value or "").strip()
        config_.context_api_key = (context.value or "").strip()
        config_.tavily_api_key = (tavily.value or "").strip()
        config_.firecrawl_api_key = (firecrawl.value or "").strip()
        return None

    return apply


def build_filesystem(settings: Settings, module: Module | None) -> Applier:
    _banner_if_off(module)
    config_ = settings.modules.filesystem
    root = ui.input("Workspace folder", value=config_.root).props("outlined").classes("w-full")
    root.mark("filesystem-root")
    _note(
        "The folder the assistant works in by default: a relative path means a path inside it (and with the Coder it "
        "can edit it as a project). Empty = a 'workspace' folder inside the data folder."
    )
    extra = ui.textarea(
        "More folders the assistant may use (full paths, one per line)",
        value="\n".join(config_.allowed_roots),
    ).props("outlined autogrow")
    extra.classes("w-full").mark("filesystem-extra")
    _note(
        "Beyond the workspace, the assistant can only reach these folders (and everything inside them), by giving a full "
        "path. Anything else is refused. Searching with the Coder tools covers the workspace only."
    )
    free = ui.textarea(
        "Folders where writing needs no permission (one per line)",
        value="\n".join(config_.preapproved_folders),
    ).props("outlined autogrow")
    free.classes("w-full").mark("filesystem-free")
    _note(
        "Paths are relative to the workspace (or full paths inside an allowed folder); a single dot means the whole "
        "workspace. Everything else asks first, showing what would change. Use with care: a model can be tricked into writing."
    )

    def apply() -> str | None:
        extra_roots = [line.strip() for line in (extra.value or "").splitlines() if line.strip()]
        for entry in extra_roots:
            if not Path(entry).expanduser().is_absolute():
                raise SettingsError(
                    f"'{entry}' is not a full path. Give each extra folder as a full path."
                )
        config_.root = (root.value or "").strip()
        config_.allowed_roots = extra_roots
        config_.preapproved_folders = [
            line.strip() for line in (free.value or "").splitlines() if line.strip()
        ]
        return None

    return apply


def build_images(settings: Settings, models: ModelChoices, module: Module | None) -> Applier:
    _banner_if_off(module)
    config_ = settings.modules.images
    model = ui.select(
        _options(models.image, config_.model, "(the smallest image model Lemonade has downloaded)"),
        value=config_.model,
        label="Image model",
    ).classes("w-full")
    model.mark("images-model")
    with ui.row().classes("w-full no-wrap gap-2"):
        width = (
            ui.number(
                "Default width",
                value=config_.width,
                min=256,
                max=config_.max_side,
                step=64,
                precision=0,
            )
            .classes("flex-grow")
            .mark("images-width")
        )
        height = ui.number(
            "Default height",
            value=config_.height,
            min=256,
            max=config_.max_side,
            step=64,
            precision=0,
        ).classes("flex-grow")
    _note(
        "Bigger pictures take much longer and use more memory. Blank boxes below mean the model's own good defaults."
    )
    with ui.row().classes("w-full no-wrap gap-2"):
        steps = ui.number("Steps", value=config_.steps, min=1, max=200, precision=0).props(
            "clearable"
        )
        cfg = ui.number("CFG scale", value=config_.cfg_scale, min=0, max=30, step=0.5).props(
            "clearable"
        )
        seed = ui.number("Seed (-1 = random)", value=config_.seed, precision=0).props("clearable")
        for box, marker in ((steps, "images-steps"), (cfg, "images-cfg"), (seed, "images-seed")):
            box.classes("flex-grow").mark(marker)

    def apply() -> str | None:
        config_.model = model.value or ""
        config_.width = int(width.value or config_.width)
        config_.height = int(height.value or config_.height)
        config_.steps = _optional_int(steps.value)
        config_.cfg_scale = None if cfg.value in (None, "") else float(cfg.value)
        chosen_seed = _optional_int(seed.value)
        config_.seed = -1 if chosen_seed is None else chosen_seed  # blank means random too
        return None

    return apply


def build_speech(settings: Settings, models: ModelChoices, module: Module | None) -> Applier:
    _banner_if_off(module)
    config_ = settings.modules.speech
    model = ui.select(
        _options(
            models.transcription,
            config_.model,
            "(a Moonshine or Whisper model Lemonade has downloaded)",
        ),
        value=config_.model,
        label="Speech-to-text model",
    ).classes("w-full")
    model.mark("speech-model")
    language = (
        ui.input("Language (optional)", value=config_.language, placeholder="en")
        .props("outlined dense")
        .classes("w-full")
        .mark("speech-language")
    )
    live = ui.switch("Live dictation: show the words while I speak", value=config_.live).mark(
        "speech-live"
    )
    live_model = ui.select(
        _options(
            models.realtime,
            config_.live_model,
            "(the best live-capable model Lemonade has downloaded)",
        ),
        value=config_.live_model,
        label="Live dictation model",
    ).classes("w-full")
    live_model.mark("speech-live-model")
    _note(
        "Live dictation streams the microphone to your Lemonade Server as you speak, and the words appear in the "
        "message box, as drafts that settle into sentences at each pause. It needs a model that can transcribe live "
        "(the Moonshine streaming models, or Whisper). Switched off, the words arrive in one go after you press stop."
    )
    _note(
        "The microphone button beside the message box records in your browser and sends the recording to your own "
        "Lemonade Server, which turns it into text. Nothing goes to any other service. A short language code such as "
        "en makes the model quicker and surer; leave it blank to let the model decide."
    )
    _note(
        "Your browser only allows the microphone on a secure address (https:// or localhost). From another computer "
        'over plain http, start Citraia with --https (the browser asks once to continue past a "not secure" warning), '
        "tunnel the port over SSH or allow the address in the browser's own settings "
        "(Chrome: chrome://flags/#unsafely-treat-insecure-origin-as-secure, Edge: edge://flags/#unsafely-treat-insecure-origin-as-secure; add this page's address, for example http://server:8080). Only do that on your own network."
    )
    if not models.transcription:
        _note("Lemonade has no speech-to-text model downloaded yet. Whisper-Small is a good start.")

    ui.separator().classes("q-my-sm")
    read_aloud = ui.switch("Read every reply aloud", value=config_.read_aloud).mark(
        "speech-read-aloud"
    )
    voice_model = ui.select(
        _options(
            models.speech_out,
            config_.voice_model,
            "(a text-to-speech model Lemonade has downloaded)",
        ),
        value=config_.voice_model,
        label="Text-to-speech model",
    ).classes("w-full")
    voice_model.mark("speech-voice-model")
    voices = dict(VOICES)
    if config_.voice and config_.voice not in voices:
        voices[config_.voice] = config_.voice
    voice = ui.select(voices, value=config_.voice or None, label="Voice").classes("w-full")
    voice.mark("speech-voice")
    speed = (
        ui.number("Speaking speed", value=config_.speed, min=0.5, max=2.0, step=0.1, precision=1)
        .props("outlined dense")
        .classes("w-full")
        .mark("speech-speed")
    )
    pitch = (
        ui.number(
            "Pitch (semitones, 0 is normal)",
            value=config_.pitch,
            min=-6,
            max=12,
            step=0.5,
            precision=1,
        )
        .props("outlined dense")
        .classes("w-full")
        .mark("speech-pitch")
    )
    pause = (
        ui.number(
            "Pause between sentences (seconds)",
            value=config_.pause,
            min=0,
            max=3,
            step=0.1,
            precision=1,
        )
        .props("outlined dense")
        .classes("w-full")
        .mark("speech-pause")
    )
    paragraph_pause = (
        ui.number(
            "Pause after a paragraph, list item or heading (seconds)",
            value=config_.paragraph_pause,
            min=0,
            max=3,
            step=0.1,
            precision=1,
        )
        .props("outlined dense")
        .classes("w-full")
        .mark("speech-paragraph-pause")
    )

    async def try_voice() -> None:
        # The values in the form, before they are saved.
        options = {
            "voice": voice.value or "",
            "model": voice_model.value or "",
            "speed": speed.value or 1.0,
            "pitch": pitch.value or 0.0,
            "pause": pause.value or 0.0,
            "paragraph_pause": paragraph_pause.value or 0.0,
        }
        try_button.props(add="loading")
        try:
            problem = await ui.run_javascript(sample_js(options), timeout=90)
        except TimeoutError:
            problem = "The voice took too long to answer."
        finally:
            try_button.props(remove="loading")
        if problem:
            ui.notify(
                str(problem), type="warning", multi_line=True, close_button="✕", timeout=15000
            )

    try_button = ui.button("Try this voice", icon="volume_up", on_click=try_voice).props(
        "outline no-caps"
    )
    try_button.mark("speech-try-voice")
    _note(
        "Every answer has a speaker button that reads it aloud. With the switch on, each reply is read as it arrives: "
        "the first sentence is spoken while the model is still writing the rest, and the avatar's mouth follows the "
        "voice. Code, tables and web addresses are skipped. The voice is made by a text-to-speech model on your own "
        "Lemonade Server (kokoro-v1), and the sound goes to this browser. Pitch raises or lowers the voice in "
        "semitones (12 is an octave) without changing how fast it speaks: a few semitones up gives a smaller, "
        "lighter voice. Try this voice says a short sentence with what is in the form, before you save."
    )
    if not models.speech_out:
        _note(
            "Lemonade has no text-to-speech model downloaded yet. Download kokoro-v1 in Lemonade to use this."
        )

    def apply() -> str | None:
        config_.model = model.value or ""
        config_.language = (language.value or "").strip()
        config_.live = bool(live.value)
        config_.live_model = live_model.value or ""
        config_.read_aloud = bool(read_aloud.value)
        config_.voice_model = voice_model.value or ""
        config_.voice = voice.value or ""
        if speed.value:
            config_.speed = max(0.5, min(2.0, float(speed.value)))
        config_.pitch = max(-6.0, min(12.0, float(pitch.value or 0.0)))
        config_.pause = max(0.0, min(3.0, float(pause.value or 0.0)))
        config_.paragraph_pause = max(0.0, min(3.0, float(paragraph_pause.value or 0.0)))
        return None

    return apply


# --- Memory ----------------------------------------------------------------------------------------------------


def build_memory(settings: Settings, module: MemoryModule | None) -> Applier:
    _banner_if_off(module)
    ui.label("Conversation compaction").classes("text-weight-medium")
    slider = ui.slider(min=0, max=95, step=5, value=settings.assistant.compaction_percent)
    slider.props("label-always").mark("memory-compaction")
    summary = ui.label().classes("text-caption lr-muted")
    summary.bind_text_from(
        slider,
        "value",
        lambda v: (
            f"Summarise the older messages when the chat fills {int(v)}% of the model's memory."
            if v
            else "Never summarise: a chat that outgrows the model's memory will fail."
        ),
    )
    learn = ui.switch("Learn facts from my messages", value=settings.modules.memory.extract_facts)
    learn.mark("memory-learn")
    _note(
        "After each reply the assistant picks out lasting facts about you. Needs an embedding model in Lemonade to find them again."
    )

    if module is not None:
        ui.separator()
        _note("The settings above need Save. The list below acts at once.")
        build_memories(module)

    def apply() -> str | None:
        settings.assistant.compaction_percent = int(slider.value)
        settings.modules.memory.extract_facts = bool(learn.value)
        return None

    return apply


# --- Auto-backup -----------------------------------------------------------------------------------------------


def build_backup(settings: Settings, module: AutoBackupModule | None) -> Applier:
    config_ = settings.modules.backup
    _banner_if_off(module)
    _note(
        "Periodically zips your whole data folder (database, generated images, workspace files, settings) to a separate "
        "folder as a safety net, with no AI involved. Checked a few times a day; a new backup is made once the interval "
        "below has passed. The backup folder is kept outside the data folder on purpose: storing backups inside the "
        "folder being backed up would make each new backup include every previous one."
    )
    with ui.row().classes("w-full no-wrap gap-2"):
        interval = (
            ui.number(
                "Back up every N days", value=config_.interval_days, min=1, max=365, precision=0
            )
            .classes("flex-grow")
            .mark("backup-interval")
        )
        keep = ui.number(
            "Keep this many zips", value=config_.keep_count, min=1, max=100, precision=0
        ).classes("flex-grow")
    folder = (
        ui.input("Backup folder", value=config_.backup_folder).props("outlined").classes("w-full")
    )
    folder.mark("backup-folder")
    _note(
        "A relative folder is placed beside the data folder. Environment variables and ~ are expanded."
    )

    status = ui.label().classes("text-caption").mark("backup-status")

    def show_status() -> None:
        if module is None:
            status.text = ""
            return
        info = module.status()
        when = info.last.astimezone().strftime("%a %d %b %Y %H:%M") if info.last else "never"
        status.text = f"Last backup: {when}. {info.count} zip(s) kept in {info.folder}"

    async def back_up_now() -> None:
        if module is None:
            return
        try:
            result = await module.backup_now()
        except BackupError as error:
            ui.notify(str(error), type="negative", multi_line=True, close_button="✕")
            return
        ui.notify(f"Backed up {result.files} files to {result.path.name}", type="positive")
        show_status()

    show_status()
    ui.button("Back up now", icon="backup", on_click=back_up_now).props("outline").mark(
        "backup-now"
    )
    _note(
        "Uses the folder and keep count already saved. Press Save first if you just changed them."
    )

    def apply() -> str | None:
        config_.interval_days = int(interval.value or config_.interval_days)
        config_.keep_count = int(keep.value or config_.keep_count)
        config_.backup_folder = (folder.value or "").strip() or "data_backups"
        return None

    return apply


# --- Modules ---------------------------------------------------------------------------------------------------


def module_summary(module: Module) -> str:
    """The line under a module's switch: what it does, and the names of its tools (unless the module opts out)."""
    tool_names = (
        ", ".join(tool.name for tool in module.get_tools()) if module.list_tools_in_settings else ""
    )
    return f"{module.description} Tools: {tool_names}." if tool_names else module.description


def build_modules(settings: Settings, registry: ModuleRegistry | None) -> Applier:
    if registry is None:
        _note("Modules are not available.")
        return lambda: None
    _note(
        "Each module gives the assistant some tools (or, for Auto-backup, does housekeeping). Switch them on or off here and "
        "press Save; the change applies straight away. Each module's own options are in its section."
    )
    switches: dict[str, ui.switch] = {}
    for module in registry.modules:
        with ui.column().classes("w-full gap-0"):
            switches[module.config_key] = ui.switch(module.name, value=module.enabled)
            ui.label(module_summary(module)).classes("text-caption lr-muted q-ml-xl")
    rounds = (
        ui.number(
            "Most tool rounds for one message",
            value=settings.modules.max_tool_rounds,
            min=1,
            max=100,
            precision=0,
        )
        .props("outlined dense")
        .classes("w-full q-mt-sm")
    )

    piece = (
        ui.number(
            "Longest piece of a tool result (characters)",
            value=settings.modules.max_tool_output_chars,
            min=500,
            max=1_000_000,
            step=5000,
            precision=0,
        )
        .props("outlined dense")
        .classes("w-full q-mt-sm")
        .mark("modules-output-chars")
    )
    _note(
        "A long result (a big web page, say) is given to the model in pieces of this size, and the model asks for the "
        "next piece with the built-in read_more tool. About four characters make a token, so 40,000 is about 10,000 "
        "tokens. Raise it if your model has a large context window; lower it if the window is small."
    )

    def apply() -> str | None:
        for key, switch in switches.items():
            settings.modules.enabled[key] = bool(switch.value)
        if rounds.value:
            settings.modules.max_tool_rounds = max(1, min(100, int(rounds.value)))
        if piece.value:
            settings.modules.max_tool_output_chars = max(500, min(1_000_000, int(piece.value)))
            registry.max_output_chars = (
                settings.modules.max_tool_output_chars
            )  # the next result already uses it
        return None

    return apply
