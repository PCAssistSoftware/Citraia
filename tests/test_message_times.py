"""Each message of a turn keeps the time it happened, although a turn is written to the database in one go."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

from citraia.chats import ChatRepository, Conversation
from citraia.storage import Database
from tests.test_tool_loop import FakeTools, RoundsStreamer, answer_round, tool_round


def stepping_clock():
    """A clock that moves on one minute each time it is read."""
    start = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    ticks = itertools.count()
    return lambda: start + timedelta(minutes=next(ticks))


async def test_the_messages_of_a_tool_turn_are_stamped_when_they_happened_not_when_saved():
    repo = ChatRepository(Database(":memory:"), clock=stepping_clock())
    conversation = Conversation(
        client=RoundsStreamer(tool_round(), tool_round(), answer_round("Done.")),
        repo=repo,
        system_prompt="Be brief.",
        model="m",
        tools=FakeTools(),
    )

    await conversation.send("Look it up")

    assert conversation.session is not None
    stored = repo.list_messages(conversation.session.id)
    assert [m.role for m in stored] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    times = [m.created_at for m in stored]
    assert len(set(times)) == len(times)  # not one save time for all of them
    assert times == sorted(times)  # and in the order they happened


async def test_each_tool_call_shows_the_time_it_ran_when_you_hover_over_it(user, tmp_path):
    from nicegui import ui

    from citraia.lemonade.events import ToolCall
    from citraia.webui.context import set_context
    from citraia.webui.page import register_pages
    from tests.test_webui import FakeLemonade, make_context

    context = make_context(tmp_path, FakeLemonade())
    chat = context.repo.create_session("Long job")
    start = datetime(2026, 12, 12, 9, 0, 0, tzinfo=UTC)
    context.repo.add_message(chat.id, "user", "Research it.", created_at=start)
    for number, minutes in enumerate((1, 50)):
        ran = start + timedelta(minutes=minutes, seconds=7)
        call = ToolCall(f"c{number}", "web_search", "{}")
        context.repo.add_message(chat.id, "assistant", "", tool_calls=[call], created_at=ran)
        context.repo.add_message(chat.id, "tool", "ok", tool_call_id=call.id, created_at=ran)
    context.repo.add_message(
        chat.id, "assistant", "Done.", created_at=start + timedelta(minutes=60)
    )
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await user.should_see("Done.")

        titles = {
            e.props["title"]
            for e in user.find(kind=ui.expansion).elements
            if "lr-tool" in e.classes
        }
        expected = {
            f"{(start + timedelta(minutes=m, seconds=7)).astimezone():%d/%m/%Y %H:%M:%S}"
            for m in (1, 50)
        }
        assert titles == expected  # two calls, two different times, to the second
    finally:
        set_context(None)
