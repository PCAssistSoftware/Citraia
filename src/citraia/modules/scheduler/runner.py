"""Running one scheduled job: its prompt goes through the assistant exactly as if you had typed it.

What "exactly as if you typed it" means here: the same ``Conversation`` that powers the chat (so the same
tools, memory and rules), in a **fresh chat of its own**, so a job firing never disturbs the chat you have open.
The chat is named after the job and tagged ``scheduled``, so it is easy to find.

What differs, because nobody is watching:

* **Limits.** A time limit for the whole run, a generous cap on tool rounds, and a cap on each reply's length,
  so a model stuck in a loop cannot run forever. When the round cap is reached, a note is added to the chat
  saying so, because a cut-off answer otherwise looks like a complete one.
* **No questions.** Tools that normally ask your permission cannot ask. They are *refused*, unless you switched
  on "may run tools without asking" for that job (an informed choice you make per job; a job the *assistant*
  created for you never gets it).
* **Failures become chats.** If the run fails (Lemonade down, a context overflow, a timeout), a chat is still
  created, holding your prompt and a plain explanation with a hint, so you can see what happened.
* **The date.** The model is told the current date and time, because a job such as "summarise this week" is
  meaningless without it.

Python ideas used here:

* ``async with asyncio.timeout(...)`` around a whole run; ``TimeoutError`` as the signal.
* A ``dataclass`` result type (``JobOutcome``) rather than returning a tuple.
* A **circular import** and its fix: ``chats`` needs ``modules`` and ``modules`` needs ``chats``. Python cannot
  finish importing either first. Importing one of them *inside the function that uses it* breaks the loop
  (``typing.TYPE_CHECKING`` keeps the names available for type hints).
* A *provider function* (``registry``) that is called when needed, which breaks a circular dependency (the
  scheduler is itself a module in the registry it needs to use).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from citraia.config import Settings
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.events import (
    Finished,
    PromptProgress,
    ReasoningDelta,
    TextDelta,
    ToolCallsRequested,
)
from citraia.lemonade.selection import ModelSelectionError, pick_chat_model
from citraia.modules.base import RunChoices
from citraia.modules.knowledge.module import OPTION_KEY as KNOWLEDGE_OPTION
from citraia.modules.knowledge.module import KnowledgeModule
from citraia.modules.plan import PLAN_TOOL
from citraia.modules.registry import ModuleRegistry
from citraia.modules.scheduler.live import LiveRuns
from citraia.modules.scheduler.repository import ScheduledJob

if (
    TYPE_CHECKING
):  # only for the type hints below; see the note in ``run`` about why not a normal import
    from citraia.chats import ChatRepository, ChatSession, Conversation

logger = logging.getLogger(__name__)

SCHEDULED_TAG = "scheduled"
FAILED_TAG = "failed"
RUNNING_TAG = (
    "running"  # on a run's chat while it is still going, so the chat list shows it at once
)
ATTEMPTS = 2  # a model sometimes answers with nothing at all; one more try is usually enough


class RunLog:
    """Writes what a scheduled run is doing to the app's log, so a run that seems stuck can be explained afterwards.

    Nobody watches a job, and Lemonade's own log says nothing while a model is busy with one long request, so when a
    run takes far longer than it should the only way to know where the time went is a record kept here: when the
    model was asked, how long a prompt took to process, which tools ran and for how long, and, every so often, what
    the run is waiting for right now ("the model" or "tool web_search") and for how long.

    It is the ``on_event`` callback of the conversation (it also passes every event on to the page that is watching),
    and ``heartbeat`` runs beside the job as a small task.
    """

    BEAT_SECONDS = 120.0

    def __init__(self, name: str, clock: Callable[[], float] = time.monotonic) -> None:
        self._name = name
        self._clock = clock
        self._started = clock()
        self._waiting_on = "the model"
        self._waiting_since = self._started
        self._reasoning = 0  # characters the model has thought, and written, since the last beat
        self._text = 0
        self._last_percent = -1

    def __call__(self, event: object) -> None:
        # Imported here, not at the top of the file: the circular import described above.
        from citraia.chats.conversation import HistoryTrimmed, ToolFinished, ToolStarted

        match event:
            case PromptProgress():
                percent = event.percent
                if percent is not None and percent // 25 != self._last_percent // 25:
                    logger.info(
                        "Job %r: the model is reading the prompt, %d%% done", self._name, percent
                    )
                self._last_percent = -1 if percent is None else percent
            case ReasoningDelta():
                self._reasoning += len(event.text)
            case TextDelta():
                self._text += len(event.text)
            case Finished():
                stats = event.stats
                logger.info(
                    "Job %r: the model answered (%d tokens in, %d out, %.1f tok/s, first token after %.1f s, ended: %s)",
                    self._name,
                    stats.input_tokens,
                    stats.output_tokens,
                    stats.tokens_per_second,
                    stats.time_to_first_token,
                    event.finish_reason or "?",
                )
            case ToolStarted(call=call):
                self._wait_for(f"tool {call.name}")
                logger.info(
                    "Job %r: tool %s started with %s", self._name, call.name, call.arguments[:200]
                )
            case ToolFinished(call=call, result=result, seconds=seconds):
                logger.info(
                    "Job %r: tool %s %s after %.1f s",
                    self._name,
                    call.name,
                    "failed" if result.is_error else "finished",
                    seconds,
                )
                self._wait_for("the model")
            case HistoryTrimmed():
                logger.info(
                    "Job %r: the conversation had grown to about %s tokens, so %d older tool results were shortened "
                    "(now about %s tokens)",
                    self._name,
                    f"{event.tokens_before:,}",
                    event.results,
                    f"{event.tokens_after:,}",
                )
            case ToolCallsRequested():
                logger.info(
                    "Job %r: the model asked for %s",
                    self._name,
                    ", ".join(c.name for c in event.calls),
                )

    def _wait_for(self, what: str) -> None:
        self._waiting_on = what
        self._waiting_since = self._clock()

    def beat_text(self) -> str:
        now = self._clock()
        return (
            f"Job {self._name!r} is still running after {now - self._started:.0f} s: waiting for "
            f"{self._waiting_on} for {now - self._waiting_since:.0f} s "
            f"(since the last note the model wrote {self._reasoning:,} characters of thinking and "
            f"{self._text:,} of answer)"
        )

    async def heartbeat(self) -> None:
        """Every ``BEAT_SECONDS``, say what the run is waiting for. Runs until cancelled."""
        while True:
            await asyncio.sleep(self.BEAT_SECONDS)
            logger.info(self.beat_text())
            self._reasoning = self._text = 0


@dataclass(frozen=True, slots=True)
class JobOutcome:
    status: str  # "ok", "failed", "timed out"
    session_id: str | None  # the chat holding the result (or the explanation of the failure)
    message: str = ""  # a one-line summary for listings and notices
    seconds: float | None = None  # how long the run took


async def _allow_everything(call: Any) -> bool:
    return True


def explain_failure(error: str) -> str:
    """A hint for the most common reasons a run fails."""
    lowered = error.lower()
    if "exceeds the available context size" in lowered or (
        "context" in lowered and "exceed" in lowered
    ):
        return (
            "Try loading this model with a larger context size, switching off modules this job does not "
            "need, or shortening its prompt."
        )
    # "CURL error" is Lemonade's own report about the model it runs, not about the connection from here to Lemonade,
    # so this app's request timeout has nothing to do with it.
    if "curl error" in lowered and "timeout" in lowered:
        return (
            "Lemonade gave up on the model: nothing came back from it for longer than Lemonade's own time limit, so "
            "the model may have stalled. If it is only slow, raise global_timeout on the Lemonade server (for "
            "example: lemonade config set global_timeout=900)."
        )
    if "timed out" in lowered or "timeout" in lowered:
        return (
            "This usually means a request grew very large before Lemonade could answer, often a slow or "
            "overly broad tool call. Check the job's tools, or raise the request timeout in the settings."
        )
    return "Check that Lemonade is running a chat model, and that the modules this job uses are set up."


class JobRunner:
    def __init__(
        self,
        settings: Settings,
        chats: ChatRepository,
        client: Any,
        registry: Callable[[], ModuleRegistry | None],
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self._settings = settings
        self._chats = chats
        self._client = client  # a LemonadeClient: streaming chat, health and the model list
        self._registry = (
            registry  # a function, because the registry is built after the modules it holds
        )
        self._clock = clock
        self.live = LiveRuns()  # the runs going now, for a page that wants to watch one

    def registry(self) -> ModuleRegistry | None:
        """Every module (``None`` until they have all been built)."""
        return self._registry()

    async def run(self, job: ScheduledJob) -> JobOutcome:
        """Run a job. Its chat is created *first* (tagged ``scheduled`` and ``running``) so it shows in the chat list while
        the job works, which can take minutes; the ``running`` tag is removed however the run ends.

        If the run is cancelled (the Stop button, or the app closing) a note says so in the chat and a ``stopped``
        outcome is returned instead of the cancellation being raised again: the caller that cancelled it already knows.
        """
        from citraia.chats import format_duration  # here, not at the top: see the note above

        session = self._chats.create_session(job.name)
        self._chats.add_tag(session.id, SCHEDULED_TAG)
        self._chats.add_tag(session.id, RUNNING_TAG)
        self.live.start(session.id, job.prompt, job.name)
        started = time.monotonic()
        logger.info("Job %r started", job.name)
        try:
            try:
                outcome = await self._execute(job, session)
            except asyncio.CancelledError:
                self._add_note(job, session, "This run was stopped before it finished.")
                outcome = JobOutcome("stopped", session.id, "Stopped.")
            seconds = time.monotonic() - started
            logger.info("Job %r ended as %s after %.0f s", job.name, outcome.status, seconds)
            ended = self._clock().astimezone()
            self._chats.add_message(
                session.id,
                "assistant",
                f"This run ended at {ended:%H:%M} on {ended:%d/%m/%Y} and took {format_duration(seconds)}.",
            )
            return replace(outcome, seconds=seconds)
        finally:
            self._chats.remove_tag(session.id, RUNNING_TAG)
            self.live.end(
                session.id
            )  # after everything is saved: followers then switch to the saved chat

    def clear_running_tags(self) -> None:
        """At start-up: a chat still tagged ``running`` belongs to a run that was cut off by the app closing."""
        for session in self._chats.list_sessions():
            if RUNNING_TAG in session.tags:
                self._chats.remove_tag(session.id, RUNNING_TAG)
                self._add_note(None, session, "The app stopped while this job was running.")

    async def _execute(self, job: ScheduledJob, session: ChatSession) -> JobOutcome:
        # Imported here, not at the top of the file: the chat package imports the modules package (for the
        # tool types), and the modules package imports this file, so a top-level import would be circular.
        from citraia.chats import CONTINUE_PROMPT, Conversation

        config = self._settings.modules.scheduler
        conversation: Conversation | None = None
        try:
            model = await self._choose_model(job)
            if problem := await self._knowledge_problem(job):
                return self._failure(job, session, problem)
            if (live_run := self.live.get(session.id)) is not None:
                live_run.model = model  # so the page can tell which model this run is using
            registry = self._registry()
            if registry is not None:
                registry = registry.for_run(
                    RunChoices(job.tools_off, job.search_engine, job.knowledge_base_id)
                )
            conversation = Conversation(
                client=self._client,
                repo=self._chats,
                system_prompt=self._system_prompt(),
                model=model,
                tools=registry,
                context=registry,
                max_rounds=config.max_tool_rounds,
            )
            conversation.max_output_tokens = config.max_output_tokens
            conversation.shorten_when_full = (
                True  # rather than fail when the context window is full
            )
            conversation.trim_over_tokens = config.shorten_over_tokens
            # Nobody is watching a job, so a model that repeats the same call is stopped rather than left to loop.
            conversation.stop_repeated_calls = True
            # Nobody is watching a job, so a plan the model wrote is held to: it is sent back to unfinished steps.
            conversation.enforce_plan = self._plan_enabled() and "plan" not in job.tools_off
            conversation.session = (
                session  # the messages are saved into the chat that already exists
            )
            if job.knowledge_base_id:
                conversation.set_option(
                    KNOWLEDGE_OPTION, job.knowledge_base_id
                )  # as if attached to a chat
            if job.allow_unattended_tools:
                conversation.approve = (
                    _allow_everything  # otherwise tools that need permission are refused
                )

            reply = None
            continues = 0
            record = RunLog(job.name)
            logger.info(
                "Job %r: using model %s (time limit %.0f minutes)",
                job.name,
                model,
                config.job_timeout_seconds / 60,
            )
            if job.knowledge_base_id:
                logger.info("Job %r: drawing on a knowledge base", job.name)
            if registry is not None and (job.tools_off or job.search_engine):
                logger.info(
                    "Job %r: its own tool choices give it %d tools%s",
                    job.name,
                    len(registry.schemas()),
                    f", searching with {job.search_engine}" if job.search_engine else "",
                )
            beat = asyncio.create_task(record.heartbeat())

            def watch(event: object) -> None:
                record(event)
                if live_run := self.live.get(session.id):
                    live_run.publish(event)

            try:
                async with asyncio.timeout(config.job_timeout_seconds):
                    for _ in range(ATTEMPTS):
                        reply = await conversation.send(job.prompt, watch)
                        if reply.text:
                            break
                    # A reply that stopped at the output limit is carried on, so a long report arrives whole.
                    while (
                        reply is not None
                        and reply.text
                        and reply.finish_reason == "length"
                        and continues < config.max_continuations
                    ):
                        continues += 1
                        follow = await conversation.send(CONTINUE_PROMPT, watch)
                        if (
                            not follow.text
                        ):  # it used the whole limit thinking again: nothing to add
                            break
                        reply = follow
            finally:
                beat.cancel()
            await conversation.drain(60)  # let background learning (memory) finish
            if reply is None or not reply.text:
                if reply is not None and reply.finish_reason == "tool_calls":
                    # It was still asking for tools when its last request ended, so it never got to write anything.
                    return self._failure(
                        job,
                        session,
                        "The model kept calling tools and never wrote an answer, even when told to.",
                    )
                return self._failure(job, session, "The model produced no answer.")

            self._chats.rename_session(session.id, job.name)
            if reply.finish_reason == "length":
                # The model hit the limit on one reply, so what it wrote stops part way (a report cut off in the
                # middle of a table, say). Calling that "ok" would hide it.
                tried = (
                    f" even after {continues} automatic continue{'s' if continues != 1 else ''}"
                    if continues
                    else ""
                )
                self._chats.add_message(
                    session.id,
                    "assistant",
                    f"Warning: the model's reply was cut off at the output limit ({config.max_output_tokens:,} tokens, "
                    f"which includes its thinking){tried}, so it is probably incomplete. Raise 'Longest reply' in "
                    "Settings > Scheduler, use a model that thinks less, or ask for a shorter report.",
                )
                return JobOutcome("cut short", session.id, "the reply reached the output limit")
            if continues:
                self._chats.add_message(
                    session.id,
                    "assistant",
                    f"Note: the reply reached the output limit and was continued automatically {continues} "
                    f"time{'s' if continues != 1 else ''}, so it arrives in {continues + 1} parts.",
                )
            if len(reply.round_stats) >= config.max_tool_rounds:
                self._chats.add_message(
                    session.id,
                    "assistant",
                    f"Warning: this job used its maximum of {config.max_tool_rounds} tool rounds, so it may "
                    "have stopped before finishing. Try splitting it into smaller jobs, or ask it to search "
                    "and read less.",
                )
            plan = conversation.plan
            if plan is not None and not plan.complete:
                open_steps = ", ".join(str(n) for n in plan.unfinished)
                self._chats.add_message(
                    session.id,
                    "assistant",
                    f"Warning: the model gave its final answer with {len(plan.unfinished)} of the "
                    f"{len(plan.steps)} steps of its own plan not done (steps {open_steps}), even after being "
                    "reminded, so the job may be incomplete. Check the plan above against the answer.",
                )
                return JobOutcome("incomplete", session.id, "its plan was not finished")
            return JobOutcome("ok", session.id, "finished")
        except TimeoutError:
            minutes = config.job_timeout_seconds / 60
            return self._failure(
                job,
                session,
                f"This job did not finish within its time limit ({minutes:.0f} minutes) and was stopped. "
                "This usually means the model got stuck reasoning in a loop, or the job took unusually long.",
                status="timed out",
                hint="Try simplifying the prompt, switching off tools it does not need, or asking for a "
                "shorter answer.",
            )
        except (LemonadeError, ModelSelectionError) as error:
            return self._failure(job, session, str(error), hint=explain_failure(str(error)))
        except Exception as error:  # a bug: still leave an honest record rather than nothing
            logger.exception("Scheduled job %s crashed", job.name)
            return self._failure(job, session, f"{type(error).__name__}: {error}")

    # --- helpers ---------------------------------------------------------------------------------------------

    async def _choose_model(self, job: ScheduledJob) -> str:
        """The job's own model if it names one, else the usual rule for picking a chat model."""
        health = await self._client.health()
        models = await self._client.list_models()
        return pick_chat_model(
            job.model, health, models, default=self._settings.lemonade.chat_model
        )

    async def _knowledge_problem(self, job: ScheduledJob) -> str:
        """Why the job's knowledge base cannot be used right now, or ``""``.

        A run that carried on without its reference documents would write a report that looks fine and is not,
        so it stops with the reason instead.
        """
        if not job.knowledge_base_id:
            return ""
        registry = self._registry()
        module = next(
            (m for m in (registry.modules if registry else []) if isinstance(m, KnowledgeModule)),
            None,
        )
        if module is None or not module.enabled:
            return "This job uses a knowledge base, but the Knowledge bases module is switched off in Settings."
        kb = module.repo.get_kb(job.knowledge_base_id)
        if kb is None:
            return (
                "The knowledge base this job uses has been deleted. Edit the job to choose another."
            )
        if problem := await module.compatibility(kb):
            return f"The knowledge base '{kb.name}' cannot be searched right now: {problem}"
        if not any(s.status == "ready" for s in module.repo.list_sources(kb.id)):
            return f"The knowledge base '{kb.name}' has no sources ready yet, so there is nothing to draw on."
        return ""

    def _plan_enabled(self) -> bool:
        """Is the Plan module switched on? (It is when the settings do not say.)"""
        return self._settings.modules.enabled.get("plan", True)

    def _system_prompt(self) -> str:
        from citraia.chats import (
            build_system_prompt,  # imported here for the circular-import reason in ``run``
        )

        now = self._clock()
        return (
            f"{build_system_prompt(self._settings, include_style=False)}\n\n"
            f"Current date and time: {now:%A %d %B %Y, %H:%M} ({now.tzname()}). "
            "You are running as a scheduled job: nobody is watching, so do the task completely and finish with "
            "a clear final answer."
            + (
                " A long run shortens the results of older tool calls to keep things fast, so as you go, write down "
                "in your own words (in a short note before your next tool call, or in your plan steps) any facts you "
                "will need later: names, dates, numbers, links. If a result you need has been shortened, run the "
                "tool again."
                if self._settings.modules.scheduler.shorten_over_tokens
                else ""
            )
            + (
                f" If the task has three or more steps, your very first action must be a call to {PLAN_TOOL} "
                "listing the steps, before you use any other tool. Call it again as you finish each step, "
                "and do not give your final answer until every step is done."
                if self._plan_enabled()
                else ""
            )
        )

    def _failure(
        self,
        job: ScheduledJob,
        session: ChatSession,
        reason: str,
        *,
        status: str = "failed",
        hint: str = "",
    ) -> JobOutcome:
        """Record a failed run as a chat: your prompt, then what went wrong. (If the run had already got as far
        as saving part of a chat, the explanation is added to that chat instead.)"""
        text = f"This scheduled job failed: {reason.rstrip('. ')}."
        if status == "timed out":
            text = reason
        if hint:
            text += f"\n\n{hint}"
        self._add_note(job, session, text)
        self._chats.add_tag(session.id, FAILED_TAG)
        return JobOutcome(status, session.id, reason)

    def _add_note(self, job: ScheduledJob | None, session: ChatSession, text: str) -> None:
        """Add an assistant message to a run's chat (with your prompt first if nothing had been saved yet)."""
        if job is not None and not self._chats.list_messages(session.id):
            self._chats.add_message(session.id, "user", job.prompt)
        self._chats.add_message(session.id, "assistant", text)
        if job is not None:
            self._chats.rename_session(session.id, job.name)
