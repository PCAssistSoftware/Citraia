"""Tests for dictation: the Lemonade call, the module, the /api/dictate route, the button and the settings."""

from __future__ import annotations

import json
from typing import Any

import httpx2 as httpx
import pytest
from nicegui import app
from nicegui.testing import User

from citraia.config import LemonadeSettings, Settings
from citraia.lemonade import LemonadeClient
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.models import ModelInfo
from citraia.modules import SpeechModule
from citraia.modules.speech import MAX_AUDIO_BYTES, NO_MODEL, SpeechError, preferred
from citraia.webui.context import set_context
from citraia.webui.dictation import (
    INSECURE_MESSAGE,
    ROUTE,
    DictationButton,
    describe_mic_problem,
    join_dictation,
    serve_dictation,
)
from tests.conftest import must
from tests.test_webui import FakeLemonade, make_context

WAV = b"RIFF....WAVEfmt fake audio"

WHISPER_BASE = ModelInfo(id="Whisper-Base", labels=["transcription"], downloaded=True, size=0.148)
WHISPER_TINY = ModelInfo(id="Whisper-Tiny", labels=["transcription"], downloaded=True, size=0.075)
CHAT = ModelInfo(id="Chat", labels=["chat"], downloaded=True)


# --- the client ---------------------------------------------------------------------------------------------------


def client_with(handler) -> LemonadeClient:
    transport = httpx.MockTransport(handler)
    return LemonadeClient(
        LemonadeSettings(base_url="http://test/v1/"),
        openai_client=object(),
        http_client=httpx.AsyncClient(base_url="http://test/v1/", transport=transport),
    )


async def test_the_client_posts_the_recording_as_a_form_and_returns_the_text():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": " Hello there. "})

    text = await client_with(handler).transcribe(WAV, "Whisper-Base", language="en")

    assert text == " Hello there. "
    request = seen[0]
    assert request.url.path == "/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'name="model"' in body and b"Whisper-Base" in body
    assert b'name="language"' in body and b"en" in body
    assert b'filename="dictation.wav"' in body and WAV in body


async def test_the_client_sends_no_language_when_none_is_given():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "ok"})

    await client_with(handler).transcribe(WAV, "Whisper-Base")

    assert b'name="language"' not in seen[0].content


async def test_a_server_refusal_becomes_a_readable_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "only WAV is accepted"}})

    with pytest.raises(LemonadeError, match="Whisper-Base"):
        await client_with(handler).transcribe(WAV, "Whisper-Base")


async def test_an_unreachable_server_becomes_a_readable_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LemonadeError, match="Could not reach Lemonade"):
        await client_with(handler).transcribe(WAV, "Whisper-Base")


async def test_an_answer_without_text_is_an_error_not_silence():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json")

    with pytest.raises(LemonadeError, match="did not contain any text"):
        await client_with(handler).transcribe(WAV, "Whisper-Base")


def test_models_labelled_transcription_are_recognised():
    assert WHISPER_BASE.is_transcription
    assert not CHAT.is_transcription


# --- the module ---------------------------------------------------------------------------------------------------


class FakeSpeechClient:
    def __init__(self, models: list[ModelInfo], text: str = " hello world ") -> None:
        self.models = models
        self.text = text
        self.calls: list[tuple[bytes, str, str]] = []
        self.error: Exception | None = None

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return self.models

    async def transcribe(self, wav: bytes, model: str, *, language: str = "") -> str:
        self.calls.append((wav, model, language))
        if self.error:
            raise self.error
        return self.text


def module_with(client: FakeSpeechClient, settings: Settings | None = None) -> SpeechModule:
    return SpeechModule(settings or Settings(), client)


def test_whisper_small_comes_first_then_moonshine_then_the_smaller_whisper_models():
    names = ["Whisper-Base", "Moonshine-Small-Streaming", "Whisper-Small", "Whisper-Tiny"]
    assert preferred(names) == "Whisper-Small"
    assert preferred(["Whisper-Base", "Moonshine-Small-Streaming"]) == "Moonshine-Small-Streaming"
    assert preferred(["Whisper-Base", "Moonshine-Medium-Streaming"]) == "Whisper-Base"


def test_the_smaller_good_model_is_preferred_and_unknown_ones_come_last():
    assert preferred(["Whisper-Large-v3", "Whisper-Base", "Whisper-Tiny"]) == "Whisper-Base"
    assert preferred(["Some-Other-ASR", "Whisper-Tiny"]) == "Whisper-Tiny"
    assert preferred(["Some-Other-ASR"]) == "Some-Other-ASR"
    assert preferred([]) is None


async def test_the_module_picks_a_downloaded_speech_model_and_trims_the_text():
    client = FakeSpeechClient([CHAT, WHISPER_TINY, WHISPER_BASE])

    text = await module_with(client).transcribe(WAV)

    assert text == "hello world"
    assert client.calls == [(WAV, "Whisper-Base", "")]


async def test_the_chosen_model_and_language_are_used():
    settings = Settings()
    settings.modules.speech.model = "Whisper-Tiny"
    settings.modules.speech.language = " en "
    client = FakeSpeechClient([WHISPER_BASE])

    await module_with(client, settings).transcribe(WAV)

    assert client.calls == [(WAV, "Whisper-Tiny", "en")]


async def test_no_speech_model_gives_a_clear_message():
    with pytest.raises(SpeechError) as raised:
        await module_with(FakeSpeechClient([CHAT])).transcribe(WAV)
    assert str(raised.value) == NO_MODEL


async def test_an_empty_or_huge_recording_is_refused_before_asking_lemonade():
    client = FakeSpeechClient([WHISPER_BASE])
    module = module_with(client)
    with pytest.raises(SpeechError, match="Nothing was recorded"):
        await module.transcribe(b"")
    with pytest.raises(SpeechError, match="too long"):
        await module.transcribe(b"x" * (MAX_AUDIO_BYTES + 1))
    assert client.calls == []


async def test_a_lemonade_failure_reaches_the_person_as_a_speech_error():
    client = FakeSpeechClient([WHISPER_BASE])
    client.error = LemonadeError("server said no")
    with pytest.raises(SpeechError, match="server said no"):
        await module_with(client).transcribe(WAV)


def test_the_module_has_no_tools_and_is_on_by_default():
    module = module_with(FakeSpeechClient([]))
    assert module.get_tools() == []
    assert module.enabled


# --- small helpers ------------------------------------------------------------------------------------------------


def test_dictated_words_join_what_is_already_typed():
    assert join_dictation("", "Hello") == "Hello"
    assert join_dictation("Hello", "there") == "Hello there"
    assert join_dictation("Hello ", "there") == "Hello there"
    assert join_dictation("Line one\n", "line two") == "Line one\nline two"
    assert join_dictation("Hello", "   ") == "Hello"


def test_every_problem_code_has_a_sentence():
    assert describe_mic_problem("insecure") == INSECURE_MESSAGE
    assert "unsafely-treat-insecure-origin-as-secure" in INSECURE_MESSAGE
    assert "microphone" in describe_mic_problem("denied")
    assert describe_mic_problem("server", "Lemonade said no") == "Lemonade said no"
    assert describe_mic_problem("nonsense") == "Dictation failed."


# --- the button ---------------------------------------------------------------------------------------------------


class Script:
    """Answers the button's two JavaScript calls (start, then stop) in turn."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    async def __call__(self, code: str, *, timeout: float = 1.0) -> Any:
        self.calls.append(code)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Notices:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, message: str, **_: Any) -> None:
        self.messages.append(message)


async def test_the_button_records_then_hands_over_the_words(user: User):
    words: list[str] = []
    notices = Notices()
    script = Script({"ok": True}, {"text": "buy milk"})
    holder: dict[str, DictationButton] = {}

    from nicegui import ui

    @ui.page("/mic-test")
    def page() -> None:
        holder["b"] = DictationButton(words.append, run_js=script, notify=notices)

    await user.open("/mic-test")
    button = holder["b"]
    await button.clicked()
    assert button.recording and not button.working
    await button.clicked()
    assert not button.recording and not button.working
    assert words == ["buy milk"]
    assert script.calls == [
        "return await window.lrMic.start();",
        "return await window.lrMic.stop();",
    ]
    assert notices.messages == []


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([{"error": "insecure"}], INSECURE_MESSAGE),
        ([{"error": "denied"}], describe_mic_problem("denied")),
        ([TimeoutError()], describe_mic_problem("failed")),
    ],
)
async def test_a_microphone_that_cannot_start_explains_why(
    user: User, answers: list[Any], expected: str
):
    notices = Notices()
    holder: dict[str, DictationButton] = {}

    from nicegui import ui

    @ui.page("/mic-test-start")
    def page() -> None:
        holder["b"] = DictationButton(lambda text: None, run_js=Script(*answers), notify=notices)

    await user.open("/mic-test-start")
    await holder["b"].clicked()

    assert not holder["b"].recording
    assert notices.messages == [expected]


async def test_a_failed_or_silent_dictation_is_reported_and_adds_nothing(user: User):
    words: list[str] = []
    notices = Notices()
    holder: dict[str, DictationButton] = {}
    script = Script(
        {"ok": True},
        {"error": "server", "message": "no model"},
        {"ok": True},
        {"text": "  "},
        {"ok": True},
        {"error": "short"},
    )

    from nicegui import ui

    @ui.page("/mic-test-fail")
    def page() -> None:
        holder["b"] = DictationButton(words.append, run_js=script, notify=notices)

    await user.open("/mic-test-fail")
    button = holder["b"]
    for _ in range(3):
        await button.clicked()
        await button.clicked()

    assert words == []
    assert notices.messages == ["no model", "Nothing was heard.", describe_mic_problem("short")]
    assert not button.recording and not button.working


# --- the page and the route ---------------------------------------------------------------------------------------


class SpeechLemonade(FakeLemonade):
    def __init__(self) -> None:
        super().__init__()
        self.transcribed: list[tuple[bytes, str, str]] = []

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return [*await super().list_models(downloaded_only=downloaded_only), WHISPER_BASE]

    async def transcribe(self, wav: bytes, model: str, *, language: str = "") -> str:
        self.transcribed.append((wav, model, language))
        return " dictated words "


@pytest.fixture
def speech_web(tmp_path, user: User):
    lemonade = SpeechLemonade()
    context = make_context(tmp_path, lemonade)
    module = next(m for m in must(context.modules).modules if isinstance(m, SpeechModule))
    module._client = (
        lemonade  # the shared test registry was built with a client that knows no speech models
    )
    set_context(context)
    from citraia.webui.page import register_pages

    serve_dictation()
    register_pages()
    yield context, lemonade
    set_context(None)
    app.routes[:] = [r for r in app.routes if getattr(r, "path", "") != ROUTE]


async def test_the_page_has_a_microphone_button(user: User, speech_web):
    await user.open("/")
    await user.should_see(marker="mic")


async def test_switching_the_speech_module_off_hides_the_button(user: User, speech_web):
    context, _ = speech_web
    context.settings.modules.enabled["speech"] = False
    await user.open("/")
    await user.should_not_see(marker="mic")


async def test_the_route_turns_a_recording_into_text(user: User, speech_web):
    _, lemonade = speech_web
    await user.open("/")

    response = await user.http_client.post(
        ROUTE, content=WAV, headers={"Content-Type": "audio/wav"}
    )

    assert response.status_code == 200
    assert response.json() == {"text": "dictated words"}
    assert lemonade.transcribed == [(WAV, "Whisper-Base", "")]


async def test_the_route_reports_an_empty_recording_in_words(user: User, speech_web):
    await user.open("/")

    response = await user.http_client.post(ROUTE, content=b"")

    assert response.status_code == 422
    assert "Nothing was recorded" in response.json()["error"]


async def test_the_route_refuses_when_the_module_is_off(user: User, speech_web):
    context, lemonade = speech_web
    context.settings.modules.enabled["speech"] = False
    await user.open("/")

    response = await user.http_client.post(ROUTE, content=WAV)

    assert response.status_code == 409
    assert lemonade.transcribed == []


async def test_the_route_refuses_a_recording_that_announces_itself_as_too_large(
    user: User, speech_web
):
    _, lemonade = speech_web
    await user.open("/")

    response = await user.http_client.post(
        ROUTE, content=WAV, headers={"Content-Length": str(MAX_AUDIO_BYTES + 1)}
    )

    assert response.status_code in (400, 413)  # the server may stop it before the route sees it
    assert lemonade.transcribed == []


# --- settings -----------------------------------------------------------------------------------------------------


async def test_the_speech_settings_are_saved(user: User, speech_web):
    context, _ = speech_web
    await user.open("/")
    user.find(marker="settings").click()
    await user.should_see("Speech")
    user.find(marker="nav-speech").click()
    await user.should_see("Speech-to-text model")

    user.find(marker="speech-language").type("en")
    user.find(marker="settings-save").click()
    await user.should_not_see("Speech-to-text model")

    assert context.settings.modules.speech.language == "en"
    saved = json.loads(must(context.settings_file).read_text(encoding="utf-8"))
    assert saved["modules"]["speech"]["language"] == "en"


async def test_the_page_hears_when_the_microphone_goes_on_and_off(user: User):
    heard: list[bool] = []
    script = Script({"ok": True}, {"text": "hello"})
    holder: dict[str, DictationButton] = {}

    from nicegui import ui

    @ui.page("/mic-callback-test")
    def page() -> None:
        holder["b"] = DictationButton(
            lambda text: None, run_js=script, notify=Notices(), on_recording=heard.append
        )

    await user.open("/mic-callback-test")
    button = holder["b"]
    await button.clicked()
    await button.clicked()
    assert heard == [True, False]
    button.cancel()  # nothing is recording: no extra call
    assert heard == [True, False]
