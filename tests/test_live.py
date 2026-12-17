"""The live check: does everything Citraia asks of Lemonade still work with the server as it is today?

The other tests use pretend servers, so they pass even when a new Lemonade release changes something. These talk to a
real one. They are skipped unless switched on; the easy way to run them is the script, which finds the server and what
is loaded by itself::

    python scripts/live_check.py

**Nothing is loaded by default**: a test whose model is not already in memory is skipped, so the check can never put a
different model in place of the one being used. With ``--load`` (``CITRAIA_LIVE_LOAD=1``) a downloaded model may be used
for a job that has **no** model of that kind loaded; a loaded model is still never replaced, and pictures are only drawn
by a model that is already loaded.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import struct
import wave
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import numpy as np
import pytest

from citraia.config import LemonadeSettings
from citraia.lemonade import (
    Finished,
    LemonadeClient,
    ReasoningDelta,
    TextDelta,
    ToolCallsRequested,
)
from citraia.lemonade.logstream import stream_logs
from citraia.lemonade.models import Health, ModelInfo
from citraia.lemonade.realtime import RealtimeSession, Sentence, ServerError
from citraia.modules.mcp.connection import McpConnection
from citraia.modules.mcp.importer import lemonade_gateway
from citraia.modules.mcp.repository import McpServerConfig
from citraia.modules.speech import PREFERRED_LIVE_MODELS, PREFERRED_MODELS, preferred

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("CITRAIA_LIVE") != "1", reason="set CITRAIA_LIVE=1 to run"),
]

LOAD = os.environ.get("CITRAIA_LIVE_LOAD") == "1"
SPOKEN = "I would like a slice of lemon cake."


def live_settings() -> LemonadeSettings:
    return LemonadeSettings(
        base_url=os.environ.get("CITRAIA_BASE_URL", "http://localhost:13305/v1/"),
        api_key=os.environ.get("CITRAIA_LIVE_API_KEY", ""),
    )


@dataclass
class Server:
    client: LemonadeClient
    health: Health
    models: list[ModelInfo]

    @property
    def loaded(self) -> set[str]:
        return {model.model_name for model in self.health.all_models_loaded}

    def pick(
        self,
        what: str,
        suits: Callable[[ModelInfo], bool],
        *,
        prefer: tuple[str, ...] = (),
        shares_a_slot: Callable[[ModelInfo], bool] | None = None,
    ) -> str:
        """A model for one job: a loaded one, or (with ``--load``) a downloaded one that would replace nothing."""
        suitable = [model.id for model in self.models if suits(model)]
        for name in suitable:
            if name in self.loaded:
                return name
        occupied = any(m.id in self.loaded and (shares_a_slot or suits)(m) for m in self.models)
        if LOAD and not occupied:
            found = preferred(suitable, prefer)
            if found:
                return found
        pytest.skip(f"no {what} model is loaded" + ("" if LOAD else " (--load can use one)"))

    def chat(self) -> str:
        """The loaded chat model. With ``--load`` and none loaded, only the one named: never just any in the list."""
        chat = [model.id for model in self.models if model.category == "chat"]
        for name in chat:
            if name in self.loaded:
                return name
        wanted = os.environ.get("CITRAIA_MODEL", "")
        if LOAD and wanted in chat:
            return wanted
        pytest.skip(
            "no chat model is loaded"
            + (
                " and no default chat model is downloaded (use --model)"
                if LOAD
                else " (--load can use one)"
            )
        )


@pytest.fixture
async def server() -> AsyncIterator[Server]:
    async with LemonadeClient(live_settings()) as client:
        yield Server(client, await client.health(), await client.list_models())


# --- the server itself ------------------------------------------------------------------------------------------------


async def test_the_server_is_healthy_and_has_a_chat_model(server: Server):
    assert server.health.is_ok
    assert any(m.category == "chat" for m in server.models)


async def test_the_load_and_hardware_figures_are_read(server: Server):
    stats = await server.client.system_stats()
    assert stats.memory_gb is not None
    assert await server.client.system_info()


async def test_lemonades_own_tools_are_listed(server: Server):
    settings = live_settings()
    definition = lemonade_gateway(settings.base_url, settings.api_key)
    config = McpServerConfig(
        id="live",
        name=definition.name,
        transport=definition.transport,
        command="",
        args=(),
        env={},
        url=definition.url,
        headers=definition.headers,
        enabled=True,
        require_approval=True,
        skip_read_only=True,
        disabled_tools=(),
        created_at=None,  # type: ignore[arg-type]
    )
    connection = McpConnection(config, connect_timeout=30)
    connection.start()
    try:
        await connection.wait_settled(40)
        assert connection.status == "connected", connection.error
        assert connection.tools
    finally:
        await connection.stop()


async def test_the_live_log_can_be_followed(server: Server):
    settings = live_settings()
    port = server.health.websocket_port
    assert port, "the health report gives no port for the log stream"
    arrived = asyncio.Event()
    task = asyncio.create_task(
        stream_logs(
            settings.base_url,
            port,
            settings.api_key,
            lambda entries: arrived.set(),
            lambda entry: arrived.set(),
        )
    )
    waiting = asyncio.create_task(arrived.wait())
    try:
        await asyncio.wait({task, waiting}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            task.result()  # raises what went wrong
        assert arrived.is_set(), "nothing arrived on the log stream"
    finally:
        task.cancel()
        waiting.cancel()


# --- the chat model ---------------------------------------------------------------------------------------------------


async def test_a_reply_streams_and_reports_statistics(server: Server):
    events = [
        event
        async for event in server.client.stream_chat(
            [{"role": "user", "content": "Reply with the single word: pong"}],
            server.chat(),
            max_tokens=3000,  # thinking counts towards this, so leave room for it
        )
    ]
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    thought = "".join(e.text for e in events if isinstance(e, ReasoningDelta))
    last = events[-1]
    assert isinstance(last, Finished)
    assert text.strip(), f"no answer text (finish: {last.finish_reason}, thought: {thought[-200:]})"
    assert last.stats.output_tokens > 0
    assert last.stats.input_tokens > 0


async def test_the_model_can_call_a_tool(server: Server):
    tool = {
        "type": "function",
        "function": {
            "name": "get_temperature",
            "description": "The temperature in a town right now.",
            "parameters": {
                "type": "object",
                "properties": {"town": {"type": "string"}},
                "required": ["town"],
            },
        },
    }
    events = [
        event
        async for event in server.client.stream_chat(
            [{"role": "user", "content": "Use the tool to tell me the temperature in Norwich."}],
            server.chat(),
            tools=[tool],
            max_tokens=3000,
        )
    ]
    calls = [c for e in events if isinstance(e, ToolCallsRequested) for c in e.calls]
    assert calls, "the model did not call the tool"
    assert calls[0].name == "get_temperature"
    assert "norwich" in json.loads(calls[0].arguments)["town"].lower()


async def test_tokens_can_be_counted(server: Server):
    if not any(m.id in server.loaded and m.category == "chat" for m in server.models):
        pytest.skip("no chat model is loaded")
    assert await server.client.tokenize("When life gives you Lemonade, put it to work.") > 3


# --- the other models -------------------------------------------------------------------------------------------------


async def test_text_is_turned_into_embeddings(server: Server):
    saved = os.environ.get("CITRAIA_EMBEDDING_MODEL", "")
    model = server.pick("embedding", lambda m: m.category == "embedding", prefer=(saved,))
    first, second = await server.client.embed(["a lemon", "a submarine"], model)
    assert len(first) == len(second) > 100
    assert first != second


async def test_speech_is_made(server: Server):
    model = server.pick("voice", lambda m: m.is_tts, prefer=("kokoro-v1",))
    sound = await server.client.speak(SPOKEN, model)
    assert len(sound) > 2000


def read_wav(data: bytes) -> tuple[np.ndarray, int]:
    """The first channel of a WAV file as 16-bit-range numbers, and its rate.

    Python's ``wave`` module reads whole-number samples only, and the voice model sends decimal (float) ones, so the
    file's labelled pieces ("chunks") are read directly.
    """
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE", "not a WAV file"
    chunks: dict[bytes, bytes] = {}
    at = 12
    while at + 8 <= len(data):
        name, size = data[at : at + 4], int.from_bytes(data[at + 4 : at + 8], "little")
        chunks[name] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2  # chunks start on even positions
    kind, channels, rate = struct.unpack("<HHI", chunks[b"fmt "][:8])
    sound = chunks[b"data"]
    if kind == 3:  # float samples from -1 to 1
        samples = np.frombuffer(sound[: len(sound) // 4 * 4], dtype="<f4") * 32767
    else:
        samples = np.frombuffer(sound[: len(sound) // 2 * 2], dtype="<i2").astype(np.float32)
    return samples[::channels], rate


async def speech_at_16k(server: Server) -> bytes:
    """``SPOKEN`` as 16 kHz, 16-bit, one-channel samples, said by the voice model (what dictation sends)."""
    voice = server.pick("voice", lambda m: m.is_tts, prefer=("kokoro-v1",))
    response = (
        await server.client._http.post(  # the app asks for MP3; the check needs plain samples
            "audio/speech", json={"model": voice, "input": SPOKEN, "response_format": "wav"}
        )
    )
    response.raise_for_status()
    samples, rate = read_wav(response.content)
    wanted = np.arange(0, len(samples), rate / 16_000)
    resampled = np.interp(wanted, np.arange(len(samples)), samples)
    return np.clip(resampled, -32768, 32767).astype("<i2").tobytes()


def as_wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as recording:
        recording.setnchannels(1)
        recording.setsampwidth(2)
        recording.setframerate(16_000)
        recording.writeframes(pcm)
    return out.getvalue()


async def test_a_recording_is_turned_into_text(server: Server):
    model = server.pick("speech-to-text", lambda m: m.is_transcription, prefer=PREFERRED_MODELS)
    text = await server.client.transcribe(as_wav(await speech_at_16k(server)), model, language="en")
    assert "lemon" in text.lower(), text


async def test_live_transcription_hears_speech(server: Server):
    model = server.pick(
        "live speech-to-text",
        lambda m: m.is_realtime,
        prefer=PREFERRED_LIVE_MODELS,
        shares_a_slot=lambda m: m.is_transcription,
    )
    pcm = await speech_at_16k(server)
    if model not in server.loaded:
        await server.client.load_model(model)
    settings = live_settings()
    session = RealtimeSession(settings.base_url, model, settings.api_key)
    await session.open()
    try:
        for start in range(0, len(pcm), 6400):  # 0.2 seconds at a time
            await session.send_audio(pcm[start : start + 6400])
            await asyncio.sleep(0.05)
        await session.commit()
        heard = ""
        async with asyncio.timeout(60):
            async for event in session.events():
                assert not isinstance(event, ServerError), event.message
                if isinstance(event, Sentence):
                    heard += " " + event.text
                    if "lemon" in heard.lower():
                        break
        assert "lemon" in heard.lower(), heard
    finally:
        await session.close()


async def test_a_picture_is_drawn(server: Server):
    drawing = [m.id for m in server.models if m.category == "image" and m.id in server.loaded]
    if not drawing:
        pytest.skip("no image model is loaded (the check never loads one: they are large)")
    picture = await server.client.generate_image(
        "a lemon on a white plate", drawing[0], width=512, height=512
    )
    assert picture.startswith(b"\x89PNG")
