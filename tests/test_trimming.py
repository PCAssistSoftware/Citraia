"""Shortening old tool results in a long run: the helper, a run using it, and the setting."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from nicegui.testing import User

from citraia.chats.conversation import MAX_SAME_CALLS_IN_ALL, REPEAT_REFUSAL
from citraia.chats.trimming import (
    KEEP_CHARS,
    KEEP_ROUNDS,
    MARK,
    MIN_LIMIT_TOKENS,
    estimate_tokens,
    trim_old_tool_results,
)
from citraia.config import SchedulerSettings, Settings
from citraia.lemonade import ToolCall
from citraia.lemonade.client import LemonadeError
from citraia.modules import Module, ModuleRegistry, Tool
from citraia.webui.context import set_context
from citraia.webui.page import register_pages
from tests.conftest import elements, open_section
from tests.test_scheduler import (
    FakeLemonade,
    a_job,
    make_repo,
    make_runner,
    reply,
    run_messages,
)
from tests.test_webui import FakeLemonade as WebLemonade
from tests.test_webui import make_context

BIG = "x" * 40_000


def a_round(number: int, result: str = BIG) -> list[dict]:
    return [
        {
            "role": "assistant",
            "content": f"note {number}",
            "tool_calls": [
                {
                    "id": f"c{number}",
                    "type": "function",
                    "function": {"name": "t", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": f"c{number}", "content": result},
    ]


def conversation_of(rounds: int, result: str = BIG) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
    for number in range(1, rounds + 1):
        messages += a_round(number, result)
    return messages


# --- the helper -------------------------------------------------------------------------------------------------------------


def test_older_results_are_cut_down_and_the_newest_rounds_stay_whole():
    messages = conversation_of(6)

    done = trim_old_tool_results(messages)

    tools = [m["content"] for m in messages if m["role"] == "tool"]
    assert done.count == 6 - KEEP_ROUNDS
    assert all(len(text) == len(BIG) for text in tools[-KEEP_ROUNDS:])  # the newest are whole
    for text in tools[: 6 - KEEP_ROUNDS]:
        assert text.startswith("x" * KEEP_CHARS) and MARK in text
        assert f"{len(BIG) - KEEP_CHARS:,} more characters left out" in text
        assert len(text) < 1_000
    assert (
        done.tokens_after < done.tokens_before * 0.55
    )  # three of six rounds kept whole: about half


def test_the_models_own_words_the_prompt_and_small_results_are_left_alone():
    messages = conversation_of(5)
    messages[3] = {**messages[3], "content": "short result"}  # an old result that is small
    before = [dict(m) for m in messages]

    trim_old_tool_results(messages)

    assert messages[:3] == before[:3]  # system, user and the first assistant message
    assert messages[3]["content"] == "short result"
    assert [m["content"] for m in messages if m["role"] == "assistant"] == [
        f"note {n}" for n in range(1, 6)
    ]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == [
        f"c{n}" for n in range(1, 6)
    ]


def test_nothing_is_cut_while_there_are_only_a_few_rounds_and_a_second_pass_changes_nothing():
    few = conversation_of(KEEP_ROUNDS)
    assert trim_old_tool_results(few).count == 0

    many = conversation_of(8)
    assert trim_old_tool_results(many).count == 8 - KEEP_ROUNDS
    again = trim_old_tool_results(many)
    assert again.count == 0 and again.tokens_before == again.tokens_after


def test_with_a_target_it_cuts_deeper_than_the_default_until_the_target_is_reached():
    plain = conversation_of(8)
    trim_old_tool_results(plain)
    kept_whole_by_default = sum(len(m["content"]) == len(BIG) for m in plain if m["role"] == "tool")
    assert kept_whole_by_default == KEEP_ROUNDS

    # The same conversation, asked to get down to about two rounds' worth: fewer rounds stay whole.
    deep = conversation_of(8)
    two_rounds = estimate_tokens([{"role": "tool", "content": BIG}]) * 2
    done = trim_old_tool_results(deep, target_tokens=two_rounds)
    whole = [i for i, m in enumerate(deep) if m["role"] == "tool" and len(m["content"]) == len(BIG)]
    assert (
        len(whole) == 1
    )  # down to the newest round: two whole rounds were still more than the target
    assert whole == [len(deep) - 1]
    assert done.tokens_after <= two_rounds
    assert done.count == 7


def test_a_target_never_cuts_the_newest_round_and_does_nothing_when_already_small_enough():
    messages = conversation_of(5)
    trim_old_tool_results(
        messages, target_tokens=1
    )  # impossible target: still the newest round stays whole
    tools = [m["content"] for m in messages if m["role"] == "tool"]
    assert len(tools[-1]) == len(BIG) and all(MARK in text for text in tools[:-1])

    small = conversation_of(5, result="y" * 1_000)  # results too short to be worth cutting
    assert trim_old_tool_results(small, target_tokens=1).count == 0


def test_the_size_estimate_counts_text_and_tool_arguments():
    assert estimate_tokens([{"role": "user", "content": "x" * 3500}]) == 1000
    assert (
        estimate_tokens(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "t", "arguments": "y" * 350}}],
                }
            ]
        )
        == 100
    )
    assert (
        estimate_tokens([{"role": "user", "content": [{"type": "text", "text": "z" * 35}]}]) == 10
    )


# --- a run using it ---------------------------------------------------------------------------------------------------------


class Pages(Module):
    name, config_key, description = "Pages", "pages", "returns big pages"

    def get_tools(self) -> list[Tool]:
        async def page(arguments: dict) -> str:
            return BIG

        return [Tool("page", "a big page", {"type": "object"}, page, None)]


def page_rounds(count: int) -> list[list]:
    return [calls_for("page", f"c{n}") for n in range(count)]


def calls_for(tool: str, call_id: str) -> list:
    from citraia.lemonade import Finished, ToolCallsRequested
    from citraia.lemonade.events import RequestStats

    # A different argument each time: a job that repeats a call exactly is stopped, which is not what this tests.
    return [
        ToolCallsRequested((ToolCall(call_id, tool, json.dumps({"page": call_id})),)),
        Finished(RequestStats(), "tool_calls"),
    ]


async def test_a_long_run_sends_shorter_old_results_but_saves_every_result_whole(caplog):
    settings = Settings()
    settings.modules.scheduler.shorten_over_tokens = MIN_LIMIT_TOKENS
    client = FakeLemonade(*page_rounds(8), reply("The report."))
    runner, chats, _ = make_runner(client, ModuleRegistry([Pages(settings)]), settings)

    with caplog.at_level(logging.INFO):
        outcome = await runner.run(a_job(make_repo(), allow_unattended_tools=True))

    assert outcome.status == "ok"
    last = client.requests[-1]["messages"]
    sent = [m["content"] for m in last if m["role"] == "tool"]
    assert len(sent) == 8
    assert MARK in sent[0] and len(sent[0]) < 1_000  # the oldest was shortened
    assert len(sent[-1]) == len(BIG)  # the newest is whole
    saved = [m.content for m in run_messages(chats, outcome.session_id or "") if m.role == "tool"]
    assert len(saved) == 8 and all(text == BIG for text in saved)  # the chat keeps everything
    assert any("older tool results were shortened" in line for line in caplog.messages)
    assert (
        "shortens the results of older tool calls" in client.requests[0]["messages"][0]["content"]
    )


async def test_the_size_limit_stays_out_of_the_way_when_it_is_off_or_not_reached():
    for limit in (0, 1_000_000):
        settings = Settings()
        settings.modules.scheduler.shorten_over_tokens = limit
        client = FakeLemonade(*page_rounds(6), reply("Done."))
        runner, _, _ = make_runner(client, ModuleRegistry([Pages(settings)]), settings)

        await runner.run(a_job(make_repo(), allow_unattended_tools=True))

        sent = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
        assert all(len(text) == len(BIG) for text in sent)
        if limit == 0:  # and the model is not told results will be shortened
            assert "shortens the results" not in client.requests[0]["messages"][0]["content"]


def same_page(call_id: str) -> list:
    """A round that asks for exactly the same page as every other round made with this."""
    from citraia.lemonade import Finished, ToolCallsRequested
    from citraia.lemonade.events import RequestStats

    return [
        ToolCallsRequested((ToolCall(call_id, "page", json.dumps({"page": "front"})),)),
        Finished(RequestStats(), "tool_calls"),
    ]


TOO_LONG = "request (300000 tokens) exceeds the available context size (262144 tokens)"


def refused(request: dict) -> list[str]:
    """The tool results in a request that are the refusal of a repeated call."""
    return [
        m["content"]
        for m in request["messages"]
        if m["role"] == "tool" and m["content"] == REPEAT_REFUSAL
    ]


async def run_job(client: FakeLemonade, settings: Settings):
    runner, chats, _ = make_runner(client, ModuleRegistry([Pages(settings)]), settings)
    outcome = await runner.run(a_job(make_repo(), allow_unattended_tools=True))
    return outcome, chats


async def test_by_default_a_big_run_is_left_whole_and_the_model_is_not_told_otherwise():
    client = FakeLemonade(*page_rounds(12), reply("The report."))

    outcome, _ = await run_job(client, Settings())

    assert outcome.status == "ok"
    sent = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    assert len(sent) == 12 and all(text == BIG for text in sent)
    assert "shortens the results" not in client.requests[0]["messages"][0]["content"]


async def test_a_request_refused_as_too_long_is_shortened_and_asked_again(caplog):
    client = FakeLemonade(*page_rounds(4), LemonadeError(TOO_LONG), reply("The report."))

    with caplog.at_level(logging.INFO):
        outcome, chats = await run_job(client, Settings())

    assert outcome.status == "ok"
    refused_request, again = client.requests[-2]["messages"], client.requests[-1]["messages"]
    assert all(m["content"] == BIG for m in refused_request if m["role"] == "tool")
    sent = [m["content"] for m in again if m["role"] == "tool"]
    assert MARK in sent[0] and sent[-1] == BIG  # the old ones cut, the newest whole
    saved = [m.content for m in run_messages(chats, outcome.session_id or "") if m.role == "tool"]
    assert saved == [BIG] * 4
    assert any("older tool results were shortened" in line for line in caplog.messages)


async def test_a_run_still_too_long_with_nothing_left_to_shorten_fails_and_does_not_loop():
    client = FakeLemonade(*page_rounds(1), *[LemonadeError(TOO_LONG)] * 5)

    outcome, _ = await run_job(client, Settings())

    assert outcome.status == "failed"
    assert len(client.requests) <= 4


async def test_a_page_the_model_no_longer_holds_can_be_read_again_but_not_for_ever():
    settings = Settings()
    settings.modules.scheduler.shorten_over_tokens = MIN_LIMIT_TOKENS
    client = FakeLemonade(*[same_page(f"c{n}") for n in range(7)], reply("Done."))

    await run_job(client, settings)

    # Each new copy pushes the run over the limit, the older one is cut, and the next read is allowed...
    assert not refused(client.requests[MAX_SAME_CALLS_IN_ALL])
    # ...up to a ceiling, so that a model going round in circles is still stopped.
    assert refused(client.requests[MAX_SAME_CALLS_IN_ALL + 1])


async def test_without_any_shortening_a_third_read_of_the_same_page_is_still_refused():
    client = FakeLemonade(*[same_page(f"c{n}") for n in range(3)], reply("Done."))

    await run_job(client, Settings())

    assert not refused(client.requests[2])
    assert len(refused(client.requests[3])) == 1


# --- the setting ------------------------------------------------------------------------------------------------------------


def test_the_default_is_only_when_full_and_a_tiny_limit_is_raised():
    limits = SchedulerSettings()
    assert limits.shorten_over_tokens == 0
    limits.shorten_over_tokens = 500
    assert limits.shorten_over_tokens == MIN_LIMIT_TOKENS
    limits.shorten_over_tokens = 150_000
    assert limits.shorten_over_tokens == 150_000


def test_a_saved_value_under_the_earlier_name_no_longer_applies():
    saved = SchedulerSettings.model_validate({"trim_over_tokens": 80_000})
    assert saved.shorten_over_tokens == 0


def test_each_cut_says_which_call_it_came_from():
    done = trim_old_tool_results(conversation_of(5))
    assert done.calls == (("t", "{}"), ("t", "{}"))


async def test_the_limit_is_shown_in_the_scheduler_settings_changed_and_saved(
    user: User, tmp_path: Path
):
    context = make_context(tmp_path, WebLemonade())
    set_context(context)
    register_pages()
    try:
        await user.open("/")
        await open_section(user, "scheduler")
        (box,) = elements(user, "job-trim-over")
        assert box.value == 0
        box.value = 120_000
        for _ in range(40):
            if context.settings.modules.scheduler.shorten_over_tokens == 120_000:
                break
            await asyncio.sleep(0.05)
        assert context.settings.modules.scheduler.shorten_over_tokens == 120_000
        saved = json.loads(context.settings_file.read_text(encoding="utf-8"))["modules"][
            "scheduler"
        ]
        assert saved["shorten_over_tokens"] == 120_000
    finally:
        set_context(None)
