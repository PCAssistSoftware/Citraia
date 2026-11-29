"""Slash commands typed in the message box (``/help``, ``/status`` and so on).

A message that starts with ``/`` is a command for the app itself: it is answered at once by this module, shown as a
note in the chat, and never sent to the model or saved with the chat, so it costs no tokens and works with no model
loaded. A message that really starts with a slash is sent by beginning it with ``//`` (the first one is dropped).

Python ideas used here:

* A ``dataclass`` table of the commands, used both to answer ``/help`` and for the suggestions shown while typing.
* ``str.partition`` to split ``"/model qwen"`` into the command and the rest in one step.
* Callables passed in (``new_chat``, ``switch_model`` ...) so this module needs nothing from the page itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from lemonrind.lemonade.client import LemonadeClient, LemonadeError
from lemonrind.modules.memory import MemoryModule
from lemonrind.modules.registry import ModuleRegistry


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    usage: str
    summary: str


COMMANDS = [
    Command("help", "/help", "List these commands"),
    Command("status", "/status", "Lemonade, the chosen model and how busy the server is"),
    Command("models", "/models", "The models on the server, by kind"),
    Command("model", "/model <name>", "Switch the chat model (part of the name is enough)"),
    Command("tools", "/tools", "The switched-on modules and the tools they give the assistant"),
    Command("memories", "/memories", "What the assistant remembers about you, numbered"),
    Command("remember", "/remember <fact>", "Remember a fact straight away"),
    Command("forget", "/forget <number>", "Forget one memory (its number from /memories)"),
    Command("new", "/new", "Start a new chat"),
]
_BY_NAME = {c.name: c for c in COMMANDS}


def parse(text: str) -> tuple[str, str] | None:
    """``("model", "qwen")`` for ``/model qwen``; ``None`` for an ordinary message (``//...`` included)."""
    text = text.strip()
    if not text.startswith("/") or text.startswith("//"):
        return None
    name, _, rest = text[1:].partition(" ")
    return name.lower(), rest.strip()


def resolve(name: str) -> Command | None:
    """The command meant: an exact name, or the only one starting with what was typed (``/sta`` is ``/status``)."""
    if name in _BY_NAME:
        return _BY_NAME[name]
    matches = [c for c in COMMANDS if c.name.startswith(name)] if name else []
    return matches[0] if len(matches) == 1 else None


def suggestions(text: str) -> list[Command]:
    """The commands to offer while ``text`` is being typed: after a ``/`` and before any space."""
    if not text.startswith("/") or text.startswith("//") or " " in text:
        return []
    typed = text[1:].lower()
    return [c for c in COMMANDS if c.name.startswith(typed)]


def unescape(text: str) -> str:
    """The message to send for text typed as ``//...`` (a message that really begins with a slash)."""
    return text[1:] if text.lstrip().startswith("//") else text


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f}%"


class SlashCommands:
    """Answers the commands. Returns Markdown to show, or ``None`` when the command shows its own result."""

    def __init__(
        self,
        *,
        client: LemonadeClient,
        modules: ModuleRegistry | None,
        base_url: str,
        current_model: Callable[[], str],
        memory: Callable[[], MemoryModule | None],
        new_chat: Callable[[], None],
        switch_model: Callable[[str], Awaitable[bool]],
    ) -> None:
        self.client = client
        self.modules = modules
        self.base_url = base_url
        self.current_model = current_model
        self.memory = memory
        self.new_chat = new_chat
        self.switch_model = switch_model

    async def run(self, name: str, rest: str) -> str | None:
        command = resolve(name)
        if command is None:
            return f"There is no command `/{name}`. Type `/help` to see them all."
        handler = getattr(self, f"_{command.name}")
        return await handler(rest)

    async def _help(self, _: str) -> str:
        lines = [f"- `{c.usage}`: {c.summary}" for c in COMMANDS]
        return (
            "Commands are answered by the app straight away and are not sent to the assistant.\n\n"
            + "\n".join(lines)
            + "\n\nTo send a message that starts with a slash, begin it with `//`."
        )

    async def _status(self, _: str) -> str:
        try:
            health = await self.client.health()
        except LemonadeError as error:
            return f"**Lemonade:** cannot be reached at {self.base_url} ({error})."
        loaded = [m.model_name for m in health.all_models_loaded]
        model = self.current_model()
        lines = [
            f"**Lemonade:** {'healthy' if health.is_ok else health.status}, at {self.base_url}",
            f"**Chat model:** {model or 'none chosen'}"
            + (f" ({'loaded' if model in loaded else 'not loaded'})" if model else ""),
            f"**Loaded now:** {', '.join(loaded) or 'nothing'}",
        ]
        try:
            stats = await self.client.system_stats()
            gpu = stats.primary_gpu
            load = (
                f"processor {_percent(stats.cpu_percent)}, graphics {_percent(stats.gpu_percent)}"
            )
            if gpu and gpu.memory_used_gb is not None and gpu.memory_total_gb:
                load += (
                    f", graphics memory {gpu.memory_used_gb:.1f} of {gpu.memory_total_gb:.0f} GB"
                )
            if stats.memory_gb is not None:
                load += f", main memory in use {stats.memory_gb:.1f} GB"
            lines.append(f"**Server load:** {load}")
        except LemonadeError:
            pass  # older Lemonade versions do not report it
        if (memory := self.memory()) is not None:
            remembered = memory.repo.list_all()
            pinned = sum(m.pinned for m in remembered)
            lines.append(f"**Memories:** {len(remembered)} ({pinned} pinned)")
        if self.modules is not None:
            on = [m for m in self.modules.modules if m.enabled]
            lines.append(f"**Modules:** {len(on)} of {len(self.modules.modules)} switched on")
        return "\n\n".join(lines)

    async def _models(self, _: str) -> str:
        try:
            models = await self.client.list_models()
            loaded = {m.model_name for m in (await self.client.health()).all_models_loaded}
        except LemonadeError as error:
            return f"Cannot list the models: {error}"
        current = self.current_model()
        sections = []
        for kind, title in (
            ("chat", "Chat"),
            ("image", "Pictures"),
            ("embedding", "Embedding"),
            ("other", "Other"),
        ):
            names = sorted(m.id for m in models if m.category == kind)
            if not names:
                continue
            rows = []
            for name in names:
                marks = [
                    label
                    for label, on in (("chosen", name == current), ("loaded", name in loaded))
                    if on
                ]
                rows.append(f"- {name}" + (f" ({', '.join(marks)})" if marks else ""))
            sections.append(f"**{title}**\n\n" + "\n".join(rows))
        return "\n\n".join(sections) or "No models are downloaded on this Lemonade."

    async def _model(self, rest: str) -> str:
        if not rest:
            return f"The chat model is {self.current_model() or 'not chosen yet'}. Use `/model <name>` to switch."
        try:
            chat = [m.id for m in await self.client.list_models() if m.category == "chat"]
        except LemonadeError as error:
            return f"Cannot list the models: {error}"
        wanted = rest.lower()
        exact = [name for name in chat if name.lower() == wanted]
        matches = exact or [name for name in chat if wanted in name.lower()]
        if not matches:
            return f"No chat model matches '{rest}'. Type `/models` to see them."
        if len(matches) > 1:
            return f"'{rest}' matches several chat models; be more precise:\n\n" + "\n".join(
                f"- {name}" for name in matches
            )
        if await self.switch_model(matches[0]):
            return f"Switched to {matches[0]}."
        return f"Stayed on {self.current_model() or 'the current model'}."

    async def _tools(self, _: str) -> str:
        if self.modules is None:
            return "No modules are set up."
        sections = []
        for module in self.modules.modules:
            if not module.enabled:
                continue
            try:
                tools = [tool.name for tool in module.get_tools()]
            except (
                Exception
            ):  # a module that cannot list its tools right now (an MCP server that is down)
                tools = []
            listed = (
                f": {', '.join(f'`{t}`' for t in tools)}" if tools else " (no tools of its own)"
            )
            sections.append(f"- **{module.name}**{listed}")
        off = [m.name for m in self.modules.modules if not m.enabled]
        text = "\n".join(sections) or "No modules are switched on."
        if off:
            text += f"\n\nSwitched off: {', '.join(off)} (Settings > Modules)."
        return text

    def _memory_or_message(self) -> MemoryModule | str:
        memory = self.memory()
        return (
            memory
            if memory is not None
            else "The Memory module is switched off (Settings > Modules)."
        )

    async def _memories(self, _: str) -> str:
        memory = self._memory_or_message()
        if isinstance(memory, str):
            return memory
        remembered = memory.repo.list_all()
        if not remembered:
            return "Nothing is remembered yet."
        rows = [
            f"{number}. {m.content}" + (" (pinned)" if m.pinned else "")
            for number, m in enumerate(remembered, start=1)
        ]
        return (
            "\n".join(rows) + "\n\n`/forget <number>` forgets one; Settings > Memories edits them."
        )

    async def _remember(self, rest: str) -> str:
        memory = self._memory_or_message()
        if isinstance(memory, str):
            return memory
        if not rest:
            return "Say what to remember, e.g. `/remember I prefer metric units`."
        saved = await memory.save_fact(rest, pinned=False)
        return "Remembered." if saved else "Something very similar is already remembered."

    async def _forget(self, rest: str) -> str:
        memory = self._memory_or_message()
        if isinstance(memory, str):
            return memory
        remembered = memory.repo.list_all()
        if not rest.isdigit() or not 1 <= int(rest) <= len(remembered):
            return "Give the number of a memory from `/memories`, e.g. `/forget 2`."
        chosen = remembered[int(rest) - 1]
        memory.repo.delete(chosen.id)
        return f"Forgot: {chosen.content}"

    async def _new(self, _: str) -> None:
        self.new_chat()
        return None
