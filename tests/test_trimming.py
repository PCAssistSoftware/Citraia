"""Shortening old tool results in a long run: the helper, a run using it, and the setting."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from nicegui.testing import User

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
    settings.modules.scheduler.trim_over_tokens = MIN_LIMIT_TOKENS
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
        settings.modules.scheduler.trim_over_tokens = limit
        client = FakeLemonade(*page_rounds(6), reply("Done."))
        runner, _, _ = make_runner(client, ModuleRegistry([Pages(settings)]), settings)

        await runner.run(a_job(make_repo(), allow_unattended_tools=True))

        sent = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
        assert all(len(text) == len(BIG) for text in sent)
        if limit == 0:  # and the model is not told results will be shortened
            assert "shortens the results" not in client.requests[0]["messages"][0]["content"]


# --- the setting ------------------------------------------------------------------------------------------------------------


def test_the_default_limit_is_80000_zero_means_never_and_a_tiny_limit_is_raised():
    limits = SchedulerSettings()
    assert limits.trim_over_tokens == 80_000
    limits.trim_over_tokens = 0
    assert limits.trim_over_tokens == 0
    limits.trim_over_tokens = 500
    assert limits.trim_over_tokens == MIN_LIMIT_TOKENS
    limits.trim_over_tokens = 150_000
    assert limits.trim_over_tokens == 150_000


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
        assert box.value == 80_000
        box.value = 120_000
        for _ in range(40):
            if context.settings.modules.scheduler.trim_over_tokens == 120_000:
                break
            await asyncio.sleep(0.05)
        assert context.settings.modules.scheduler.trim_over_tokens == 120_000
        saved = json.loads(context.settings_file.read_text(encoding="utf-8"))["modules"][
            "scheduler"
        ]
        assert saved["trim_over_tokens"] == 120_000
    finally:
        set_context(None)
