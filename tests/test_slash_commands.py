"""Slash commands in the message box: answered by the app itself, never sent to the model or saved."""

from __future__ import annotations

from nicegui import ui
from nicegui.testing import User

from lemonrind.webui import slash
from lemonrind.webui.context import AppContext
from tests.test_webui import FakeLemonade, send

# --- reading what was typed ------------------------------------------------------------------------------------


def test_parse_splits_the_command_from_the_rest_and_ignores_ordinary_messages():
    assert slash.parse("/model  qwen 3 ") == ("model", "qwen 3")
    assert slash.parse("/HELP") == ("help", "")
    assert slash.parse("hello /help") is None
    assert slash.parse("//etc/hosts is a file") is None  # a message that really starts with a slash
    assert slash.unescape("//etc/hosts is a file") == "/etc/hosts is a file"
    assert slash.unescape("plain") == "plain"


def test_a_unique_start_of_a_name_is_enough():
    assert slash.resolve("sta") is not None and slash.resolve("sta").name == "status"  # type: ignore[union-attr]
    assert slash.resolve("m") is None  # models, model and memories all start with m
    assert slash.resolve("model").name == "model"  # type: ignore[union-attr]  # exact beats longer names


def test_suggestions_follow_what_is_typed_until_a_space():
    assert [c.name for c in slash.suggestions("/mo")] == ["models", "model"]
    assert len(slash.suggestions("/")) == len(slash.COMMANDS)
    assert slash.suggestions("/model qwen") == []
    assert slash.suggestions("hello") == [] and slash.suggestions("//x") == []


# --- in the page ------------------------------------------------------------------------------------------------


async def test_help_is_answered_by_the_app_without_asking_the_model_or_saving_a_chat(
    user: User, web: AppContext
):
    lemonade: FakeLemonade = web.client  # type: ignore[assignment]
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/help")

    await user.should_see(marker="command-note")
    await user.should_see("not sent to the assistant")
    await user.should_see("/remember <fact>")
    assert lemonade.requests == []  # the model was never asked
    assert web.repo.list_sessions() == []  # nothing was saved
    box = next(iter(user.find(marker="message-input").elements))
    assert isinstance(box, ui.textarea) and box.value == ""  # the box is cleared


async def test_status_models_and_tools_describe_the_app(user: User, web: AppContext):
    lemonade: FakeLemonade = web.client  # type: ignore[assignment]
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/status")
    await user.should_see("Fake-Chat (loaded)")
    await user.should_see("processor 12%, graphics 40%")

    await send(user, "/models")
    await user.should_see("Fake-Chat (chosen, loaded)")

    await send(user, "/tools")
    await user.should_see("Memory")
    assert lemonade.requests == []


async def test_remember_memories_and_forget_work_together(user: User, web: AppContext):
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/remember I prefer metric units")
    await user.should_see("Remembered.")
    await send(user, "/memories")
    await user.should_see("1. I prefer metric units")
    await send(user, "/forget 1")
    await user.should_see("Forgot: I prefer metric units")
    await send(user, "/forget 9")
    await user.should_see("Give the number of a memory")


async def test_unknown_and_unmatched_commands_say_so(user: User, web: AppContext):
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/frobnicate")
    await user.should_see("There is no command")
    await send(user, "/model nothing-like-this")
    await user.should_see("No chat model matches")


async def test_a_double_slash_sends_the_message_with_one_slash(user: User, web: AppContext):
    lemonade: FakeLemonade = web.client  # type: ignore[assignment]
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "//etc/hosts, what is it for?")

    await user.should_see("Paris.")  # the fake model's reply
    asked = [m["content"] for m in lemonade.requests[0] if m["role"] == "user"]
    assert asked and asked[-1].endswith("/etc/hosts, what is it for?")
    assert not asked[-1].endswith("//etc/hosts, what is it for?")


async def test_typing_a_slash_offers_the_matching_commands(user: User, web: AppContext):
    await user.open("/")
    await user.should_see("Lemonade healthy")

    user.find(marker="message-input").type("/mem")

    await user.should_see(marker="command-suggestions")
    await user.should_see("What the assistant remembers about you, numbered")
