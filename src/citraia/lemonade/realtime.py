"""Lemonade's live transcription: audio goes in as it is spoken, text comes back as it is recognised.

Lemonade documents ``WS /v1/realtime`` (the same shape as OpenAI's realtime transcription). After connecting you name
the model in the address, then send the microphone as small chunks of 16 kHz, 16-bit, one-channel audio, each wrapped in
a JSON message (``input_audio_buffer.append``, the audio as base64). The server finds the pauses itself and answers with
two kinds of message:

* ``conversation.item.input_audio_transcription.delta``: a *draft* of everything said since the last pause (each draft
  holds the whole of it so far, so the next draft replaces this one);
* ``conversation.item.input_audio_transcription.completed``: the finished sentence, which stays.

``input_audio_buffer.commit`` makes the server finish whatever it holds without waiting for a pause, which is what the
end of a dictation needs.

This file only knows that conversation. Which model to use and what to do with the words belong to the callers.

Python ideas used here:

* ``aiohttp``'s WebSocket client, as in ``logstream.py``.
* An ``async for`` loop over a connection, with ``match`` on the kind of message that arrived.
* A frozen dataclass for each kind of thing the server can tell us, so the caller can ``isinstance`` on it.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import aiohttp

from citraia.lemonade.client import LemonadeError

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 10.0
DELTA = "conversation.item.input_audio_transcription.delta"
COMPLETED = "conversation.item.input_audio_transcription.completed"


@dataclass(frozen=True, slots=True)
class Draft:
    """The sentence so far; the next draft replaces it."""

    text: str


@dataclass(frozen=True, slots=True)
class Sentence:
    """A finished sentence."""

    text: str


@dataclass(frozen=True, slots=True)
class Started:
    """Lemonade heard speech begin (it will finish the sentence at the next pause, or when told to)."""


@dataclass(frozen=True, slots=True)
class ServerError:
    message: str


type Heard = Draft | Sentence | Started | ServerError


def realtime_url(base_url: str, model: str, api_key: str = "") -> str:
    """``ws://host:port/v1/realtime?model=...`` for a Lemonade whose API is at ``base_url`` (``wss`` if that is https).

    Lemonade serves this on its main port, at ``/v1/realtime``, whichever prefix the REST address uses. The key, if there
    is one, goes in the address because a browser-style WebSocket cannot send headers (Lemonade documents ``api_key``).
    """
    parts = urlsplit(base_url)
    scheme = "wss" if parts.scheme == "https" else "ws"
    host = parts.hostname or "localhost"
    if ":" in host:  # an IPv6 literal needs brackets in a URL
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    url = f"{scheme}://{host}{port}/v1/realtime?model={quote(model, safe='')}"
    return url + f"&api_key={quote(api_key, safe='')}" if api_key else url


def tidy(words: object) -> str:
    """The text on one line: Lemonade puts a line break between the pieces it recognised, and drafts are cumulative."""
    return " ".join(str(words).split())


def parse_event(text: str) -> Heard | None:
    """What a message from the server means, or ``None`` for the many kinds this app has no use for."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == DELTA:
        words = data.get("delta") or data.get("transcript") or data.get("text")
        return Draft(tidy(words)) if words else None
    if kind == COMPLETED:
        words = data.get("transcript") or data.get("text") or ""
        return Sentence(tidy(words))
    if kind == "input_audio_buffer.speech_started":
        return Started()
    if kind == "error":
        error = data.get("error")
        message = error.get("message") if isinstance(error, dict) else error or data.get("message")
        return ServerError(str(message or "Lemonade reported an error."))
    return None


class RealtimeSession:
    """One live transcription: ``open()``, feed it with ``send_audio``, read ``events()``, then ``close()``."""

    def __init__(self, base_url: str, model: str, api_key: str = "") -> None:
        self._url = realtime_url(base_url, model, api_key)
        self._model = model
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

    async def open(self) -> None:
        timeout = aiohttp.ClientTimeout(total=None, connect=CONNECT_TIMEOUT_SECONDS)
        self._session = aiohttp.ClientSession(timeout=timeout)
        try:
            self._ws = await self._session.ws_connect(self._url, max_msg_size=0)
            await self._ws.send_json({"type": "session.update", "session": {"model": self._model}})
        except (aiohttp.ClientError, TimeoutError, OSError) as error:
            await self.close()
            raise LemonadeError(
                f"Could not start live transcription with '{self._model}': {type(error).__name__}: {error}"
            ) from error

    async def send_audio(self, pcm: bytes) -> None:
        """Give the server some more audio: 16 kHz, 16-bit little-endian, one channel."""
        if self._ws is not None and not self._ws.closed:
            await self._ws.send_json(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm).decode("ascii"),
                }
            )

    async def commit(self) -> None:
        """Finish the sentence being spoken now instead of waiting for a pause."""
        if self._ws is not None and not self._ws.closed:
            await self._ws.send_json({"type": "input_audio_buffer.commit"})

    async def events(self) -> AsyncIterator[Heard]:
        """Everything the server recognises, until the connection ends."""
        if self._ws is None:
            return
        async for message in self._ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                heard = parse_event(message.data)
                if heard is not None:
                    yield heard
            elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                return

    async def close(self) -> None:
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._ws = None
        self._session = None
