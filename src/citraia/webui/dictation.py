"""The microphone button: speak a message instead of typing it.

How a dictation travels:

1. The button asks the browser for the microphone and starts recording (``MIC_JS``, below).
2. A second press stops it. The browser turns the recording into a small WAV file (16 kHz, one channel, which is what
   Whisper wants, so the server needs no audio tools) and posts it to ``/api/dictate`` on this app.
3. ``/api/dictate`` hands the file to the Speech module, which asks Lemonade for the words and sends them back.
4. The words are added to the message box, where they can be corrected before sending.

The recording is posted by the browser itself rather than passed through the page's websocket, so a long recording does
not hit the websocket's size limit, and the sign-in cookie protects the route like every other page.

A browser only lets a page use the microphone on a *secure origin*: ``https://``, or ``localhost``. Opening the app by
a plain ``http://server-name:8080`` address from another computer is blocked by the browser itself, not by this app. The
button says so plainly and names the ways round it (see ``describe_mic_problem``).

Python ideas used here:

* A small class with injected functions (``run_js``, ``notify``) so the state changes can be tested without a browser.
* A FastAPI/Starlette route (``app.post``) reading the raw request body.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import app, ui
from starlette.requests import Request
from starlette.responses import JSONResponse

from citraia.modules.speech import MAX_AUDIO_BYTES, SpeechError, SpeechModule
from citraia.webui.context import get_context

log = logging.getLogger(__name__)

ROUTE = "/api/dictate"
# The longest recording that is kept: ten minutes of 16 kHz, 16-bit speech is about 19 MB, under MAX_AUDIO_BYTES.
MAX_RECORD_SECONDS = 600
# How long to wait for the words: the first dictation may also have to load the speech model.
TRANSCRIBE_TIMEOUT_SECONDS = 180.0

# The recorder. It lives on ``window`` so the page (Python side) can call lrMic.start() and lrMic.stop().
# ScriptProcessorNode is the older way to read microphone samples; it is still supported everywhere and avoids
# shipping a separate worklet file. The samples are kept as they come (at the sound card's own rate) and only
# converted at the end: averaging down to 16 kHz works in every browser, whereas asking the audio context for 16 kHz
# up front fails in some.
MIC_JS = """
<script>
window.lrMic = (function () {
    const TARGET_RATE = 16000;
    const MAX_SECONDS = __MAX_SECONDS__;
    let stream = null, context = null, source = null, node = null, chunks = [], rate = TARGET_RATE, kept = 0;

    function release() {
        if (node) { node.onaudioprocess = null; try { node.disconnect(); } catch (e) {} }
        if (source) { try { source.disconnect(); } catch (e) {} }
        if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); }
        if (context) { try { context.close(); } catch (e) {} }
        node = source = stream = context = null;
    }

    function toWav(samples) {
        const buffer = new ArrayBuffer(44 + samples.length * 2);
        const view = new DataView(buffer);
        const text = function (at, s) { for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i)); };
        text(0, 'RIFF'); view.setUint32(4, 36 + samples.length * 2, true); text(8, 'WAVE'); text(12, 'fmt ');
        view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
        view.setUint32(24, TARGET_RATE, true); view.setUint32(28, TARGET_RATE * 2, true);
        view.setUint16(32, 2, true); view.setUint16(34, 16, true); text(36, 'data');
        view.setUint32(40, samples.length * 2, true);
        for (let i = 0; i < samples.length; i++) {
            const s = Math.max(-1, Math.min(1, samples[i]));
            view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
        }
        return new Blob([buffer], { type: 'audio/wav' });
    }

    function resample(all, from) {
        if (from === TARGET_RATE) return all;
        const ratio = from / TARGET_RATE;
        const out = new Float32Array(Math.floor(all.length / ratio));
        for (let i = 0; i < out.length; i++) {
            const a = Math.floor(i * ratio), b = Math.min(all.length, Math.max(a + 1, Math.floor((i + 1) * ratio)));
            let sum = 0;
            for (let j = a; j < b; j++) sum += all[j];
            out[i] = sum / (b - a);
        }
        return out;
    }

    function joined() {
        const all = new Float32Array(kept);
        let at = 0;
        chunks.forEach(function (c) { all.set(c, at); at += c.length; });
        return all;
    }

    return {
        problem: function () {
            if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
                return 'insecure';
            }
            return '';
        },
        start: async function () {
            const problem = window.lrMic.problem();
            if (problem) return { error: problem };
            try {
                stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
            } catch (e) {
                const name = e && e.name;
                if (name === 'NotAllowedError' || name === 'SecurityError') return { error: 'denied' };
                if (name === 'NotFoundError' || name === 'OverconstrainedError') return { error: 'nomic' };
                return { error: 'failed' };
            }
            try {
                const Context = window.AudioContext || window.webkitAudioContext;
                context = new Context();
                rate = context.sampleRate;
                source = context.createMediaStreamSource(stream);
                node = context.createScriptProcessor(4096, 1, 1);
                chunks = []; kept = 0;
                node.onaudioprocess = function (ev) {
                    if (kept >= MAX_SECONDS * rate) return;
                    const copy = new Float32Array(ev.inputBuffer.getChannelData(0));
                    chunks.push(copy); kept += copy.length;
                };
                source.connect(node);
                node.connect(context.destination);  // a processor only runs while it is connected onwards
                if (context.state === 'suspended') await context.resume();
            } catch (e) {
                release();
                return { error: 'failed' };
            }
            return { ok: true };
        },
        stop: async function () {
            const all = joined();
            release();
            chunks = []; kept = 0;
            if (all.length < rate * 0.3) return { error: 'short' };  // under a third of a second
            const wav = toWav(resample(all, rate));
            try {
                const response = await fetch('__ROUTE__', {
                    method: 'POST', body: wav, credentials: 'same-origin', headers: { 'Content-Type': 'audio/wav' },
                });
                if (response.redirected) return { error: 'server', message: 'Your sign-in has ended. Reload the page.' };
                const data = await response.json().catch(function () { return {}; });
                if (!response.ok) return { error: 'server', message: data.error || ('HTTP ' + response.status) };
                return { text: data.text || '' };
            } catch (e) {
                return { error: 'server', message: 'The app could not be reached.' };
            }
        },
        cancel: function () { release(); chunks = []; kept = 0; },
    };
})();
</script>
""".replace("__MAX_SECONDS__", str(MAX_RECORD_SECONDS)).replace("__ROUTE__", ROUTE)

INSECURE_MESSAGE = (
    "The browser only allows the microphone on a secure address (https://, or localhost). This page was opened "
    "from a plain http:// address on another computer, so the browser blocks it. Either open the app as "
    "http://localhost, tunnel the port over SSH, serve it over https, or tell this browser to trust the address "
    "(Chrome: chrome://flags/#unsafely-treat-insecure-origin-as-secure, Edge: edge://flags/#unsafely-treat-insecure-origin-as-secure; "
    "add this page's address, for example http://server:8080, enable the flag and relaunch). Only do that on your own network."
)

_PROBLEMS = {
    "insecure": INSECURE_MESSAGE,
    "denied": "The browser did not allow the microphone. Allow it for this site (the icon beside the address) and try again.",
    "nomic": "No microphone was found on this computer.",
    "failed": "The microphone could not be started.",
    "short": "That was too short to hear anything. Press the microphone, speak, then press it again.",
}


def describe_mic_problem(code: str, message: str = "") -> str:
    """A sentence for a problem code the recorder reported (``message`` is the server's own words, if it gave any)."""
    if code == "server":
        return message or "The recording could not be turned into text."
    return _PROBLEMS.get(code, "Dictation failed.")


def join_dictation(existing: str, text: str) -> str:
    """Add dictated ``text`` after what is already in the message box, with one space between when needed."""
    text = text.strip()
    if not text:
        return existing
    if not existing or existing[-1].isspace():
        return existing + text
    return existing + " " + text


type RunJs = Callable[..., Awaitable[Any]]


class DictationButton:
    """The microphone button and its three states: idle, recording, working on the words.

    ``on_text`` receives each dictation. ``run_js`` and ``notify`` are injected so tests need no browser.
    """

    def __init__(
        self,
        on_text: Callable[[str], None],
        *,
        run_js: RunJs | None = None,
        notify: Callable[..., Any] | None = None,
    ) -> None:
        self._on_text = on_text
        self._run_js = run_js or ui.run_javascript
        self._notify = notify or ui.notify
        self.recording = False
        self.working = False
        self.button = ui.button(icon="mic", on_click=self.clicked)
        self.button.props("flat round dense").mark("mic")
        with self.button:
            self._tip = ui.tooltip("Dictate a message")
        self._show()

    def set_visible(self, visible: bool) -> None:
        self.button.set_visibility(visible)

    def _show(self) -> None:
        props = self.button.props
        if self.recording:
            props("icon=stop color=negative")
            self._tip.set_text("Stop and write out what you said")
        elif self.working:
            props("icon=mic color=primary")
            self._tip.set_text("Turning your words into text...")
        else:
            props("icon=mic color=primary")
            self._tip.set_text("Dictate a message")
        self.button.props(f"loading={'true' if self.working else 'false'}")
        self.button.set_enabled(not self.working)

    async def clicked(self) -> None:
        if self.working:
            return
        if self.recording:
            await self._finish()
        else:
            await self._begin()

    async def _begin(self) -> None:
        try:
            result = await self._run_js("return await window.lrMic.start();", timeout=60.0)
        except (TimeoutError, RuntimeError):
            result = {"error": "failed"}
        if not isinstance(result, dict) or result.get("error") or not result.get("ok"):
            code = result.get("error", "failed") if isinstance(result, dict) else "failed"
            self._notify(
                describe_mic_problem(code),
                type="warning",
                multi_line=True,
                close_button="✕",
                timeout=15000,
            )
            return
        self.recording = True
        self._show()

    async def _finish(self) -> None:
        self.recording = False
        self.working = True
        self._show()
        try:
            result = await self._run_js(
                "return await window.lrMic.stop();", timeout=TRANSCRIBE_TIMEOUT_SECONDS
            )
        except (TimeoutError, RuntimeError):
            result = {"error": "server", "message": "The words took too long to arrive."}
        finally:
            self.working = False
            self._show()
        if isinstance(result, dict) and "text" in result:
            text = str(result["text"]).strip()
            if text:
                self._on_text(text)
            else:
                self._notify("Nothing was heard.", type="info")
            return
        code = result.get("error", "failed") if isinstance(result, dict) else "failed"
        message = str(result.get("message", "")) if isinstance(result, dict) else ""
        self._notify(
            describe_mic_problem(code, message),
            type="warning",
            multi_line=True,
            close_button="✕",
            timeout=15000,
        )

    def cancel(self) -> None:
        """Drop an unfinished recording (the page is going away or the chat changed)."""
        if self.recording:
            self.recording = False
            self._show()


def serve_dictation() -> None:
    """Add the ``/api/dictate`` route: a WAV recording in, ``{"text": ...}`` out (called once when the app starts)."""

    @app.post(ROUTE)
    async def dictate(request: Request) -> JSONResponse:
        context = get_context()
        speech = next(
            (
                m
                for m in (context.modules.modules if context.modules else [])
                if isinstance(m, SpeechModule)
            ),
            None,
        )
        if speech is None or not speech.enabled:
            return JSONResponse(
                {"error": "Dictation is switched off (Settings > Modules)."}, status_code=409
            )
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_AUDIO_BYTES:
            return JSONResponse(
                {"error": "That recording is too long. Dictate in shorter pieces."}, status_code=413
            )
        body = await request.body()
        try:
            text = await speech.transcribe(body)
        except SpeechError as error:
            return JSONResponse({"error": str(error)}, status_code=422)
        except Exception:  # a failed dictation must never take the page down
            log.exception("Dictation failed")
            return JSONResponse({"error": "Dictation failed (see the log)."}, status_code=500)
        return JSONResponse({"text": text})
