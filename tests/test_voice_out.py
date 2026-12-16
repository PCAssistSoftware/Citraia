"""Tests for reading answers aloud: the text clean-up, the speak call and route, the player's page side and the avatar."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest
from nicegui import app, ui
from nicegui.testing import User

from citraia.config import LemonadeSettings, Settings
from citraia.lemonade import LemonadeClient, TextDelta
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.models import ModelInfo
from citraia.modules import SpeechModule
from citraia.modules.speech import (
    MAX_SPEAK_CHARS,
    NO_VOICE_MODEL,
    VOICES,
    SpeechError,
    playback_rate,
)
from citraia.webui.avatar import TALK_AFTER_SECONDS, VOICE_WAIT_SECONDS
from citraia.webui.context import set_context
from citraia.webui.voice_out import (
    GAP_HEADER,
    MAX_CHARS,
    PARAGRAPH_END,
    RATE_HEADER,
    ROUTE,
    SAMPLE_TEXT,
    ReadAloud,
    SpeechStream,
    clean_for_speech,
    pieces_for,
    serve_speak,
)
from tests.conftest import must
from tests.test_avatar import brain, states
from tests.test_settings_sections import open_section, save
from tests.test_webui import FakeLemonade, make_context

MP3 = b"ID3fake mp3 audio"
KOKORO = ModelInfo(id="kokoro-v1", labels=["tts"], downloaded=True)
CHAT = ModelInfo(id="Chat", labels=["chat"], downloaded=True)


# --- cleaning Markdown for the ear --------------------------------------------------------------------------------


def test_markdown_marks_are_not_read_out():
    text = "# Plan\n\nThis is **bold**, *slanted* and `code`. See [the guide](https://example.com/guide)."
    assert clean_for_speech(text) == "Plan.\nThis is bold, slanted and code. See the guide."


def test_code_blocks_tables_addresses_and_pictures_are_skipped():
    text = (
        "Before.\n\n```python\nprint('hi')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "![chart](/generated/x.png)\nVisit https://example.com now.\n\n---\n\nAfter."
    )
    assert clean_for_speech(text) == "Before.\nVisit now.\nAfter."


def test_a_code_block_that_is_still_open_is_skipped_too():
    assert clean_for_speech("Done.\n```js\nlet x = 1;") == "Done."


def test_list_items_and_headings_get_a_pause():
    assert clean_for_speech("- eggs\n- 2) bread\n1. milk") == "eggs.\n2) bread.\nmilk."


def test_emoji_and_empty_lines_vanish():
    assert clean_for_speech("Hello \U0001f600 there\n\n   \n***") == "Hello there."


# --- cutting a reply into pieces ----------------------------------------------------------------------------------


def test_the_first_sentence_is_released_as_soon_as_it_is_long_enough():
    stream = SpeechStream()
    assert stream.feed("Here is the first idea") == []
    assert stream.feed(", and it matters. And the sec") == [
        "Here is the first idea, and it matters."
    ]
    assert stream.feed("ond one is still being written") == []
    assert stream.finish() == ["And the second one is still being written."]


def test_short_sentences_are_joined_into_one_piece():
    pieces = pieces_for("Yes. No. Maybe. " * 6)
    assert len(pieces) < 6 and all(len(p) <= MAX_CHARS for p in pieces)
    assert " ".join(pieces).count("Maybe.") == 6


def test_a_piece_that_ends_a_paragraph_carries_the_mark():
    pieces = pieces_for(
        "A short opening line.\n\nThen a second paragraph with a good many more words in it than the first.\n"
    )
    assert pieces[0] == "A short opening line." + PARAGRAPH_END
    assert len(pieces) == 2 and pieces[-1].endswith(PARAGRAPH_END)


def test_a_streamed_piece_cut_inside_a_line_has_no_paragraph_mark():
    stream = SpeechStream()
    pieces = stream.feed("Here is the first idea, and it matters. And the second one is coming")
    assert pieces == ["Here is the first idea, and it matters."]  # more of the same line follows


def test_list_items_end_their_pieces_with_the_mark_and_nothing_is_lost():
    pieces = pieces_for("Steps:\n\n- Open it.\n- Close it.\n- Done now.\n")
    assert all(p.endswith(PARAGRAPH_END) for p in pieces[:-1])
    assert " ".join(p.strip() for p in pieces) == "Steps: Open it. Close it. Done now."


def test_abbreviations_and_list_numbers_do_not_end_a_piece():
    pieces = pieces_for("Ask Dr. Smith, e.g. in the morning, about the 3.5 litres. Then rest well.")
    assert " ".join(pieces).startswith("Ask Dr. Smith, for example, in the morning")
    assert all(not p.endswith(("Dr.", "e.g.")) for p in pieces)


def test_a_streamed_reply_gives_the_same_words_as_the_whole_text():
    text = (
        "# Title\n\nA first paragraph with **bold** words. Another sentence here.\n\n"
        "```py\nignored()\n```\n\n- one\n- two\n\nThe end, with a final sentence that is not long"
    )
    whole = " ".join(pieces_for(text))
    for size in (1, 3, 7, 50):
        stream = SpeechStream()
        out: list[str] = []
        for i in range(0, len(text), size):
            out += stream.feed(text[i : i + size])
        out += stream.finish()
        assert " ".join(out) == whole, size


def test_a_code_block_split_across_deltas_is_never_released():
    stream = SpeechStream()
    out = stream.feed("Here is how it works. ")
    out += stream.feed("```python\nsecret_code()\n")
    out += stream.feed("more_code()\n```\nThat was it.")
    out += stream.finish()
    spoken = " ".join(out)
    assert "code" not in spoken and "That was it." in spoken


def test_a_very_long_sentence_is_cut_at_a_comma_or_space():
    sentence = ", ".join(["a fairly ordinary clause"] * 40) + "."
    pieces = pieces_for(sentence)
    assert len(pieces) > 1 and all(len(p) <= MAX_CHARS for p in pieces)
    assert " ".join(pieces).replace(" ", "") == sentence.replace(" ", "")


def test_nothing_to_say_gives_no_pieces():
    assert pieces_for("```\ncode only\n```") == []
    assert pieces_for("") == []


# --- the client ---------------------------------------------------------------------------------------------------


def client_with(handler) -> LemonadeClient:
    transport = httpx.MockTransport(handler)
    return LemonadeClient(
        LemonadeSettings(base_url="http://test/v1/"),
        openai_client=object(),
        http_client=httpx.AsyncClient(base_url="http://test/v1/", transport=transport),
    )


async def test_the_client_asks_for_an_mp3_with_the_voice_and_speed():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=MP3)

    audio = await client_with(handler).speak(
        "Hello there.", "kokoro-v1", voice="bf_emma", speed=1.2
    )

    assert audio == MP3
    assert seen[0].url.path == "/v1/audio/speech"
    assert json.loads(seen[0].content) == {
        "model": "kokoro-v1",
        "input": "Hello there.",
        "voice": "bf_emma",
        "speed": 1.2,
        "response_format": "mp3",
    }


async def test_a_refusal_or_an_empty_answer_is_a_readable_error():
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "backend returned HTTP 500"}})

    with pytest.raises(LemonadeError, match="kokoro-v1"):
        await client_with(refuse).speak("Hi.", "kokoro-v1", voice="nobody")

    def nothing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    with pytest.raises(LemonadeError):
        await client_with(nothing).speak("Hi.", "kokoro-v1")


def test_models_labelled_tts_are_recognised():
    assert KOKORO.is_tts and not CHAT.is_tts


# --- the module ---------------------------------------------------------------------------------------------------


class FakeVoiceClient:
    def __init__(self, models: list[ModelInfo]) -> None:
        self.models = models
        self.calls: list[tuple[str, str, str, float]] = []
        self.error: Exception | None = None

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return self.models

    async def speak(self, text: str, model: str, *, voice: str = "", speed: float = 1.0) -> bytes:
        self.calls.append((text, model, voice, speed))
        if self.error:
            raise self.error
        return MP3


def module_with(client: FakeVoiceClient, settings: Settings | None = None) -> SpeechModule:
    return SpeechModule(settings or Settings(), client)


async def test_the_module_picks_kokoro_and_uses_the_chosen_voice_and_speed():
    settings = Settings()
    settings.modules.speech.voice = "am_adam"
    settings.modules.speech.speed = 1.3
    other = ModelInfo(id="Other-TTS", labels=["tts"], downloaded=True)
    client = FakeVoiceClient([CHAT, other, KOKORO])

    audio = await module_with(client, settings).speak("  Say this.  ")

    assert audio == MP3
    assert client.calls == [("Say this.", "kokoro-v1", "am_adam", 1.3)]


async def test_a_chosen_voice_model_is_used_without_asking_lemonade_which_exist():
    settings = Settings()
    settings.modules.speech.voice_model = "Other-TTS"
    client = FakeVoiceClient([])
    await module_with(client, settings).speak("Hi.")
    assert client.calls[0][1] == "Other-TTS"


async def test_no_voice_model_empty_text_and_huge_text_are_refused_in_words():
    with pytest.raises(SpeechError) as raised:
        await module_with(FakeVoiceClient([CHAT])).speak("Hi.")
    assert str(raised.value) == NO_VOICE_MODEL
    client = FakeVoiceClient([KOKORO])
    module = module_with(client)
    with pytest.raises(SpeechError, match="nothing to read"):
        await module.speak("   ")
    with pytest.raises(SpeechError, match="too much"):
        await module.speak("x" * (MAX_SPEAK_CHARS + 1))
    assert client.calls == []


async def test_a_lemonade_failure_reaches_the_person_as_a_speech_error():
    client = FakeVoiceClient([KOKORO])
    client.error = LemonadeError("server said no")
    with pytest.raises(SpeechError, match="server said no"):
        await module_with(client).speak("Hi.")


async def test_a_raised_pitch_is_asked_for_slower_so_only_the_pitch_changes():
    settings = Settings()
    settings.modules.speech.pitch = 12.0  # an octave: the browser plays it twice as fast
    client = FakeVoiceClient([KOKORO])
    await module_with(client, settings).speak("Hi.")
    assert client.calls[0][3] == 0.5
    assert playback_rate(12.0) == 2.0 and playback_rate(0.0) == 1.0
    assert playback_rate(100.0) == 2.0 and playback_rate(-100.0) == playback_rate(-6.0)


async def test_values_given_in_the_call_replace_the_saved_ones():
    settings = Settings()
    settings.modules.speech.speed = 1.2
    client = FakeVoiceClient([KOKORO])
    await module_with(client, settings).speak(
        "Hi.", voice="am_adam", speed=1.5, pitch=0.0, model="Other-TTS"
    )
    assert client.calls == [("Hi.", "Other-TTS", "am_adam", 1.5)]


async def test_the_asked_speed_stays_inside_what_the_voice_model_accepts():
    client = FakeVoiceClient([KOKORO])
    module = module_with(client)
    await module.speak("Hi.", speed=2.0, pitch=-6.0)  # 2.0 / 0.707 is too fast: clamped
    await module.speak("Hi.", speed=0.5, pitch=12.0)  # 0.5 / 2 is too slow: clamped
    assert [call[3] for call in client.calls] == [2.0, 0.5]


def test_the_pause_after_a_piece_is_longer_after_a_paragraph_and_kept_in_range():
    module = module_with(FakeVoiceClient([KOKORO]))
    assert module.gap_for(False) == 0.0
    assert module.gap_for(True) == 0.3
    assert module.gap_for(False, pause=0.5) == 0.5
    assert (
        module.gap_for(True, pause=0.5, paragraph_pause=0.2) == 0.5
    )  # never shorter than the plain pause
    assert module.gap_for(True, paragraph_pause=99) == 3.0


def test_every_offered_voice_is_named_for_the_settings_list():
    assert "bf_emma" in VOICES and all(label for label in VOICES.values())
    assert Settings().modules.speech.voice in VOICES


# --- the avatar ---------------------------------------------------------------------------------------------------


def test_while_a_reply_is_read_aloud_the_text_does_not_move_the_mouth():
    cat, sent, clock = brain()
    cat.turn_started()
    cat.voiced = True
    cat.on_event(TextDelta("Some words."))
    cat.tick()
    assert not [m for m in sent if m["type"] == "text"]
    assert cat.state == "thinking"
    cat.voice_started()
    assert cat.state == "speaking" and cat.audio_playing


def test_the_mouth_keeps_going_until_the_voice_ends_not_until_a_timer():
    cat, sent, clock = brain()
    cat.turn_started()
    cat.voiced = True
    cat.voice_started()
    cat.turn_finished(ok=True)
    clock.now += TALK_AFTER_SECONDS + 5
    cat.tick()
    assert cat.state == "speaking"  # the text has all arrived but the voice is still going
    assert not [m for m in sent if m["type"] == "textEnd"]
    cat.voice_ended()
    assert cat.state == "idle" and not cat.voiced and not cat.audio_playing


def test_a_voice_that_never_reports_back_is_given_up_on():
    cat, sent, clock = brain()
    cat.turn_started()
    cat.voiced = True
    cat.turn_finished(ok=True)
    clock.now += VOICE_WAIT_SECONDS + 1
    cat.tick()
    assert not cat.voiced
    assert states(sent)[-1] in ("idle", "speaking")
    assert cat.state != "thinking"


def test_a_failed_turn_stops_waiting_for_a_voice():
    cat, sent, _ = brain()
    cat.turn_started()
    cat.voiced = True
    cat.turn_finished(ok=False)
    assert not cat.voiced and cat.state == "idle"


def test_a_reading_that_ends_while_the_reply_is_still_coming_goes_back_to_thinking():
    cat, sent, _ = brain()
    cat.turn_started()
    cat.voiced = True
    cat.voice_started()
    cat.voice_ended()
    assert cat.state == "thinking"


# --- the page's side of the player --------------------------------------------------------------------------------


class Js:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, code: str, **_: Any) -> None:
        self.calls.append(code)


async def test_the_controller_drives_the_player_and_hears_back(user: User):
    js, changes, notices = Js(), [], []
    holder: dict[str, ReadAloud] = {}

    @ui.page("/voice-test")
    def page() -> None:
        holder["v"] = ReadAloud(
            lambda kind, voice_id: changes.append((kind, voice_id)),
            run_js=js,
            notify=lambda message, **_: notices.append(message),
        )

    await user.open("/voice-test")
    voice = holder["v"]
    voice.begin("abc")
    voice.add("Hello there.")
    voice.add("   ")
    voice.close()
    assert js.calls == [
        'lrVoice.start("abc")',
        'lrVoice.add("abc", "Hello there.")',
        'lrVoice.close("abc")',
    ]
    assert voice.active

    voice._event(SimpleNamespace(args={"type": "start", "id": "abc"}))
    assert voice.playing
    voice._event(SimpleNamespace(args={"type": "end", "id": "abc"}))
    assert not voice.active and not voice.playing
    assert changes == [("start", "abc"), ("end", "abc")]
    voice.stop()  # nothing is being read: no call
    assert js.calls[-1] == 'lrVoice.close("abc")'


async def test_pausing_and_resuming_follow_what_the_player_reports(user: User):
    js, changes = Js(), []
    holder: dict[str, ReadAloud] = {}

    @ui.page("/voice-test-pause")
    def page() -> None:
        holder["v"] = ReadAloud(
            lambda kind, voice_id: changes.append((kind, voice_id)),
            run_js=js,
            notify=lambda *a, **k: None,
        )

    await user.open("/voice-test-pause")
    voice = holder["v"]
    voice.toggle_pause()  # nothing is being read: no call
    assert js.calls == []
    voice.begin("p1")
    voice.toggle_pause()
    assert (
        js.calls[-1] == "lrVoice.pause()" and not voice.paused
    )  # held only once the player says so
    voice._event(SimpleNamespace(args={"type": "pause", "id": "p1"}))
    assert voice.paused
    voice.toggle_pause()
    assert js.calls[-1] == "lrVoice.resume()"
    voice._event(SimpleNamespace(args={"type": "resume", "id": "p1"}))
    assert not voice.paused
    voice._event(SimpleNamespace(args={"type": "pause", "id": "p1"}))
    voice._event(SimpleNamespace(args={"type": "end", "id": "p1"}))
    assert not voice.active and not voice.paused  # a reading that ends is no longer held
    assert [kind for kind, _ in changes] == ["pause", "resume", "pause", "end"]


async def test_a_message_from_an_old_reading_is_ignored_and_an_error_is_shown(user: User):
    js, changes, notices = Js(), [], []
    holder: dict[str, ReadAloud] = {}

    @ui.page("/voice-test-old")
    def page() -> None:
        holder["v"] = ReadAloud(
            lambda kind, voice_id: changes.append((kind, voice_id)),
            run_js=js,
            notify=lambda message, **_: notices.append(message),
        )

    await user.open("/voice-test-old")
    voice = holder["v"]
    voice.begin("new")
    voice._event(SimpleNamespace(args={"type": "end", "id": "old"}))
    assert voice.active and changes == []
    voice._event(SimpleNamespace(args={"type": "error", "id": "new", "message": "no voice"}))
    assert notices == ["no voice"] and voice.active  # the player's own "end" follows
    voice.stop()
    assert js.calls[-1] == "lrVoice.stop()"


# --- the page and the route ---------------------------------------------------------------------------------------


class VoiceLemonade(FakeLemonade):
    def __init__(self) -> None:
        super().__init__()
        self.spoken: list[tuple[str, str, str, float]] = []

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return [*await super().list_models(downloaded_only=downloaded_only), KOKORO]

    async def speak(self, text: str, model: str, *, voice: str = "", speed: float = 1.0) -> bytes:
        self.spoken.append((text, model, voice, speed))
        return MP3


@pytest.fixture
def voice_web(tmp_path, user: User):
    lemonade = VoiceLemonade()
    context = make_context(tmp_path, lemonade)
    module = next(m for m in must(context.modules).modules if isinstance(m, SpeechModule))
    module._client = lemonade
    set_context(context)
    from citraia.webui.page import register_pages

    serve_speak()
    register_pages()
    yield context, lemonade
    set_context(None)
    app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != ROUTE]


async def test_the_route_turns_text_into_an_mp3(user: User, voice_web):
    _, lemonade = voice_web
    await user.open("/")

    response = await user.http_client.post(ROUTE, json={"text": "Hello there."})

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == MP3
    assert lemonade.spoken == [("Hello there.", "kokoro-v1", "af_heart", 1.0)]


async def test_the_route_tells_the_player_how_fast_to_play_for_the_pitch(user: User, voice_web):
    context, lemonade = voice_web
    await user.open("/")

    normal = await user.http_client.post(ROUTE, json={"text": "Hi."})
    assert float(normal.headers[RATE_HEADER]) == 1.0
    context.settings.modules.speech.pitch = 12.0
    saved = await user.http_client.post(ROUTE, json={"text": "Hi."})
    assert float(saved.headers[RATE_HEADER]) == 2.0
    assert lemonade.spoken[-1][3] == 0.5  # asked half as fast
    # The Try this voice button sends the form's values, which win over the saved ones.
    asked = await user.http_client.post(
        ROUTE,
        json={"text": "Hi.", "voice": "am_adam", "speed": 1.4, "pitch": 0, "model": "kokoro-v1"},
    )
    assert float(asked.headers[RATE_HEADER]) == 1.0
    assert lemonade.spoken[-1] == ("Hi.", "kokoro-v1", "am_adam", 1.4)


async def test_the_route_tells_the_player_how_long_to_pause(user: User, voice_web):
    _, lemonade = voice_web
    await user.open("/")

    plain = await user.http_client.post(ROUTE, json={"text": "Hello."})
    assert float(plain.headers[GAP_HEADER]) == 0.0
    paragraph = await user.http_client.post(ROUTE, json={"text": "Hello." + PARAGRAPH_END})
    assert float(paragraph.headers[GAP_HEADER]) == 0.3
    assert lemonade.spoken[-1][0] == "Hello."  # the mark is not spoken
    # The form's values win, as for Try this voice.
    asked = await user.http_client.post(
        ROUTE, json={"text": "Hello.", "pause": 0.7, "paragraph_pause": 1.5}
    )
    assert float(asked.headers[GAP_HEADER]) == 0.7
    asked = await user.http_client.post(
        ROUTE, json={"text": "Hello.\n", "pause": 0.7, "paragraph_pause": 1.5}
    )
    assert float(asked.headers[GAP_HEADER]) == 1.5


async def test_numbers_that_are_not_numbers_are_refused_and_big_ones_are_kept_in_range(
    user: User, voice_web
):
    _, lemonade = voice_web
    await user.open("/")
    bad = await user.http_client.post(ROUTE, json={"text": "Hi.", "pitch": "high"})
    assert bad.status_code == 400
    big = await user.http_client.post(ROUTE, json={"text": "Hi.", "pitch": 99, "speed": 99})
    assert big.status_code == 200
    assert float(big.headers[RATE_HEADER]) == 2.0  # 99 semitones is kept to 12
    assert lemonade.spoken[-1][3] == 1.0  # speed 2 (kept to the top) over a rate of 2


async def test_the_route_reports_problems_in_words(user: User, voice_web):
    context, lemonade = voice_web
    await user.open("/")

    empty = await user.http_client.post(ROUTE, json={"text": "  "})
    assert empty.status_code == 422 and "nothing to read" in empty.json()["error"]
    huge = await user.http_client.post(ROUTE, json={"text": "x" * (MAX_SPEAK_CHARS + 1)})
    assert huge.status_code == 413
    bad = await user.http_client.post(ROUTE, content=b"not json")
    assert bad.status_code == 400
    context.settings.modules.enabled["speech"] = False
    off = await user.http_client.post(ROUTE, json={"text": "Hi."})
    assert off.status_code == 409
    assert lemonade.spoken == []


async def test_answers_get_a_speaker_button_only_while_speech_is_on(user: User, voice_web):
    context, _ = voice_web
    from citraia.webui.bubbles import AssistantBubble

    holder: dict[str, AssistantBubble] = {}

    @ui.page("/bubble-test")
    def page() -> None:
        holder["with"] = AssistantBubble(on_read=lambda bubble: None)
        holder["without"] = AssistantBubble()

    await user.open("/bubble-test")
    with_button, without = holder["with"], holder["without"]
    with_button._text = without._text = "An answer."
    with_button._footer.set_visibility(True)
    assert with_button._read_button.visible
    assert not without._read_button.visible


async def test_a_pause_button_shows_only_while_the_answer_is_being_read(user: User, voice_web):
    from citraia.webui.bubbles import AssistantBubble

    holder: dict[str, AssistantBubble] = {}
    pressed: list[str] = []

    @ui.page("/pause-test")
    def page() -> None:
        holder["b"] = AssistantBubble(
            on_read=lambda b: None, on_pause=lambda b: pressed.append(b.voice_id)
        )

    await user.open("/pause-test")
    bubble = holder["b"]
    assert not bubble._pause_button.visible
    bubble.set_reading(True)
    assert bubble._pause_button.visible and bubble._pause_button.props["icon"] == "pause"
    bubble._pause()
    assert pressed == [bubble.voice_id]
    bubble.set_reading(True, paused=True)
    assert bubble._pause_button.props["icon"] == "play_arrow"
    bubble.set_reading(False)
    assert not bubble._pause_button.visible


async def test_the_speaker_button_reads_the_answer_and_a_second_press_stops(user: User, voice_web):
    from citraia.webui.bubbles import AssistantBubble
    from citraia.webui.page import ChatPage

    holder: dict[str, Any] = {}
    js = Js()

    @ui.page("/read-test")
    def page() -> None:
        voice = ReadAloud(lambda kind, voice_id: None, run_js=js, notify=lambda *a, **k: None)
        bubble = AssistantBubble(on_read=lambda b: read(b))
        bubble._text = "First sentence of the answer. Second sentence of the answer, a bit longer."
        holder.update(bubble=bubble, voice=voice)

        def read(b: AssistantBubble) -> None:
            ChatPage._read_bubble(SimpleNamespace(voice=voice), b)  # type: ignore[arg-type]

    await user.open("/read-test")
    bubble, voice = holder["bubble"], holder["voice"]
    bubble._read()
    assert js.calls[0] == f'lrVoice.start("{bubble.voice_id}")'
    assert any("lrVoice.add" in c and "First sentence" in c for c in js.calls)
    assert js.calls[-1] == f'lrVoice.close("{bubble.voice_id}")'
    js.calls.clear()
    bubble._read()  # being read now: the second press stops it
    assert js.calls == ["lrVoice.stop()"]
    assert voice.active


# --- settings -----------------------------------------------------------------------------------------------------


async def test_the_voice_settings_are_saved(user: User, voice_web):
    context, _ = voice_web
    await open_section(user, "speech")
    await user.should_see("Text-to-speech model")

    user.find(marker="speech-read-aloud").click()
    user.find(marker="speech-voice").click()
    user.find(marker="speech-speed").clear().type("1.5")
    await save(user)

    speech = context.settings.modules.speech
    assert speech.read_aloud is True
    assert speech.speed == 1.5
    saved = json.loads(must(context.settings_file).read_text(encoding="utf-8"))
    assert saved["modules"]["speech"]["read_aloud"] is True


async def test_the_pauses_are_saved(user: User, voice_web):
    context, _ = voice_web
    await open_section(user, "speech")
    user.find(marker="speech-pause").clear().type("0.4")
    user.find(marker="speech-paragraph-pause").clear().type("0.9")
    await save(user)
    speech = context.settings.modules.speech
    assert speech.pause == 0.4 and speech.paragraph_pause == 0.9


async def test_the_pitch_is_saved(user: User, voice_web):
    context, _ = voice_web
    await open_section(user, "speech")
    user.find(marker="speech-pitch").clear().type("4.5")
    await save(user)
    assert context.settings.modules.speech.pitch == 4.5


async def test_try_this_voice_says_the_sample_with_the_forms_values(user: User, voice_web):
    await user.open("/")
    asked: list[str] = []

    def answer(match: re.Match[str]) -> str:
        asked.append(match.group(0))
        return ""  # the player's answer: heard, nothing went wrong

    user.javascript_rules[re.compile(r"lrVoice\.sample.*")] = answer
    await open_section(user, "speech")
    user.find(marker="speech-pitch").clear().type("3")
    user.find(marker="speech-try-voice").click()
    await asyncio.sleep(0.3)  # lets the click handler finish

    assert len(asked) == 1
    script = asked[0]
    assert json.dumps(SAMPLE_TEXT) in script
    options = json.loads(script[script.index(", {") + 2 : -1])
    assert options["pitch"] == 3 and options["voice"] == "af_heart" and options["speed"] == 1.0


async def test_a_problem_the_player_reports_is_shown(user: User, voice_web):
    await user.open("/")
    user.javascript_rules[re.compile(r"lrVoice\.sample.*")] = lambda _: "Lemonade could not speak."
    await open_section(user, "speech")
    user.find(marker="speech-try-voice").click()
    await user.should_see("Lemonade could not speak.")


def test_the_voice_list_is_american_and_british_english_with_heart_first_and_as_the_default():
    from citraia.config import SpeechSettings

    voices = list(VOICES)
    assert voices[:2] == ["af_heart", "af_bella"]
    assert SpeechSettings().voice == "af_heart"
    assert all(v[:2] in ("af", "am", "bf", "bm") for v in voices)
    assert len(voices) == 27 and "am_santa" not in voices


async def test_the_apps_name_is_respelled_when_it_reaches_the_voice(user: User, voice_web):
    _, lemonade = voice_web
    await user.open("/")
    await user.http_client.post(
        ROUTE, json={"text": "Hello, I am Citraia."}
    )  # as Try this voice sends it
    assert lemonade.spoken[-1][0] == "Hello, I am Sitray-uh."
