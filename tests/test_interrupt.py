"""Interrupt: the running reply is stopped but kept (marked), and the new message is sent with a note about when."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from nicegui.testing import User

from citraia.chats import STEERING_PREFIX
from citraia.chats.conversation import (
    INTERRUPTED_EMPTY,
    INTERRUPTED_RESULT,
    interrupted_text,
    with_prefix,
)
from citraia.lemonade import ChatEvent, Finished, ReasoningDelta, TextDelta
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.events import RequestStats
from citraia.webui.context import set_context
from citraia.webui.page import register_pages
from tests.test_queued_message import HeldReply, until_requested
from tests.test_settings_sections import settle
from tests.test_tool_loop import FakeTools, RoundsStreamer, answer_round, make, tool_round
from tests.test_webui import make_context, send


class Stalls(RoundsStreamer):
    """Sends the given events, then waits for ever: the reply a person interrupts."""

    def __init__(self, *before: ChatEvent, then: list[list[ChatEvent]] | None = None) -> None:
        super().__init__(*(then or []))
        self.before = list(before)

    async def stream_chat(self, messages, model, *, tools=None) -> AsyncIterator[ChatEvent]:
        if not self.requests:
            self.requests.append([dict(m) for m in messages])
            for event in self.before:
                yield event
            await asyncio.sleep(3600)
        async for event in super().stream_chat(messages, model, tools=tools):
            yield event


async def interrupt(conversation, question: str) -> None:
    task = asyncio.create_task(conversation.send(question))
    await asyncio.sleep(0.05)
    conversation.interrupt()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def saved(conversation, repo) -> list[tuple[str, str]]:
    return [(m.role, m.content) for m in repo.list_messages(conversation.session.id)]


async def test_the_half_written_answer_is_kept_and_marked():
    conversation, repo = make(Stalls(TextDelta("Otters are")))

    await interrupt(conversation, "Tell me about otters")

    assert conversation.turn_kept
    assert saved(conversation, repo) == [
        ("user", "Tell me about otters"),
        ("assistant", "Otters are\n\n[Interrupted]"),
    ]


async def test_interrupted_while_still_thinking_keeps_the_question_and_the_thinking():
    conversation, repo = make(Stalls(ReasoningDelta("hmm, otters")))

    await interrupt(conversation, "Tell me about otters")

    assert saved(conversation, repo)[-1] == ("assistant", INTERRUPTED_EMPTY)
    assert repo.list_messages(conversation.session.id)[-1].reasoning == "hmm, otters"


async def test_interrupted_during_a_tool_keeps_the_turn_and_answers_the_tool_call():
    conversation, repo = make(RoundsStreamer(tool_round("Looking.")), FakeTools(stall=True))

    await interrupt(conversation, "go")

    assert saved(conversation, repo) == [
        ("user", "go"),
        ("assistant", "Looking."),
        ("tool", INTERRUPTED_RESULT),
        ("assistant", INTERRUPTED_EMPTY),
    ]
    assert conversation.history[-2] == {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": INTERRUPTED_RESULT,
    }


async def test_the_next_message_says_it_arrived_mid_work_but_is_saved_as_typed():
    streamer = Stalls(TextDelta("Otters are"), then=[answer_round("River otters it is.")])
    conversation, repo = make(streamer)
    await interrupt(conversation, "Tell me about otters")

    await conversation.send("Only river otters", interruption=True)

    *_, before, asked = streamer.requests[-1]
    assert before["content"].startswith("Otters are")
    assert asked["content"] == STEERING_PREFIX + "Only river otters"
    assert ("user", "Only river otters") in saved(conversation, repo)


async def test_an_ordinary_stop_after_an_interrupt_is_still_an_ordinary_stop():
    conversation, _ = make(Stalls(TextDelta("Otters are"), then=[tool_round("Looking.")]))
    await interrupt(conversation, "one")
    conversation.tools = FakeTools(stall=True)

    task = asyncio.create_task(conversation.send("two"))
    await asyncio.sleep(0.05)
    task.cancel()  # Stop, not Interrupt
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not conversation.turn_kept


def test_an_unfinished_code_block_is_closed_before_the_mark():
    assert (
        interrupted_text("Here:\n```python\nx = 1")
        == "Here:\n```python\nx = 1\n```\n\n[Interrupted]"
    )


def test_the_note_goes_in_front_of_a_picture_messages_text():
    content = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {}}]
    assert with_prefix(content, "> ")[0]["text"] == "> look"
    assert with_prefix(content, "> ")[1] == content[1]
    assert content[0]["text"] == "look"  # the original is not changed


# --- the button ------------------------------------------------------------------------------------------------------


class StalledThenAnswers(HeldReply):
    async def stream_chat(self, messages, model, **kwargs) -> AsyncIterator[ChatEvent]:
        self.requests.append([dict(m) for m in messages])
        number = len(self.requests)
        yield TextDelta(f"Answer {number}. ")
        if number == 1:
            await self.release.wait()
        yield Finished(RequestStats(prompt_tokens=20, input_tokens=20, output_tokens=5), "stop")


def shown(user: User) -> bool:
    """Whether the Interrupt button is on screen (the test user only finds visible elements)."""
    try:
        user.find(marker="interrupt")
    except AssertionError:
        return False
    return True


@pytest.mark.parametrize("queued_first", [False, True])
async def test_the_button_stops_the_reply_and_sends_the_new_message(
    user: User, tmp_path: Path, queued_first: bool
):
    lemonade = StalledThenAnswers()
    context = make_context(tmp_path, lemonade)
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await user.should_see("Lemonade healthy")
        await settle()
        assert not shown(user)  # nothing is running

        await send(user, "First question")
        await until_requested(lemonade, 1)
        assert not shown(user)  # nothing to interrupt it with yet

        box = user.find(marker="message-input")
        box.type("Something else")
        if queued_first:
            box.trigger("keydown.enter.exact.prevent")
            await user.should_see("Queued, goes to the assistant")
        await settle()
        assert shown(user)

        user.find(marker="interrupt").click()
        await user.should_see("Answer 2.")
        await user.should_see("Interrupted.")
        await settle()

        asked = lemonade.requests[1][-1]["content"]
        assert asked.endswith(
            STEERING_PREFIX + "Something else"
        )  # after the date and time background
        assert any(
            "Answer 1." in m["content"] and "[Interrupted]" in m["content"]
            for m in lemonade.requests[1]
            if m["role"] == "assistant"
        )
        assert not shown(user)
    finally:
        lemonade.release.set()
        set_context(None)


class FailsWhenStopped(StalledThenAnswers):
    """The connection breaks just as the reply is being stopped."""

    async def stream_chat(self, messages, model, **kwargs) -> AsyncIterator[ChatEvent]:
        try:
            async for event in super().stream_chat(messages, model, **kwargs):
                yield event
        except asyncio.CancelledError:
            raise LemonadeError("connection lost") from None


async def test_a_reply_that_fails_as_it_is_interrupted_does_not_send_the_question_twice(
    user: User, tmp_path: Path
):
    lemonade = FailsWhenStopped()
    set_context(make_context(tmp_path, lemonade))
    register_pages()
    try:
        await user.open("/")
        await user.should_see("Lemonade healthy")
        await settle()
        await send(user, "First question")
        await until_requested(lemonade, 1)
        user.find(marker="message-input").type("Something else")
        await settle()

        user.find(marker="interrupt").click()
        await user.should_see("Answer 2.")

        asked = lemonade.requests[1][-1]["content"]
        assert asked.count("First question") == 1 and asked.endswith("Something else")
    finally:
        lemonade.release.set()
        set_context(None)
