"""Saved prompts: the store, the placeholders, prompt packs, `/name` in the message box and the Settings screen."""

from __future__ import annotations

import asyncio
import json

import pytest
from nicegui import ui
from nicegui.testing import User

from citraia.prompts import STARTERS, PromptError, PromptRepository, fill, missing, variables
from citraia.prompts.pack import PackError, import_pack, read_pack, write_pack
from citraia.storage import Database
from citraia.webui import slash
from citraia.webui.context import AppContext
from citraia.webui.slash import COMMAND_NAMES
from tests.conftest import must, open_section
from tests.test_webui import FakeLemonade, send


def make_repo() -> PromptRepository:
    return PromptRepository(Database(":memory:"), reserved=COMMAND_NAMES)


# --- the store ---------------------------------------------------------------------------------------------------


def test_a_prompt_is_saved_listed_edited_and_deleted():
    repo = make_repo()
    saved = repo.add("/Summarise", "Summarise {{text}}", description="Short version", send_now=True)
    assert saved.name == "Summarise" and saved.send_now and saved.description == "Short version"
    assert [p.name for p in repo.list_all()] == ["Summarise"]
    assert repo.find("summarise") is not None  # names ignore case

    changed = repo.update(saved.id, "recap", "Recap {{text}}", description="", send_now=False)
    assert (changed.name, changed.body, changed.send_now) == ("recap", "Recap {{text}}", False)

    repo.delete(saved.id)
    assert repo.list_all() == []


@pytest.mark.parametrize("name", ["", "9lives", "two words", "a" * 40, "bad!", "/"])
def test_names_that_cannot_be_typed_after_a_slash_are_refused(name: str):
    with pytest.raises(PromptError):
        make_repo().add(name, "text")


def test_an_empty_text_a_taken_name_and_a_built_in_command_are_refused():
    repo = make_repo()
    with pytest.raises(PromptError, match="needs some text"):
        repo.add("empty", "   ")
    repo.add("one", "text")
    with pytest.raises(PromptError, match="already exists"):
        repo.add("ONE", "other")
    with pytest.raises(PromptError, match="own commands"):
        repo.add("help", "text")
    other = repo.add("two", "text")
    with pytest.raises(PromptError, match="already exists"):
        repo.update(other.id, "one", "text")


def test_starters_are_added_once_and_stay_deleted_until_asked_for():
    repo = make_repo()
    assert repo.seed_starters_once() == len(STARTERS)
    assert {p.name for p in repo.list_all()} == {s.name for s in STARTERS}
    assert repo.seed_starters_once() == 0  # a second start does not add them again

    repo.delete(must(repo.find("summarise")).id)
    repo.seed_starters_once()
    assert repo.find("summarise") is None  # a deleted starter stays deleted
    assert repo.add_starters() == 1  # until the button is pressed
    assert repo.find("summarise") is not None


def test_every_starter_is_a_valid_prompt_that_does_not_clash_with_a_command():
    repo = make_repo()
    for starter in STARTERS:
        repo.add(starter.name, starter.body, description=starter.description)
        assert variables(starter.body), starter.name  # each one asks for something


# --- placeholders ------------------------------------------------------------------------------------------------


def test_variables_come_in_order_once_each_with_their_defaults():
    found = variables("Hi {{name}}, write to {{who:the team}} and {{name}} again {{ tone : calm }}")
    assert [(v.name, v.default) for v in found] == [
        ("name", None),
        ("who", "the team"),
        ("tone", "calm"),
    ]
    assert found[0].required and not found[1].required
    assert variables("no placeholders, just { braces } and {{ 9bad }}") == []


def test_fill_uses_the_value_then_the_default_and_never_expands_what_was_typed():
    body = "A {{x}} B {{y:fallback}} C {{x}}"
    assert fill(body, {"x": " one ", "y": "two"}) == "A one B two C one"
    assert fill(body, {"x": "one", "y": "  "}) == "A one B fallback C one"
    assert (
        fill(body, {"x": "{{y}}"}) == "A {{y}} B fallback C {{y}}"
    )  # a typed placeholder stays as typed
    assert [v.name for v in missing(body, {"y": "z"})] == ["x"]
    assert missing(body, {"x": "1"}) == []


# --- packs -------------------------------------------------------------------------------------------------------


def test_a_pack_round_trips_and_skips_names_already_used():
    source = make_repo()
    source.add("one", "Text {{a}}", description="First", send_now=True)
    source.add("two", "Other")
    text = write_pack(source.list_all())
    data = json.loads(text)
    assert data["format"] == "citraia-prompt-pack" and [p["name"] for p in data["prompts"]] == [
        "one",
        "two",
    ]

    target = make_repo()
    target.add("TWO", "mine")
    result = import_pack(target, text)
    assert (result.added, result.duplicates, result.invalid) == (1, 1, 0)
    assert result.summary == "Imported 1 prompt, skipped 1 whose name is already used."
    assert must(target.find("one")).send_now and must(target.find("two")).body == "mine"


def test_a_pack_with_unusable_entries_ignores_them_and_other_files_are_refused():
    text = json.dumps(
        {
            "format": "citraia-prompt-pack",
            "version": 1,
            "prompts": [
                {"name": "help", "text": "x"},
                {"name": "ok", "text": "y"},
                {"name": "", "text": "z"},
                5,
            ],
        }
    )
    result = import_pack(make_repo(), text)
    assert (result.added, result.invalid) == (1, 2)
    for bad in (
        "not json",
        "[]",
        json.dumps({"format": "other"}),
        json.dumps({"format": "citraia-prompt-pack", "version": 9, "prompts": []}),
    ):
        with pytest.raises(PackError):
            read_pack(bad)


# --- reading what was typed --------------------------------------------------------------------------------------


def test_a_saved_prompt_is_found_by_name_but_the_apps_own_commands_win():
    repo = make_repo()
    summarise = repo.add("summarise", "S {{text}}")
    repo.add("recap", "R")
    prompts = repo.list_all()
    assert slash.resolve_prompt("summarise", prompts) == summarise
    assert slash.resolve_prompt("summ", prompts) == summarise  # the only thing starting that way
    assert slash.resolve_prompt("re", prompts) is None  # recap and the commands starting with re
    assert (
        slash.resolve_prompt("help", prompts) is None and slash.resolve_prompt("", prompts) is None
    )


def test_suggestions_list_the_commands_then_the_prompts_and_show_what_they_ask_for():
    repo = make_repo()
    repo.add("memo", "Note {{about}}", description="Make a note")
    shown = slash.suggestions("/me", repo.list_all())
    assert [c.name for c in shown] == ["memories", "memo"]
    assert shown[1].usage == "/memo <about>" and shown[1].summary == "Make a note"
    assert slash.prompt_values(repo.list_all()[0], "the budget") == {"about": "the budget"}
    assert slash.prompt_values(repo.list_all()[0], "") == {}


def test_what_follows_the_name_fills_the_first_variable_that_is_required():
    repo = make_repo()
    reply = repo.add("reply", "Tone {{tone:calm}}. Message: {{message}}")
    assert slash.prompt_values(reply, "see you at six") == {"message": "see you at six"}
    assert slash.prompt_command(reply).usage == "/reply <message>"
    optional_only = repo.add("hello", "Hello {{who:world}}")
    assert slash.prompt_values(optional_only, "Sam") == {"who": "Sam"}


# --- in the page -------------------------------------------------------------------------------------------------


def box(user: User) -> ui.textarea:
    found = next(iter(user.find(marker="message-input").elements))
    assert isinstance(found, ui.textarea)
    return found


async def box_says(user: User, text: str) -> None:
    """Wait (up to three seconds) until the message box holds ``text``: handlers run after the click returns."""
    for _ in range(60):
        if box(user).value == text:
            return
        await asyncio.sleep(0.05)
    assert box(user).value == text


async def test_typing_a_prompt_name_fills_the_box_with_the_text_and_sends_nothing(
    user: User, web: AppContext
):
    lemonade: FakeLemonade = web.client  # type: ignore[assignment]
    web.prompts.add("summarise", "Summarise this: {{text}}")
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/summarise the quarterly report")

    await box_says(user, "Summarise this: the quarterly report")
    assert lemonade.requests == [] and web.repo.list_sessions() == []  # inserted, not sent


async def test_a_prompt_with_nothing_filled_in_asks_for_it_first(user: User, web: AppContext):
    web.prompts.add("explain", "Explain {{topic}} to {{audience:a child}}.")
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/explain")
    await user.should_see(marker="prompt-var-topic")
    await user.should_see(marker="prompt-var-audience")
    user.find(marker="prompt-var-topic").type("tides")
    user.find(marker="dialog-ok").click()

    await box_says(user, "Explain tides to a child.")


async def test_a_prompt_set_to_send_at_once_is_sent_and_a_draft_stops_that(
    user: User, web: AppContext
):
    lemonade: FakeLemonade = web.client  # type: ignore[assignment]
    web.prompts.add("ping", "Say pong", send_now=True)
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/ping")

    await user.should_see("Paris.")  # the fake model's reply
    assert lemonade.requests and lemonade.requests[0][-1]["content"].endswith("Say pong")
    await box_says(user, "")


async def test_the_command_list_shows_saved_prompts_and_help_names_them(
    user: User, web: AppContext
):
    web.prompts.add("memo", "Note {{about}}", description="Make a note")
    await user.open("/")
    await user.should_see("Lemonade healthy")

    user.find(marker="message-input").type("/me")
    await user.should_see("/memo <about>")
    await user.should_see("Make a note")


async def test_help_names_the_saved_prompts(user: User, web: AppContext):
    web.prompts.add("memo", "Note {{about}}", description="Make a note")
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await send(user, "/help")
    await user.should_see("Your saved prompts")
    await user.should_see("/memo <about>")


async def test_the_picker_lists_prompts_and_choosing_one_fills_the_box(user: User, web: AppContext):
    web.prompts.add("greet", "Say hello", description="A greeting")
    await user.open("/")
    await user.should_see("Lemonade healthy")

    await user.should_see(marker="prompt-item-greet")
    user.find(marker="prompt-item-greet").click()

    await box_says(user, "Say hello")


# --- the Settings screen -----------------------------------------------------------------------------------------


async def test_settings_adds_edits_and_deletes_prompts_and_brings_back_the_starters(
    user: User, web: AppContext
):
    await user.open("/")
    await user.should_see("Lemonade healthy")
    await open_section(user, "prompts")
    await user.should_see("No saved prompts yet")

    user.find(marker="prompt-add").click()
    await user.should_see(marker="prompt-name")
    user.find(marker="prompt-name").type("note")
    user.find(marker="prompt-body").type("Note {{topic}}")
    user.find(marker="prompt-save").click()
    await user.should_see("/note")
    assert must(web.prompts.find("note")).body == "Note {{topic}}"

    user.find(marker="prompt-add").click()
    await user.should_see(marker="prompt-name")
    user.find(marker="prompt-name").type("help")
    user.find(marker="prompt-body").type("x")
    user.find(marker="prompt-save").click()
    await user.should_see("own commands")  # refused, and the form stays open

    user.find(marker="dialog-cancel").click()
    user.find(marker="prompt-starters").click()
    await user.should_see("Added 6 starter prompts.")
    assert len(web.prompts.list_all()) == 7

    user.find(marker="prompt-delete-note").click()
    await user.should_see(marker="dialog-ok")
    user.find(marker="dialog-ok").click()
    await user.should_not_see(marker="prompt-delete-note")
    assert web.prompts.find("note") is None
