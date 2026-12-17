"""Property-based tests: state a rule that must always hold, and let Hypothesis make up inputs to try to break it.

An ordinary test says "given this input, expect that answer". These say "for **any** input of this kind, this must be
true", and Hypothesis tries hundreds of them. When one breaks the rule, it is cut down to the simplest input that still
does, and remembered (in the ``.hypothesis`` folder) so the next run tries it first. When that finds a real fault, fix
it and add the input as an ``@example`` so it is always tried, on every computer.

Python ideas used here:

* A *strategy* (``st.integers()``, ``st.text()``...) is a recipe for making up values; ``@given`` feeds them to a test.
* ``st.composite`` builds a new strategy out of others.
* ``asyncio.run`` runs one asynchronous call to completion inside an ordinary test.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx2 as httpx
from hypothesis import example, given, settings
from hypothesis import strategies as st

from citraia.chats.text import highlight_parts
from citraia.modules import dotnet_syntax
from citraia.modules.knowledge.chunker import chunk_text
from citraia.modules.scheduler import cron
from citraia.modules.ssrf import FetchError, SafeFetcher, choose_address, is_public_ipv4
from citraia.security import sanitize_untrusted
from citraia.webui.voice_out import MAX_CHARS, PARAGRAPH_END, SpeechStream, pieces_for

# No time limit per input: a slow or busy computer should not fail a test that is about being right.
settings.register_profile("citraia", deadline=None)
settings.load_profile("citraia")

# --- the web reader never reaches into your own network ----------------------------------------------------------------

PRIVATE_NETWORKS = [
    ipaddress.ip_network(text)
    for text in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
]

private_addresses = st.sampled_from(PRIVATE_NETWORKS).flatmap(
    lambda net: st.integers(0, net.num_addresses - 1).map(lambda n: str(net[n]))
)
public_addresses = st.sampled_from(["93.184.216.34", "8.8.8.8", "151.101.1.140"])
any_addresses = st.one_of(private_addresses, public_addresses, st.ip_addresses().map(str))


def is_private(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.version != 4 or any(ip in net for net in PRIVATE_NETWORKS)


@given(private_addresses)
def test_an_address_on_your_own_network_is_never_public(address: str):
    assert not is_public_ipv4(address)


@given(st.ip_addresses(v=6).map(str))
def test_no_ipv6_address_is_accepted(address: str):
    assert not is_public_ipv4(address)


@st.composite
def written_privately(draw: st.DrawFn) -> str:
    """A private address written in one of the ways a computer will still understand."""
    number = int(ipaddress.ip_address(draw(private_addresses)))
    parts = [(number >> shift) & 255 for shift in (24, 16, 8, 0)]
    return draw(
        st.sampled_from(
            [
                ".".join(str(p) for p in parts),
                str(number),
                hex(number),
                ".".join(hex(p) for p in parts),
                ".".join(f"0{p:o}" for p in parts),
                f"::ffff:{'.'.join(str(p) for p in parts)}",
            ]
        )
    )


async def numbers_only(host: str, port: int) -> list[str]:
    """What the operating system makes of a number, without asking any name server."""
    try:
        found = socket.getaddrinfo(
            host, port, socket.AF_INET, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST
        )
    except OSError as error:
        raise FetchError(str(error)) from error
    return [str(item[4][0]) for item in found]


@given(written_privately())
def test_a_private_address_is_refused_however_it_is_written(host: str):
    async def attempt() -> str | None:
        try:
            return await choose_address(host, 80, numbers_only)
        except FetchError:
            return None

    assert asyncio.run(attempt()) is None


def fetch_and_record(url: str, addresses: list[str], redirect: str | None) -> list[str]:
    """Fetch with a pretend network; returns the address of every connection made. Any error but FetchError fails."""
    reached: list[str] = []

    async def resolver(host: str, port: int) -> list[str]:
        try:
            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            return addresses

    def answer(request: httpx.Request) -> httpx.Response:
        reached.append(request.url.host)
        if redirect is not None and len(reached) == 1:
            return httpx.Response(302, headers={"location": redirect})
        return httpx.Response(200, text="page")

    async def attempt() -> None:
        fetcher = SafeFetcher(resolver=resolver, transport=httpx.MockTransport(answer))
        with contextlib.suppress(FetchError):
            await fetcher.fetch(url)

    asyncio.run(attempt())
    return reached


@given(st.lists(any_addresses, max_size=4))
def test_a_name_is_only_ever_connected_to_at_a_public_address(addresses: list[str]):
    for reached in fetch_and_record("http://example.com/", addresses, None):
        assert not is_private(reached)


# Addresses and near-addresses: the characters that make a URL parser work hard.
url_tails = st.text(alphabet="abc.012789:/[]@?#%-_ \\", max_size=24)
locations = st.one_of(
    private_addresses.map(lambda a: f"http://{a}/admin"),
    st.sampled_from(["http://[::1]/", "ftp://example.com/", "//127.0.0.1/", "file:///etc/passwd"]),
    url_tails.map(lambda t: f"http://{t}"),
    url_tails,
)


@given(locations.filter(lambda text: text.isascii() and text.strip() == text and text != ""))
@example("http://[")
@example("a:0")
@example(":a:")
def test_a_redirect_cannot_lead_into_your_own_network(location: str):
    for reached in fetch_and_record("http://example.com/", ["93.184.216.34"], location):
        assert not is_private(reached)


@given(url_tails)
@example("[")
@example("example.com:99999999")
def test_any_web_address_gets_a_page_or_a_reason(tail: str):
    """A badly formed address must come back as a ``FetchError`` with words in it, not as some other crash."""
    for reached in fetch_and_record(f"http://{tail}", ["93.184.216.34"], None):
        assert not is_private(reached)


# --- schedules run when they say --------------------------------------------------------------------------------------

DAY = st.integers(0, 7)


@st.composite
def weekday_parts(draw: st.DrawFn) -> tuple[str, set[int]]:
    """One part of a cron day-of-week field and the days (0 = Sunday) that classic cron means by it."""
    kind = draw(st.sampled_from(["number", "range", "every", "range-step", "from-step"]))
    step = draw(st.integers(1, 6))
    low, high = sorted((draw(DAY), draw(DAY)))
    if kind == "number":
        return str(low), {low % 7}
    if kind == "range":
        return f"{low}-{high}", {d % 7 for d in range(low, high + 1)}
    if kind == "every":
        return f"*/{step}", set(range(0, 7, step))
    if kind == "range-step":
        return f"{low}-{high}/{step}", {d % 7 for d in range(low, high + 1, step)}
    start = min(low, 6)
    return f"{start}/{step}", set(range(start, 7, step))


moments = st.datetimes(
    min_value=datetime(2026, 1, 1), max_value=datetime(2040, 1, 1), timezones=st.just(UTC)
)


@given(
    st.lists(weekday_parts(), min_size=1, max_size=3),
    st.integers(0, 23),
    st.integers(0, 59),
    moments,
)
def test_a_weekly_job_runs_next_on_the_right_day_and_time(parts, hour, minute, after):
    expression = f"{minute} {hour} * * {','.join(text for text, _ in parts)}"
    days = set().union(*(meant for _, meant in parts))
    with patch.object(cron, "local_timezone", lambda: UTC):
        found = cron.next_run(expression, after)
    assert found is not None and after < found <= after + timedelta(days=7)
    assert (found.isoweekday() % 7) in days
    assert (found.hour, found.minute) == (hour, minute)


def fired_by_a_running_scheduler(
    expression: str, after: datetime, count: int, zone: ZoneInfo
) -> list[datetime]:
    """The times a running scheduler would fire at: each asked for just after the one before, as APScheduler does."""
    trigger = cron.trigger_for(expression)
    times = [trigger.get_next_fire_time(None, after.astimezone(zone))]
    while len(times) < count:
        now = (times[-1].astimezone(UTC) + timedelta(seconds=0.5)).astimezone(zone)
        times.append(trigger.get_next_fire_time(times[-1], now))
    return [moment.astimezone(UTC) for moment in times]


@given(st.integers(0, 23), st.integers(0, 59), moments)
@example(1, 30, datetime(2026, 10, 24, 12, 0, tzinfo=UTC))  # the night British clocks go back
@example(1, 30, datetime(2026, 10, 25, 1, 10, tzinfo=UTC))  # started during the repeated hour
@example(1, 30, datetime(2027, 3, 27, 12, 0, tzinfo=UTC))  # the night they go forward
def test_a_daily_job_runs_once_a_day_whatever_the_clocks_do(hour, minute, after):
    london = ZoneInfo("Europe/London")
    expression = f"{minute} {hour} * * *"
    with patch.object(cron, "local_timezone", lambda: london):
        for times in (
            cron.upcoming(expression, after, 4),  # what the job list shows
            fired_by_a_running_scheduler(expression, after, 4, london),  # what runs
        ):
            assert len(times) == 4 and times[0] >= after
            for earlier, later in zip(times, times[1:], strict=False):
                assert timedelta(hours=20) <= later - earlier <= timedelta(hours=28), times


def test_an_hourly_job_runs_through_both_of_a_repeated_hour():
    london = ZoneInfo("Europe/London")
    with patch.object(cron, "local_timezone", lambda: london):
        times = cron.upcoming("0 * * * *", datetime(2026, 10, 24, 23, 30, tzinfo=UTC), 3)
    assert [moment.hour for moment in times] == [
        0,
        1,
        2,
    ]  # in UTC: three hours running, none skipped


@given(
    st.sampled_from(cron.FREQUENCIES),
    st.integers(0, 23),
    st.integers(0, 11).map(lambda n: n * cron.MINUTE_STEP),
    st.integers(0, 6),
    st.integers(1, 31),
)
def test_a_picker_schedule_reads_back_as_the_same_choice(frequency, hour, minute, weekday, day):
    extra = {"weekly": {"weekday": weekday}, "monthly": {"day": day}}.get(frequency, {})
    schedule = cron.SimpleSchedule(frequency, hour, minute, **extra)
    assert cron.read_simple(cron.simple_expression(schedule)) == schedule


# --- the code checks answer for any text ------------------------------------------------------------------------------

code_like = st.lists(
    st.sampled_from(
        [
            "Sub", "End", "If", "Then", "Else", "For", "Next", "Class", "Function", "_", "'", '"', "#If",
            "{", "}", "(", ")", ";", "//", "/*", "*/", "class ", "x", " ", "\n", "\r\n", "é", "\x00", ":",
        ]
    ),
    max_size=40,
).map("".join)  # fmt: skip


@given(st.sampled_from(["csharp", "vb"]), st.one_of(code_like, st.text(max_size=200)))
def test_the_syntax_check_answers_for_any_text(kind: str, text: str):
    assert all(line >= 1 for line in dotnet_syntax.error_lines(kind, text))
    dotnet_syntax.vb_balance(text)
    dotnet_syntax.vb_block_notes(None, text)


# --- text is not lost or changed on the way ----------------------------------------------------------------------------


@given(st.text(max_size=200), st.text(max_size=30))
def test_highlighting_never_changes_the_text(text: str, query: str):
    assert "".join(piece for piece, _ in highlight_parts(text, query)) == text


@given(st.text(alphabet="ab .\n\t", max_size=300), st.integers(1, 12), st.data())
def test_cutting_a_document_into_chunks_loses_no_words(text: str, size: int, data: st.DataObject):
    overlap = data.draw(st.integers(0, size - 1))
    chunks = chunk_text(text, size, overlap)
    words = chunks[0].split() if chunks else []
    for chunk in chunks[1:]:
        words += chunk.split()[overlap:]
    assert words == text.split()


@given(st.text(max_size=200))
def test_cleaning_fetched_text_twice_changes_nothing_more(text: str):
    once = sanitize_untrusted(text)
    assert sanitize_untrusted(once) == once


# The Markdown a model writes, including the awkward parts for something reading it as it arrives: what starts a line,
# what goes within one, and whole lines of their own (code blocks and tables).
in_line = st.sampled_from(
    [
        "The lemon is ripe. ", "Is it? ", "Yes! ", "Use e.g. a knife. ", "Dr. Smith agrees. ", "**bold** ", "**Note. This.** ",
        "`code` ", "[a link. here](http://example.com/a.b) ", "http://example.com/x. ", "and so on ", "<b>", "</b>",
        "a, " * 40, "word " * 40,
    ]
)  # fmt: skip
prose_lines = st.tuples(
    st.sampled_from(["", "", "- ", "1. ", "# ", "> "]), st.lists(in_line, max_size=6).map("".join)
).map("".join)
whole_lines = st.sampled_from(
    ["", "| a | b. c |\n|---|---|\n| d. | e |", "```python\nx = 1. y\n\nz\n```", "---"]
)
replies = st.lists(st.one_of(prose_lines, whole_lines), max_size=8).map("\n".join)


def spoken_words(pieces: list[str]) -> list[str]:
    return re.findall(r"\w+", " ".join(piece.removesuffix(PARAGRAPH_END) for piece in pieces))


@given(replies, st.lists(st.integers(1, 30), min_size=1, max_size=20))
@example("**bold** [a link. here](http://example.com/a.b) The lemon is ripe. ", [1])
@example("See [part 1. Setup](docs/setup.md) first. ", [1])
@example("1. http://example.com/x. The lemon is ripe. ", [1])
@example("1. <b>http://example.com/x. The lemon is ripe. ", [1])
def test_reading_a_reply_as_it_arrives_says_the_same_words_as_reading_it_whole(reply, sizes):
    stream, pieces, at, turn = SpeechStream(), [], 0, 0
    while at < len(reply):
        step = sizes[turn % len(sizes)]
        pieces += stream.feed(reply[at : at + step])
        at, turn = at + step, turn + 1
    pieces += stream.finish()
    assert spoken_words(pieces) == spoken_words(pieces_for(reply))
    assert all(len(piece.removesuffix(PARAGRAPH_END)) <= MAX_CHARS + 1 for piece in pieces)
