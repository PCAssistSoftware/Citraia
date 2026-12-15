"""Live dictation: the words appear while you are still speaking.

The browser streams the microphone to this app over a WebSocket (``/api/dictate/live``) as raw 16 kHz, 16-bit audio, and
this file passes it on to Lemonade's live transcription (``lemonade/realtime.py``) and passes the words back:

* ``{"type": "ready"}``: Lemonade is listening, start talking;
* ``{"type": "partial", "text": ...}``: a draft of the sentence being spoken (the next draft replaces it);
* ``{"type": "final", "text": ...}``: a finished sentence;
* ``{"type": "error", "message": ...}``: something went wrong, and the stream is over;
* ``{"type": "done"}``: the last sentence has arrived after you pressed stop.

The browser talks to this app, not to Lemonade, so the API key stays on the server and the page needs to reach nothing
but the address it was opened from (an SSH tunnel to this app is enough).

``relay`` is the part with rules, and takes the browser side and the Lemonade side as plain objects so it can be tested
without either.

Python ideas used here:

* ``asyncio.create_task`` and ``asyncio.wait(..., return_when=FIRST_COMPLETED)``: two jobs run side by side (audio
  going one way, words coming back the other) and when either ends, the other is stopped.
* ``contextlib.suppress`` to say "a timeout here is fine" in one line.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Protocol
from urllib.parse import urlsplit

from nicegui import app
from starlette.websockets import WebSocket, WebSocketDisconnect

from citraia.lemonade.client import LemonadeError
from citraia.lemonade.realtime import Draft, Heard, RealtimeSession, Sentence, ServerError, Started
from citraia.modules.speech import SpeechError
from citraia.webui.auth import websocket_logged_in
from citraia.webui.context import get_context

log = logging.getLogger(__name__)

LIVE_ROUTE = "/api/dictate/live"
# 16 kHz, 16-bit, one channel is 32,000 bytes a second; ten minutes is the longest recording the button allows.
MAX_LIVE_BYTES = 600 * 32_000
# After stop, how long to wait for the last sentence before giving up and finishing anyway.
STOP_WAIT_SECONDS = 10.0
QUIET_STOP_WAIT_SECONDS = 0.5


class Listener(Protocol):
    """What ``relay`` needs from the Lemonade side (``RealtimeSession`` is one)."""

    async def send_audio(self, pcm: bytes) -> None: ...
    async def commit(self) -> None: ...
    def events(self) -> Any: ...


def live_message(heard: Heard) -> dict[str, str] | None:
    """The message for the browser about something Lemonade recognised, or ``None`` if there is nothing to show."""
    match heard:
        case Draft(text=text):
            return {"type": "partial", "text": text}
        case Sentence(text=text) if text.strip():
            return {"type": "final", "text": text.strip()}
        case ServerError(message=message):
            return {"type": "error", "message": message}
    return None


async def relay(
    websocket: WebSocket, session: Listener, *, stop_wait: float = STOP_WAIT_SECONDS
) -> None:
    """Pass audio from the browser to ``session`` and its words back, until the browser says stop or either side ends."""
    stopping = asyncio.Event()
    last_sentence = asyncio.Event()
    speaking = False  # a sentence has been started and not yet finished, so a stop has something to wait for

    async def words() -> None:
        nonlocal speaking
        try:
            async for heard in session.events():
                if isinstance(heard, Started | Draft):
                    speaking = True
                elif isinstance(heard, Sentence):
                    speaking = False
                if stopping.is_set() and isinstance(heard, ServerError):
                    continue  # a stop with nothing left to finish can make the server complain; that is not news
                if (message := live_message(heard)) is not None:
                    await websocket.send_json(message)
                if stopping.is_set() and isinstance(heard, Sentence):
                    last_sentence.set()
        finally:
            last_sentence.set()  # nothing more is coming, so a stop need not wait any longer

    async def audio() -> None:
        received = 0
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is not None:
                received += len(data)
                if received > MAX_LIVE_BYTES:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "That recording is too long. Dictate in shorter pieces.",
                        }
                    )
                    return
                await session.send_audio(data)
            elif message.get("text") == "stop":
                stopping.set()
                await session.commit()
                # Mid-sentence, wait for Lemonade to finish it. Otherwise it has already finished everything (a pause
                # ended the last sentence before the stop), and only a moment's grace is needed.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        last_sentence.wait(), stop_wait if speaking else QUIET_STOP_WAIT_SECONDS
                    )
                await websocket.send_json({"type": "done"})
                return

    heard_task = asyncio.create_task(words())
    sent_task = asyncio.create_task(audio())
    done, pending = await asyncio.wait({heard_task, sent_task}, return_when=asyncio.FIRST_COMPLETED)
    if heard_task in done and stopping.is_set() and sent_task in pending:
        await asyncio.wait({sent_task}, timeout=2.0)  # the stop is finishing: let it say "done"
        done = {t for t in (heard_task, sent_task) if t.done()}
        pending = {t for t in (heard_task, sent_task) if not t.done()}
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    if heard_task in done and not stopping.is_set():
        # Lemonade ended the stream on its own: tell the page, or it would wait for words that are never coming.
        with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
            await websocket.send_json(
                {"type": "error", "message": "Lemonade ended the live transcription."}
            )
    for task in done:
        if task.exception() is not None and not isinstance(
            task.exception(), asyncio.CancelledError
        ):
            log.debug("Live dictation ended with %r", task.exception())


def origin_ok(websocket: WebSocket) -> bool:
    """A page on another site must not be able to open this stream with the visitor's cookie: the origin must be ours."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # not a browser page (a script, a test): nothing to forge
    return urlsplit(origin).netloc == websocket.headers.get("host", "")


async def _refuse(websocket: WebSocket, message: str) -> None:
    with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
        await websocket.send_json({"type": "error", "message": message})
        await websocket.close()


def serve_live_dictation() -> None:
    """Add the ``/api/dictate/live`` WebSocket route (called once when the app starts)."""
    from citraia.webui.dictation import (
        speech_module,
    )  # here: dictation.py imports this file's constants

    @app.websocket(LIVE_ROUTE)
    async def live(websocket: WebSocket) -> None:
        await websocket.accept()
        if not origin_ok(websocket) or not websocket_logged_in(websocket):
            await _refuse(websocket, "Your sign-in has ended. Reload the page.")
            return
        speech = speech_module()
        if speech is None or not speech.enabled:
            await _refuse(websocket, "Dictation is switched off (Settings > Modules).")
            return
        settings = get_context().settings.lemonade
        try:
            model = await speech.live_model()
            await speech.ensure_loaded(model)
            session = RealtimeSession(settings.base_url, model, settings.api_key)
            await session.open()
        except (SpeechError, LemonadeError) as error:
            await _refuse(websocket, str(error))
            return
        try:
            await websocket.send_json({"type": "ready", "model": model})
            await relay(websocket, session)
        except Exception:  # a failed dictation must never take the app down
            log.exception("Live dictation failed")
        finally:
            await session.close()
            with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
                await websocket.close()
