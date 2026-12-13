"""Shortening old tool results when a long unattended run has grown too big.

A scheduled job that searches and reads many pages keeps every page in the conversation, and can outgrow the model's
context window. Cutting old results down avoids that, but it is not free, so by default it happens only as a last
resort, when the server has refused a request as too long:

* changing an old message makes the server read the conversation again (with some models all of it, every time);
* the model loses what was cut and may have to fetch it again.

A size limit can also be set, for a server that is slow to read a very long conversation again (its saved copy of the
earlier part can be lost, and reading hundreds of thousands of tokens takes minutes).

When it happens, the results of tool calls from earlier rounds are cut down to their first few hundred characters,
in one go. The most recent rounds are kept whole, and so are the model's own words, so
whatever it wrote down as it went (and its plan) carries on. The *saved* chat is never touched: it still holds every
result in full. Only what is sent to the model is shorter.

It is done in one batch, not a little every round, because changing an old message makes the server read everything
after it again: trimming one result per round would cost a re-read every round, trimming a lot rarely costs one.
For the same reason each batch cuts well past the limit, down to about half of it (keeping fewer whole rounds if that
is what it takes), so the next one is many rounds away and what the server has to read again is smaller.

Python ideas used here:

* Plain functions over the list-of-dictionaries messages that the chat API uses.
* A frozen dataclass for the answer, and ``{**message, "content": ...}`` to copy a dictionary with one key changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CHARS_PER_TOKEN = (
    3.5  # a rough rule for mixed web text and JSON; only used to compare with the limit
)
MIN_LIMIT_TOKENS = (
    20_000  # a smaller limit would shorten results every round, which costs more than it saves
)
KEEP_ROUNDS = 3  # the results of this many of the newest tool rounds are always kept whole
KEEP_CHARS = 600  # how much of a shortened result is kept
MIN_TRIM_CHARS = 1_500  # a result shorter than this is not worth shortening
MARK = "[... older tool result shortened"


@dataclass(frozen=True, slots=True)
class Trimmed:
    """What one trimming did: how many results it shortened, and the estimated size before and after."""

    count: int
    tokens_before: int
    tokens_after: int
    calls: tuple[
        tuple[str, str], ...
    ] = ()  # the name and arguments of each call whose result was cut


def message_chars(message: dict[str, Any]) -> int:
    """How many characters of text one message carries (pictures are not counted)."""
    content = message.get("content")
    if isinstance(content, str):
        size = len(content)
    elif isinstance(content, list):
        size = sum(len(str(part.get("text", ""))) for part in content if isinstance(part, dict))
    else:
        size = 0
    for call in message.get("tool_calls") or ():
        size += len(str(call.get("function", {}).get("arguments", "")))
    return size


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """About how many tokens these messages are."""
    return round(sum(message_chars(m) for m in messages) / CHARS_PER_TOKEN)


def trim_old_tool_results(
    messages: list[dict[str, Any]],
    keep_rounds: int = KEEP_ROUNDS,
    target_tokens: int | None = None,
) -> Trimmed:
    """Shorten, in place, every long tool result older than the newest ``keep_rounds`` rounds of tool calls.

    With ``target_tokens`` it keeps going while the conversation is still bigger than that, keeping one round fewer
    whole each time (never fewer than the newest one), so a batch leaves room to grow instead of just squeezing
    under the limit and having to do it all again a few rounds later.
    """
    before = estimate_tokens(messages)
    rounds = [
        i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    count = 0
    calls: list[tuple[str, str]] = []
    first = max(1, keep_rounds)
    for keep in range(first, 0, -1) if target_tokens is not None else (first,):
        if len(rounds) <= keep:
            continue  # too few rounds to cut any at this setting; a smaller one may
        cutoff = rounds[-keep]  # everything from here on is recent
        for i in range(cutoff):
            message = messages[i]
            content = message.get("content")
            if (
                message.get("role") != "tool"
                or not isinstance(content, str)
                or len(content) < MIN_TRIM_CHARS
                or MARK in content[KEEP_CHARS:]
            ):
                continue
            left_out = len(content) - KEEP_CHARS
            messages[i] = {
                **message,
                "content": f"{content[:KEEP_CHARS]}\n\n{MARK} to keep the conversation small: "
                f"{left_out:,} more characters left out. If you need them, run the tool again.]",
            }
            count += 1
            if (call := _call_of(messages, i)) is not None:
                calls.append(call)
        if target_tokens is None or estimate_tokens(messages) <= target_tokens:
            break
    return Trimmed(count, before, estimate_tokens(messages), tuple(calls))


def _call_of(messages: list[dict[str, Any]], index: int) -> tuple[str, str] | None:
    """The name and arguments of the call that the tool result at ``index`` answers."""
    wanted = messages[index].get("tool_call_id")
    for message in reversed(messages[:index]):
        for call in message.get("tool_calls") or ():
            if call.get("id") == wanted:
                function = call.get("function", {})
                return str(function.get("name", "")), str(function.get("arguments", ""))
    return None
