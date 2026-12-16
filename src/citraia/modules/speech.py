"""Speech: dictation (what you say becomes text) and reading answers aloud (text becomes sound).

The microphone button in the chat records in the browser, sends the recording to the app (``webui/dictation.py``), and
the app hands it to this module, which asks a speech-to-text model on Lemonade (usually Whisper) for the words. The
recording goes no further than your own Lemonade Server, so nothing leaves your network.

Reading aloud goes the other way: the page (``webui/voice_out.py``) sends sentences to the app, and this module asks a
text-to-speech model on Lemonade (``kokoro-v1``) to say each one, and hands back an MP3 file for the browser to play.

The module has no tools for the assistant: it exists so it can be switched on and off with the others (Settings >
Modules) and so the models, voice and language have a home in the settings. The work is deliberately small:

* choose the model (the one in Settings, or a Moonshine or Whisper model Lemonade has downloaded, smaller ones first),
* refuse a recording that is empty or too long to be sensible,
* ask Lemonade, and turn any failure into a sentence a person can act on.

Python ideas used here:

* A small exception class (``SpeechError``) whose message is meant to be shown to the person as it stands.
* ``sorted`` with a ``key`` function to rank models by a preference list.
"""

from __future__ import annotations

import re
from typing import Any

from citraia.config import Settings
from citraia.lemonade.client import LemonadeError
from citraia.modules.base import Module
from citraia.modules.tool import Tool

# 16 kHz, 16-bit, one channel is 32,000 bytes a second, so this is a little over twelve minutes: far more than anyone
# dictates into a message box, and well under the 100 MB Lemonade itself accepts.
MAX_AUDIO_BYTES = 25_000_000

# Which downloaded model to use when none is chosen: Whisper Small runs on the graphics chip and keeps the punctuation,
# Moonshine is quicker but runs on the processor and drops some, Base is the small fallback, and the larger ones follow
# in order of cost. Anything else that transcribes comes last.
PREFERRED_MODELS = (
    "Whisper-Small",
    "Moonshine-Small-Streaming",
    "Whisper-Base",
    "Moonshine-Medium-Streaming",
    "Whisper-Large-v3-Turbo",
    "Whisper-Medium",
    "Whisper-Tiny",
    "Whisper-Large-v3",
)

# The same idea for live dictation, which only the models Lemonade labels for it can do.
PREFERRED_LIVE_MODELS = (
    "Whisper-Small",
    "Moonshine-Small-Streaming",
    "Whisper-Base",
    "Moonshine-Medium-Streaming",
    "Moonshine-Tiny-Streaming",
    "Whisper-Tiny",
    "Whisper-Large-v3-Turbo",
    "Whisper-Medium",
    "Whisper-Large-v3",
)

NO_LIVE_MODEL = (
    "Lemonade has no model downloaded that can transcribe live. Download one in Lemonade (for example "
    "Whisper-Small or Moonshine-Small-Streaming), then try again."
)

NO_MODEL = (
    "Lemonade has no speech-to-text model downloaded. Download one in Lemonade (Whisper-Small is a good "
    "start), then try again."
)


# The American and British English voices of Lemonade's Kokoro model (the first letter is the accent, the second the
# voice: a = American, b = British, f = female, m = male). Heart is the default, with Bella a close second. All of
# these were tried on a real server. Kokoro has more voices in other languages; they read English with an accent.
VOICES: dict[str, str] = {
    "af_heart": "Heart (American, woman)",
    "af_bella": "Bella (American, woman)",
    "af_nicole": "Nicole (American, woman)",
    "af_sarah": "Sarah (American, woman)",
    "af_sky": "Sky (American, woman)",
    "af_alloy": "Alloy (American, woman)",
    "af_aoede": "Aoede (American, woman)",
    "af_jessica": "Jessica (American, woman)",
    "af_kore": "Kore (American, woman)",
    "af_nova": "Nova (American, woman)",
    "af_river": "River (American, woman)",
    "am_adam": "Adam (American, man)",
    "am_michael": "Michael (American, man)",
    "am_echo": "Echo (American, man)",
    "am_eric": "Eric (American, man)",
    "am_fenrir": "Fenrir (American, man)",
    "am_liam": "Liam (American, man)",
    "am_onyx": "Onyx (American, man)",
    "am_puck": "Puck (American, man)",
    "bf_emma": "Emma (British, woman)",
    "bf_isabella": "Isabella (British, woman)",
    "bf_alice": "Alice (British, woman)",
    "bf_lily": "Lily (British, woman)",
    "bm_george": "George (British, man)",
    "bm_lewis": "Lewis (British, man)",
    "bm_daniel": "Daniel (British, man)",
    "bm_fable": "Fable (British, man)",
}

# Longest text sent to the speaker in one go; a reply is spoken a sentence or two at a time, far below this.
MAX_SPEAK_CHARS = 2000
MIN_SPEED, MAX_SPEED = 0.5, 2.0  # what the voice model accepts
MIN_PITCH, MAX_PITCH = -6.0, 12.0  # semitones
MAX_PAUSE = 3.0  # seconds


def spoken_name(text: str) -> str:
    """``text`` with the app's name respelled so the voice says it right (it would say "sit-ree-ah").

    Done where the text meets the voice, so every way of speaking (a reply, Try this voice) gets it.
    """
    return re.sub(r"\bCitraia\b", "Sitray-uh", text, flags=re.IGNORECASE)


NO_VOICE_MODEL = "Lemonade has no text-to-speech model downloaded. Download kokoro-v1 in Lemonade, then try again."


def playback_rate(semitones: float) -> float:
    """How much faster the browser plays a recording to raise its pitch by ``semitones`` (2 to the power n/12).

    Playing a recording faster raises its pitch and shortens it, so the voice is asked to speak that much more
    slowly first (see ``SpeechModule.speak``): the two cancel out and only the pitch changes.
    """
    return 2.0 ** (max(MIN_PITCH, min(MAX_PITCH, semitones)) / 12.0)


class SpeechError(Exception):
    """Dictation failed; the message says why and is fit to show as it is."""


def preferred(names: list[str], order: tuple[str, ...] = PREFERRED_MODELS) -> str | None:
    """The best of these model names to use when none was chosen, or ``None`` if there are none."""
    if not names:
        return None
    return min(names, key=lambda n: order.index(n) if n in order else 99)


class SpeechModule(Module):
    name = "Speech"
    config_key = "speech"
    description = "Dictate messages with the microphone button and have answers read aloud, using speech models on Lemonade."

    def __init__(self, settings: Settings, client: Any) -> None:
        super().__init__(settings)
        self._client = client  # needs list_models() and transcribe()

    def get_tools(self) -> list[Tool]:
        return []

    async def transcribe(self, wav: bytes) -> str:
        """The words in a WAV recording, or a ``SpeechError`` saying what went wrong."""
        if not wav:
            raise SpeechError("Nothing was recorded.")
        if len(wav) > MAX_AUDIO_BYTES:
            raise SpeechError("That recording is too long. Dictate in shorter pieces.")
        config = self.settings.modules.speech
        model = config.model or await self._default_model()
        try:
            text = await self._client.transcribe(wav, model, language=config.language.strip())
        except LemonadeError as error:
            raise SpeechError(str(error)) from error
        return text.strip()

    async def voice_model(self) -> str:
        """The text-to-speech model: the one in Settings, or the first Lemonade has downloaded (``kokoro-v1`` first)."""
        chosen = self.settings.modules.speech.voice_model
        if chosen:
            return chosen
        try:
            models = await self._client.list_models()
        except LemonadeError as error:
            raise SpeechError(str(error)) from error
        found = preferred([m.id for m in models if m.is_tts], ("kokoro-v1",))
        if found is None:
            raise SpeechError(NO_VOICE_MODEL)
        return found

    def gap_for(
        self, paragraph: bool, *, pause: float | None = None, paragraph_pause: float | None = None
    ) -> float:
        """Seconds of silence to leave after a piece of speech: more after a paragraph, list item or heading."""
        config = self.settings.modules.speech
        between = config.pause if pause is None else pause
        after_paragraph = config.paragraph_pause if paragraph_pause is None else paragraph_pause
        return max(0.0, min(MAX_PAUSE, max(between, after_paragraph) if paragraph else between))

    def rate_for(self, pitch: float | None = None) -> float:
        """The playback rate that gives the pitch (the one in Settings when none is given)."""
        return playback_rate(self.settings.modules.speech.pitch if pitch is None else pitch)

    async def speak(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        pitch: float | None = None,
        model: str | None = None,
    ) -> bytes:
        """An MP3 recording of ``text`` read aloud, or a ``SpeechError`` saying what went wrong.

        The voice, speed, pitch and model are the ones in Settings unless given (the Try this voice button gives the
        form's values before they are saved). The recording is made ``rate_for(pitch)`` times slower than the speed
        asked for, because the browser plays it that much faster to raise the pitch.
        """
        text = spoken_name(text.strip())
        if not text:
            raise SpeechError("There is nothing to read.")
        if len(text) > MAX_SPEAK_CHARS:
            raise SpeechError("That is too much to read in one piece.")
        config = self.settings.modules.speech
        model = model or await self.voice_model()
        wanted = config.speed if speed is None else speed
        slowed = max(MIN_SPEED, min(MAX_SPEED, wanted / self.rate_for(pitch)))
        try:
            return await self._client.speak(
                text, model, voice=config.voice if voice is None else voice, speed=slowed
            )
        except LemonadeError as error:
            raise SpeechError(str(error)) from error

    async def live_model(self) -> str:
        """The model for live dictation: the one in Settings, or the best live-capable one Lemonade has."""
        chosen = self.settings.modules.speech.live_model
        if chosen:
            return chosen
        try:
            models = await self._client.list_models()
        except LemonadeError as error:
            raise SpeechError(str(error)) from error
        found = preferred([m.id for m in models if m.is_realtime], PREFERRED_LIVE_MODELS)
        if found is None:
            raise SpeechError(NO_LIVE_MODEL)
        return found

    async def ensure_loaded(self, model: str) -> None:
        """Make sure Lemonade has ``model`` in memory. Live transcription, unlike an upload, does not load a model by
        itself, and the answer to a model that is not there is an error, so the app loads it first (this can take a while,
        and goes into the speech slot, so the chat model stays where it is)."""
        try:
            health = await self._client.health()
            if any(m.model_name == model for m in health.all_models_loaded):
                return
            await self._client.load_model(model)
        except LemonadeError as error:
            raise SpeechError(str(error)) from error

    async def _default_model(self) -> str:
        try:
            models = await self._client.list_models()
        except LemonadeError as error:
            raise SpeechError(str(error)) from error
        chosen = preferred([m.id for m in models if m.is_transcription])
        if chosen is None:
            raise SpeechError(NO_MODEL)
        return chosen
