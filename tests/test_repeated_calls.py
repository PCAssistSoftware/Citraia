"""A model that makes the same tool call over and over, and one that never stops asking for tools."""

from __future__ import annotations

import json
from typing import cast

from citraia.chats import ChatRepository, Conversation
from citraia.chats.conversation import (
    BLOCKED_REFUSAL,
    FAILED_REFUSAL,
    LAST_ROUND_NOTICE,
    MAX_REPEAT_ROUNDS,
    MAX_SAME_CALLS,
    REPEAT_NOTICE,
    REPEAT_REFUSAL,
    blocked_notice,
)
from citraia.config import Settings
from citraia.lemonade import ChatEvent, Finished, ToolCall, ToolCallsRequested
from citraia.lemonade.events import RequestStats
from citraia.modules import Module, ModuleRegistry, Tool
from citraia.modules.plan import build_plan
from citraia.modules.scheduler.runner import explain_failure
from citraia.modules.tool import ToolResult
from citraia.storage import Database
from tests.test_scheduler import FakeLemonade as SchedulerLemonade
from tests.test_scheduler import a_job, make_repo, make_runner, run_messages
from tests.test_tool_loop import FakeTools, RoundsStreamer, answer_round, tool_round


def search_round(query: str) -> list[ChatEvent]:
    call = ToolCall(f"call-{query}", "search", json.dumps({"q": query}))
    return [ToolCallsRequested((call,)), Finished(RequestStats(output_tokens=3), "tool_calls")]


def conversation_for(streamer, tools=None, *, job: bool, max_rounds: int = 30) -> Conversation:
    conversation = Conversation(
        client=streamer,
        repo=ChatRepository(Database(":memory:")),
        system_prompt="Be brief.",
        model="m",
        tools=tools or FakeTools(),
        max_rounds=max_rounds,
    )
    conversation.stop_repeated_calls = job
    return conversation


def tool_results(streamer: RoundsStreamer, request: int = -1) -> list[str]:
    return [m["content"] for m in streamer.requests[request] if m["role"] == "tool"]


# --- the same call again ---------------------------------------------------------------------------------------------


async def test_a_job_is_not_allowed_to_make_the_same_call_a_third_time():
    streamer = RoundsStreamer(
        *[tool_round() for _ in range(MAX_SAME_CALLS + 1)], answer_round("Done.")
    )
    tools = FakeTools()
    conversation = conversation_for(streamer, tools, job=True)

    reply = await conversation.send("Look it up")

    assert reply.text == "Done."
    assert len(tools.ran) == MAX_SAME_CALLS  # the third was refused, not run
    assert tool_results(streamer)[-1] == REPEAT_REFUSAL


async def test_the_same_call_written_with_other_spacing_or_key_order_counts_as_the_same():
    def call(arguments: str, n: int) -> list[ChatEvent]:
        requested = ToolCallsRequested((ToolCall(f"c{n}", "search", arguments),))
        return [requested, Finished(RequestStats(), "tool_calls")]

    streamer = RoundsStreamer(
        call('{"a": 1, "b": 2}', 1),
        call('{"b":2,"a":1}', 2),
        call('{ "a": 1,  "b": 2 }', 3),
        answer_round("Done."),
    )
    tools = FakeTools()

    await conversation_for(streamer, tools, job=True).send("Look it up")

    assert len(tools.ran) == 2


async def test_an_ordinary_chat_may_repeat_a_call_as_often_as_it_likes():
    streamer = RoundsStreamer(*[tool_round() for _ in range(5)], answer_round("Done."))
    tools = FakeTools()

    await conversation_for(streamer, tools, job=False).send("Look it up")

    assert len(tools.ran) == 5


async def test_a_different_query_is_never_a_repeat():
    streamer = RoundsStreamer(*[search_round(f"q{n}") for n in range(6)], answer_round("Done."))
    tools = FakeTools()

    await conversation_for(streamer, tools, job=True).send("Look it up")

    assert len(tools.ran) == 6


class FailingTools(FakeTools):
    """The tool fails the first few times, as a flaky service would."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def run(self, call: ToolCall) -> ToolResult:
        self.ran.append(call)
        if len(self.ran) <= self.failures:
            return ToolResult("the service is busy", True)
        return ToolResult("found it")


async def test_a_call_that_failed_may_be_tried_once_more():
    streamer = RoundsStreamer(tool_round(), tool_round(), answer_round("Done."))
    tools = FailingTools(failures=1)

    reply = await conversation_for(streamer, tools, job=True).send("Look it up")

    assert reply.text == "Done."
    assert len(tools.ran) == 2  # it failed, was tried again and worked
    assert tool_results(streamer) == ["the service is busy", "found it"]


async def test_a_call_that_keeps_failing_is_not_run_a_third_time():
    streamer = RoundsStreamer(
        *[tool_round() for _ in range(MAX_SAME_CALLS + 1)], answer_round("Done.")
    )
    tools = FailingTools(failures=100)

    reply = await conversation_for(streamer, tools, job=True).send("Look it up")

    assert reply.text == "Done."
    assert len(tools.ran) == MAX_SAME_CALLS
    assert tool_results(streamer)[-1] == FAILED_REFUSAL


async def test_a_job_stuck_on_a_failing_call_is_stopped_long_before_the_round_limit():
    looping = [tool_round() for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS)]
    streamer = RoundsStreamer(*looping, answer_round("Here is what I found."))
    tools = FailingTools(failures=100)

    reply = await conversation_for(streamer, tools, job=True).send("Look it up")

    assert reply.text == "Here is what I found."
    assert len(tools.ran) == MAX_SAME_CALLS
    assert len(streamer.requests) == len(looping) + 1


async def test_a_chat_may_still_retry_a_failing_call_as_often_as_it_likes():
    streamer = RoundsStreamer(*[tool_round() for _ in range(4)], answer_round("Done."))
    tools = FailingTools(failures=100)

    await conversation_for(streamer, tools, job=False).send("Look it up")

    assert len(tools.ran) == 4


async def test_each_new_message_starts_the_count_again():
    streamer = RoundsStreamer(
        *[tool_round() for _ in range(MAX_SAME_CALLS)],
        answer_round("First."),
        *[tool_round() for _ in range(MAX_SAME_CALLS)],
        answer_round("Second."),
    )
    tools = FakeTools()
    conversation = conversation_for(streamer, tools, job=True)

    await conversation.send("First question")
    await conversation.send("Second question")

    assert len(tools.ran) == 2 * MAX_SAME_CALLS


# --- a model that will not stop ----------------------------------------------------------------------------------------


async def test_a_job_that_keeps_repeating_loses_its_tools_and_is_told_to_write_up():
    looping = [tool_round() for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS)]
    streamer = RoundsStreamer(*looping, answer_round("Here is what I found."))
    tools = FakeTools()
    conversation = conversation_for(streamer, tools, job=True)

    reply = await conversation.send("Look it up")

    assert reply.text == "Here is what I found."
    assert len(streamer.requests) == len(looping) + 1  # far short of the round limit
    assert streamer.tools_offered[-1] is None  # tools withheld on the last request
    assert all(offered for offered in streamer.tools_offered[:-1])
    assert streamer.requests[-1][-1] == {"role": "user", "content": REPEAT_NOTICE}


async def test_a_model_that_asks_for_tools_even_when_they_are_withheld_gets_no_answer_and_runs_nothing():
    looping = [tool_round() for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS + 1)]
    streamer = RoundsStreamer(*looping)
    tools = FakeTools()
    conversation = conversation_for(streamer, tools, job=True)

    reply = await conversation.send("Look it up")

    assert reply.text == "" and reply.finish_reason == "tool_calls"
    assert len(tools.ran) == MAX_SAME_CALLS
    assert [
        m for m in conversation.history if m["role"] != "system"
    ] == []  # nothing of the turn is kept


async def test_a_report_written_once_the_tools_are_off_is_not_lost_to_a_plan_reminder():
    # The plan still has open steps, but the tools are off, so a reminder to call the plan tool could only be ignored
    # (the model asks for a tool it no longer has) and the whole run would end with no answer.
    looping = [tool_round() for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS)]
    streamer = RoundsStreamer(*looping, answer_round("The report."), tool_round())
    conversation = conversation_for(streamer, job=True)
    conversation.enforce_plan = True
    conversation.plan = build_plan(["Search", "Write it up"], (1,), 2)

    reply = await conversation.send("Look it up")

    assert reply.text == "The report."
    assert conversation.plan_nudges == 0
    assert len(streamer.requests) == len(looping) + 1


async def test_a_report_written_on_the_last_round_is_not_lost_to_a_plan_reminder():
    streamer = RoundsStreamer(search_round("a"), search_round("b"), answer_round("The report."))
    conversation = conversation_for(streamer, job=True, max_rounds=3)
    conversation.enforce_plan = True
    conversation.plan = build_plan(["Search", "Write it up"], (1,), 2)

    reply = await conversation.send("Look it up")

    assert reply.text == "The report." and conversation.plan_nudges == 0


# --- only the repeated tool goes ---------------------------------------------------------------------------------------


class SearchAndSave(FakeTools):
    def schemas(self) -> list[dict]:
        return [{"type": "function", "function": {"name": name}} for name in ("search", "save")]


def save_round(n: int = 1) -> list[ChatEvent]:
    call = ToolCall(f"save-{n}", "save", json.dumps({"n": n}))
    return [ToolCallsRequested((call,)), Finished(RequestStats(output_tokens=3), "tool_calls")]


def offered_names(streamer: RoundsStreamer, request: int) -> list[str]:
    schemas = cast(list[dict], streamer.tools_offered[request] or [])
    return [s["function"]["name"] for s in schemas]


LOOP = MAX_SAME_CALLS + MAX_REPEAT_ROUNDS


async def test_only_the_repeated_tool_is_taken_away_and_the_report_can_still_be_saved():
    streamer = RoundsStreamer(
        *[search_round("same") for _ in range(LOOP)], save_round(), answer_round("Saved.")
    )
    tools = SearchAndSave()

    reply = await conversation_for(streamer, tools, job=True).send("Look it up and save it")

    assert reply.text == "Saved."
    assert [c.name for c in tools.ran] == ["search", "search", "save"]
    assert offered_names(streamer, LOOP) == ["save"]  # search has gone, saving has not
    assert streamer.requests[LOOP][-1] == {"role": "user", "content": blocked_notice(["search"])}


async def test_a_blocked_tool_is_refused_even_with_a_new_query_and_insisting_takes_every_tool():
    streamer = RoundsStreamer(
        *[search_round("same") for _ in range(LOOP)],
        *[search_round(f"new{n}") for n in range(MAX_REPEAT_ROUNDS)],
        answer_round("Report."),
    )
    tools = SearchAndSave()

    reply = await conversation_for(streamer, tools, job=True).send("Look it up")

    assert reply.text == "Report."
    assert len(tools.ran) == MAX_SAME_CALLS  # none of the new queries ran
    assert tool_results(streamer)[-1] == BLOCKED_REFUSAL
    assert streamer.tools_offered[-1] is None
    assert streamer.requests[-1][-1] == {"role": "user", "content": REPEAT_NOTICE}


async def test_a_tool_not_being_repeated_resets_the_count():
    streamer = RoundsStreamer(
        *[search_round("same") for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS - 1)],
        save_round(),
        search_round("same"),
        answer_round("Done."),
    )
    tools = SearchAndSave()

    await conversation_for(streamer, tools, job=True).send("Look it up")

    assert all(
        offered_names(streamer, n) == ["search", "save"] for n in range(len(streamer.requests))
    )


# --- the last round --------------------------------------------------------------------------------------------------


async def test_the_last_round_says_why_tools_are_gone_and_asks_for_the_answer():
    streamer = RoundsStreamer(search_round("a"), search_round("b"), answer_round("The report."))
    conversation = conversation_for(streamer, job=False, max_rounds=3)

    reply = await conversation.send("Look it up")

    assert reply.text == "The report."
    assert streamer.tools_offered[2] is None
    assert streamer.requests[2][-1] == {"role": "user", "content": LAST_ROUND_NOTICE}
    assert LAST_ROUND_NOTICE not in [m["content"] for m in streamer.requests[1]]


async def test_a_chat_that_never_used_tools_gets_no_notice():
    streamer = RoundsStreamer(answer_round("Hello."))
    conversation = conversation_for(streamer, job=False, max_rounds=1)

    await conversation.send("Hi")

    assert all(m["content"] != LAST_ROUND_NOTICE for m in streamer.requests[0])


# --- the scheduled job runner ----------------------------------------------------------------------------------------


class Searching(Module):
    name, config_key, description = "Searching", "searching", "a search tool"

    def get_tools(self) -> list[Tool]:
        async def search(arguments: dict) -> str:
            return "the same results"

        return [Tool("search", "search", {"type": "object"}, search, None)]


async def test_a_job_that_loops_on_one_search_still_gets_its_report():
    settings = Settings()
    looping = [search_round("same") for _ in range(MAX_SAME_CALLS + MAX_REPEAT_ROUNDS)]
    client = SchedulerLemonade(*looping, answer_round("The report."))
    runner, chats, _ = make_runner(client, ModuleRegistry([Searching(settings)]), settings)

    outcome = await runner.run(a_job(make_repo(), allow_unattended_tools=True))

    assert outcome.status == "ok" and outcome.session_id is not None
    messages = run_messages(chats, outcome.session_id)
    assert messages[-1].content == "The report."
    assert REPEAT_REFUSAL in [m.content for m in messages if m.role == "tool"]


async def test_a_job_whose_model_never_stops_asking_for_tools_says_so():
    settings = Settings()
    settings.modules.scheduler.max_tool_rounds = 3
    always_tools = [search_round(f"q{n}") for n in range(12)]  # more than both attempts can use
    client = SchedulerLemonade(*always_tools)
    runner, chats, _ = make_runner(client, ModuleRegistry([Searching(settings)]), settings)

    outcome = await runner.run(a_job(make_repo(), allow_unattended_tools=True))

    assert outcome.status == "failed"
    last = run_messages(chats, outcome.session_id)[-1] if outcome.session_id else None
    assert last is not None and "kept calling tools and never wrote an answer" in last.content


# --- the hint given when Lemonade gives up on a model -------------------------------------------------------------------


def test_a_timeout_inside_lemonade_is_not_blamed_on_this_apps_request_timeout():
    hint = explain_failure(
        "Lemonade rejected the request for model 'm': CURL error: Timeout was reached"
    )

    assert "global_timeout" in hint and "request timeout in the settings" not in hint


def test_this_apps_own_timeout_still_points_at_its_settings():
    assert "request timeout in the settings" in explain_failure("Request timed out.")
