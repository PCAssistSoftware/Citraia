"""Tests for live dictation: the Lemonade stream, the relay between browser and Lemonade, and the button's live mode."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from nicegui import app, ui
from nicegui.testing import User

from citraia.config import Settings
from citraia.lemonade.client import LemonadeError
from citraia.lemonade.models import Health, LoadedModel, ModelInfo
from citraia.lemonade.realtime import (
    COMPLETED,
    DELTA,
    Draft,
    RealtimeSession,
    Sentence,
    ServerError,
    Started,
    parse_event,
    realtime_url,
)
from citraia.modules.speech import (
    NO_LIVE_MODEL,
    PREFERRED_LIVE_MODELS,
    SpeechError,
    SpeechModule,
    preferred,
)
from citraia.webui import auth
from citraia.webui.dictation import DictationButton
from citraia.webui.live_dictation import (
    MAX_LIVE_BYTES,
    live_message,
    origin_ok,
    relay,
)
from tests.conftest import must, open_section
from tests.test_speech import FakeLemonade, Notices, Script, make_context  # noqa: F401

# --- the address and the messages ---------------------------------------------------------------------------------


def test_the_live_address_uses_the_main_port_and_the_matching_scheme():
    assert realtime_url("http://ubuntu:13305/api/v1/", "Whisper-Base") == (
        "ws://ubuntu:13305/v1/realtime?model=Whisper-Base"
    )
    assert (
        realtime_url("https://lemon.example/v1/", "M") == "wss://lemon.example/v1/realtime?model=M"
    )
    assert realtime_url("http://[::1]:13305/v1/", "M") == "ws://[::1]:13305/v1/realtime?model=M"


def test_the_key_and_odd_model_names_are_encoded():
    url = realtime_url("http://h:1/v1/", "a b/c", "k&y=1")
    assert url == "ws://h:1/v1/realtime?model=a%20b%2Fc&api_key=k%26y%3D1"


def message(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind, **fields})


def test_a_draft_is_the_whole_text_so_far_on_one_line():
    heard = parse_event(message(DELTA, delta=" Hello there.\n This is\n"))
    assert heard == Draft("Hello there. This is")


def test_a_finished_sentence_is_tidied_too():
    assert parse_event(message(COMPLETED, transcript=" Hello.\n Bye.\n")) == Sentence("Hello. Bye.")


def test_speech_starting_errors_and_unknown_messages():
    assert parse_event(message("input_audio_buffer.speech_started")) == Started()
    assert parse_event(message("error", error={"message": "No model loaded"})) == ServerError(
        "No model loaded"
    )
    assert parse_event(message("error", error="plain text")) == ServerError("plain text")
    assert parse_event(message("session.created")) is None
    assert parse_event(message(DELTA, delta="")) is None
    assert parse_event("not json") is None
    assert parse_event("[1, 2]") is None


def test_only_words_and_errors_go_to_the_browser():
    assert live_message(Draft("so far")) == {"type": "partial", "text": "so far"}
    assert live_message(Sentence(" done ")) == {"type": "final", "text": "done"}
    assert live_message(Sentence("  ")) is None
    assert live_message(Started()) is None
    assert live_message(ServerError("bad")) == {"type": "error", "message": "bad"}


def test_models_that_can_work_live_are_recognised():
    assert ModelInfo(id="W", labels=["transcription", "realtime-transcription"]).is_realtime
    assert not ModelInfo(id="W", labels=["transcription"]).is_realtime


# --- the stream to Lemonade ---------------------------------------------------------------------------------------


async def test_a_session_sends_audio_and_commit_and_reads_the_words():
    received: list[dict[str, Any]] = []

    async def handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        received.append({"query": dict(request.query)})
        async for msg in ws:
            data = json.loads(msg.data)
            received.append(data)
            if data["type"] == "input_audio_buffer.commit":
                await ws.send_str(message(DELTA, delta=" Hi\n"))
                await ws.send_str(message(COMPLETED, transcript=" Hi there\n"))
                await ws.close()
        return ws

    web_app = web.Application()
    web_app.router.add_get("/v1/realtime", handler)
    async with TestServer(web_app) as server:
        session = RealtimeSession(
            f"http://127.0.0.1:{server.port}/api/v1/", "Whisper-Base", "secret"
        )
        await session.open()
        await session.send_audio(b"\x01\x02\x03\x04")
        await session.commit()
        heard = [event async for event in session.events()]
        await session.close()

    assert heard == [Draft("Hi"), Sentence("Hi there")]
    assert received[0]["query"] == {"model": "Whisper-Base", "api_key": "secret"}
    assert received[1]["type"] == "session.update"
    assert received[1]["session"]["model"] == "Whisper-Base"
    assert received[2] == {
        "type": "input_audio_buffer.append",
        "audio": base64.b64encode(b"\x01\x02\x03\x04").decode(),
    }
    assert received[3] == {"type": "input_audio_buffer.commit"}


async def test_a_session_that_cannot_connect_raises_a_readable_error():
    session = RealtimeSession("http://127.0.0.1:1/v1/", "Whisper-Base")
    with pytest.raises(LemonadeError, match="Could not start live transcription"):
        await session.open()


# --- the relay ----------------------------------------------------------------------------------------------------


class FakeBrowser:
    """The browser's end of the connection: what it sends is queued, what the app sends back is recorded."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []

    async def receive(self) -> dict[str, Any]:
        return await self.incoming.get()

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)

    def push_audio(self, data: bytes) -> None:
        self.incoming.put_nowait({"type": "websocket.receive", "bytes": data})

    def push_stop(self) -> None:
        self.incoming.put_nowait({"type": "websocket.receive", "text": "stop"})

    def disconnect(self) -> None:
        self.incoming.put_nowait({"type": "websocket.disconnect"})


class FakeListener:
    """Lemonade's end: records the audio, and says what it hears when a test tells it to."""

    def __init__(self) -> None:
        self.audio: list[bytes] = []
        self.commits = 0
        self.heard: asyncio.Queue[Any] = asyncio.Queue()
        self.on_commit: list[Any] = []

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)

    async def commit(self) -> None:
        self.commits += 1
        for event in self.on_commit:
            self.heard.put_nowait(event)

    async def events(self) -> AsyncIterator[Any]:
        while True:
            event = await self.heard.get()
            if event is None:
                return
            yield event


async def run_relay(browser: FakeBrowser, listener: FakeListener, **options: Any) -> None:
    await asyncio.wait_for(relay(browser, listener, **options), 5)  # type: ignore[arg-type]


async def test_audio_goes_to_lemonade_and_words_come_back_until_stop():
    browser, listener = FakeBrowser(), FakeListener()
    listener.on_commit = [Sentence("the end")]
    task = asyncio.create_task(run_relay(browser, listener))
    browser.push_audio(b"aa")
    listener.heard.put_nowait(Started())
    listener.heard.put_nowait(Draft("hel"))
    listener.heard.put_nowait(Draft("hello"))
    await asyncio.sleep(0.05)
    browser.push_audio(b"bb")
    browser.push_stop()
    await task

    assert listener.audio == [b"aa", b"bb"]
    assert listener.commits == 1
    assert browser.sent == [
        {"type": "partial", "text": "hel"},
        {"type": "partial", "text": "hello"},
        {"type": "final", "text": "the end"},
        {"type": "done"},
    ]


async def test_a_stop_after_a_pause_does_not_wait_for_a_sentence_that_is_not_coming():
    browser, listener = FakeBrowser(), FakeListener()
    listener.heard.put_nowait(Started())
    listener.heard.put_nowait(Sentence("all said"))
    task = asyncio.create_task(
        run_relay(browser, listener, stop_wait=30.0)  # a long wait would fail the 5 s limit
    )
    await asyncio.sleep(0.05)
    browser.push_stop()
    await task

    assert browser.sent[-1] == {"type": "done"}
    assert {"type": "final", "text": "all said"} in browser.sent


async def test_errors_after_a_stop_are_not_passed_on():
    browser, listener = FakeBrowser(), FakeListener()
    listener.on_commit = [ServerError("nothing to commit"), Sentence("")]
    task = asyncio.create_task(run_relay(browser, listener))
    await asyncio.sleep(0.01)
    browser.push_stop()
    await task

    assert browser.sent == [{"type": "done"}]


async def test_an_error_from_lemonade_before_a_stop_reaches_the_browser():
    browser, listener = FakeBrowser(), FakeListener()
    task = asyncio.create_task(run_relay(browser, listener))
    listener.heard.put_nowait(ServerError("No model loaded: X"))
    await asyncio.sleep(0.05)
    browser.disconnect()
    await task

    assert browser.sent == [{"type": "error", "message": "No model loaded: X"}]


async def test_lemonade_ending_the_stream_is_reported():
    browser, listener = FakeBrowser(), FakeListener()
    listener.heard.put_nowait(None)  # the connection to Lemonade ends
    await run_relay(browser, listener)

    assert browser.sent == [{"type": "error", "message": "Lemonade ended the live transcription."}]


async def test_a_recording_that_is_too_long_is_stopped():
    browser, listener = FakeBrowser(), FakeListener()
    task = asyncio.create_task(run_relay(browser, listener))
    browser.push_audio(b"x" * (MAX_LIVE_BYTES + 1))
    await task

    assert listener.audio == []
    assert "too long" in browser.sent[-1]["message"]


# --- who may connect ----------------------------------------------------------------------------------------------


def fake_socket(headers: dict[str, str], session: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(headers=headers, session=session or {})


def test_a_page_on_another_site_cannot_open_the_stream():
    assert origin_ok(fake_socket({"host": "ubuntu:8080", "origin": "http://ubuntu:8080"}))
    assert not origin_ok(fake_socket({"host": "ubuntu:8080", "origin": "http://evil.example"}))
    assert origin_ok(fake_socket({"host": "ubuntu:8080"}))  # no origin: not a browser page


def test_with_no_password_everyone_may_connect_and_with_one_only_the_signed_in(monkeypatch):
    socket = fake_socket({}, {"id": "abc"})
    monkeypatch.setattr(
        auth, "_login_installed", False
    )  # other tests may have installed a login in this process
    assert auth.websocket_logged_in(socket)

    monkeypatch.setattr(auth, "_login_installed", True)
    monkeypatch.setattr(app.storage, "_users", {"abc": {auth.SESSION_KEY: True}, "def": {}})
    assert auth.websocket_logged_in(socket)
    assert not auth.websocket_logged_in(fake_socket({}, {"id": "def"}))
    assert not auth.websocket_logged_in(fake_socket({}, {"id": "unknown"}))
    assert not auth.websocket_logged_in(fake_socket({}, {}))


# --- choosing and loading the model -------------------------------------------------------------------------------


def live_models(*names: str) -> list[ModelInfo]:
    return [
        ModelInfo(id=n, labels=["transcription", "realtime-transcription"], downloaded=True)
        for n in names
    ]


class FakeServer:
    def __init__(self, models: list[ModelInfo], loaded: list[str]) -> None:
        self.models = models
        self.loaded = loaded
        self.loads: list[str] = []
        self.fail = False

    async def list_models(self, *, downloaded_only: bool = True) -> list[ModelInfo]:
        return self.models

    async def health(self) -> Health:
        return Health(
            status="ok", all_models_loaded=[LoadedModel(model_name=n) for n in self.loaded]
        )

    async def load_model(self, name: str) -> None:
        if self.fail:
            raise LemonadeError("Could not load it")
        self.loads.append(name)


def test_the_live_order_is_whisper_small_then_moonshine_then_the_rest():
    names = ["Whisper-Base", "Moonshine-Small-Streaming", "Whisper-Small", "Whisper-Tiny"]
    assert preferred(names, PREFERRED_LIVE_MODELS) == "Whisper-Small"
    assert preferred(names[:2] + names[3:], PREFERRED_LIVE_MODELS) == "Moonshine-Small-Streaming"
    assert preferred(["Whisper-Tiny", "Whisper-Base"], PREFERRED_LIVE_MODELS) == "Whisper-Base"


async def test_the_live_model_is_the_chosen_one_or_the_best_live_capable_one():
    server = FakeServer(
        [
            *live_models("Whisper-Base"),
            ModelInfo(id="Plain", labels=["transcription"], downloaded=True),
        ],
        [],
    )
    module = SpeechModule(Settings(), server)
    assert await module.live_model() == "Whisper-Base"

    settings = Settings()
    settings.modules.speech.live_model = "Mine"
    assert await SpeechModule(settings, server).live_model() == "Mine"


async def test_no_live_capable_model_gives_a_clear_message():
    server = FakeServer([ModelInfo(id="Plain", labels=["transcription"], downloaded=True)], [])
    with pytest.raises(SpeechError) as raised:
        await SpeechModule(Settings(), server).live_model()
    assert str(raised.value) == NO_LIVE_MODEL


async def test_the_model_is_loaded_only_when_it_is_not_already():
    server = FakeServer(live_models("A", "B"), loaded=["A"])
    module = SpeechModule(Settings(), server)

    await module.ensure_loaded("A")
    assert server.loads == []
    await module.ensure_loaded("B")
    assert server.loads == ["B"]


async def test_a_model_that_cannot_be_loaded_is_a_speech_error():
    server = FakeServer(live_models("A"), loaded=[])
    server.fail = True
    with pytest.raises(SpeechError, match="Could not load it"):
        await SpeechModule(Settings(), server).ensure_loaded("A")


# --- the button in live mode --------------------------------------------------------------------------------------


class Box:
    """Stands in for the message box."""

    def __init__(self, text: str = "") -> None:
        self.text = text

    def get(self) -> str:
        return self.text

    def set(self, text: str) -> None:
        self.text = text


def event(**args: Any) -> Any:
    return SimpleNamespace(args=args)


async def test_live_words_replace_drafts_and_keep_what_was_already_typed(user: User):
    box, notices = Box("Dear Sam,"), Notices()
    script = Script({"ok": True}, {"ok": True})
    holder: dict[str, DictationButton] = {}

    @ui.page("/live-test")
    def page() -> None:
        holder["b"] = DictationButton(
            lambda text: None,
            get_text=box.get,
            set_text=box.set,
            live=lambda: True,
            run_js=script,
            notify=notices,
        )

    await user.open("/live-test")
    button = holder["b"]
    await button.clicked()
    assert button.recording
    assert script.calls == ["return await window.lrMic.startLive();"]

    button._live_event(event(type="partial", text="please"))
    assert box.text == "Dear Sam, please"
    button._live_event(event(type="partial", text="please send the"))
    assert box.text == "Dear Sam, please send the"
    button._live_event(event(type="final", text="Please send the report."))
    assert box.text == "Dear Sam, Please send the report."
    button._live_event(event(type="partial", text="Thanks"))
    assert box.text == "Dear Sam, Please send the report. Thanks"
    button._live_event(event(type="final", text="Thanks."))

    await button.clicked()
    assert script.calls[-1] == "return await window.lrMic.stopLive();"
    assert not button.recording and not button.working
    assert box.text == "Dear Sam, Please send the report. Thanks."
    assert notices.messages == []


async def test_live_dictation_that_hears_nothing_says_so(user: User):
    box, notices = Box(), Notices()
    script = Script({"ok": True}, {"ok": True})
    holder: dict[str, DictationButton] = {}

    @ui.page("/live-test-silent")
    def page() -> None:
        holder["b"] = DictationButton(
            lambda text: None,
            get_text=box.get,
            set_text=box.set,
            live=lambda: True,
            run_js=script,
            notify=notices,
        )

    await user.open("/live-test-silent")
    await holder["b"].clicked()
    await holder["b"].clicked()

    assert box.text == ""
    assert notices.messages == ["Nothing was heard."]


async def test_an_error_during_live_dictation_ends_it_and_is_reported(user: User):
    box, notices = Box("kept"), Notices()
    holder: dict[str, DictationButton] = {}

    @ui.page("/live-test-error")
    def page() -> None:
        holder["b"] = DictationButton(
            lambda text: None,
            get_text=box.get,
            set_text=box.set,
            live=lambda: True,
            run_js=Script({"ok": True}),
            notify=notices,
        )

    await user.open("/live-test-error")
    button = holder["b"]
    await button.clicked()
    button._live_event(event(type="error", message="No model loaded: X"))

    assert not button.recording and not button.working
    assert notices.messages == ["No model loaded: X"]
    assert box.text == "kept"
    button._live_event(
        event(type="partial", text="late")
    )  # a straggler after the end changes nothing
    assert box.text == "kept"


async def test_a_live_stream_that_will_not_open_explains_why(user: User):
    notices = Notices()
    holder: dict[str, DictationButton] = {}

    @ui.page("/live-test-refused")
    def page() -> None:
        holder["b"] = DictationButton(
            lambda text: None,
            live=lambda: True,
            run_js=Script({"error": "server", "message": "Lemonade has no model."}),
            notify=notices,
        )

    await user.open("/live-test-refused")
    await holder["b"].clicked()

    assert not holder["b"].recording
    assert notices.messages == ["Lemonade has no model."]


async def test_the_live_button_uses_the_ordinary_recorder_when_live_is_off(user: User):
    script = Script({"ok": True}, {"text": "hello"})
    words: list[str] = []
    holder: dict[str, DictationButton] = {}

    @ui.page("/live-test-off")
    def page() -> None:
        holder["b"] = DictationButton(
            words.append, live=lambda: False, run_js=script, notify=Notices()
        )

    await user.open("/live-test-off")
    await holder["b"].clicked()
    await holder["b"].clicked()

    assert words == ["hello"]
    assert script.calls[0] == "return await window.lrMic.start();"


# --- settings -----------------------------------------------------------------------------------------------------


@pytest.fixture
def web_for_settings(tmp_path, user: User):
    from citraia.webui.context import set_context
    from citraia.webui.page import register_pages

    context = make_context(tmp_path, FakeLemonade())
    set_context(context)
    register_pages()
    yield context
    set_context(None)


async def test_the_live_dictation_switch_is_saved(user: User, web_for_settings):
    context = web_for_settings
    assert not context.settings.modules.speech.live
    await user.open("/")
    await open_section(user, "speech")
    await user.should_see("Live dictation model")

    user.find(marker="speech-live").click()
    user.find(marker="settings-save").click()
    await user.should_not_see("Live dictation model")

    assert context.settings.modules.speech.live is True
    saved = json.loads(must(context.settings_file).read_text(encoding="utf-8"))
    assert saved["modules"]["speech"]["live"] is True
