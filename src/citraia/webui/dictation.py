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
LIVE_ROUTE = "/api/dictate/live"
# The longest recording that is kept: ten minutes of 16 kHz, 16-bit speech is about 19 MB, under MAX_AUDIO_BYTES.
MAX_RECORD_SECONDS = 600
# How long to wait for the words: the first dictation may also have to load the speech model.
TRANSCRIBE_TIMEOUT_SECONDS = 180.0

# The recorder. It lives on ``window`` so the page (Python side) can call lrMic.start() and lrMic.stop().
# ScriptProcessorNode is the older way to read microphone samples; it is still supported everywhere and avoids
# shipping a separate worklet file. The samples are kept as they come (at the sound card's own rate) and only
# converted at the end: averaging down to 16 kHz works in every browser, whereas asking the audio context for 16 kHz
# up front fails in some.
MIC_JS = (
    """
<script>
window.lrMic = (function () {
    const TARGET_RATE = 16000;
    const MAX_SECONDS = __MAX_SECONDS__;
    let stream = null, context = null, source = null, node = null, chunks = [], rate = TARGET_RATE, kept = 0;
    let analyser = null, meter = null, toAvatar = false, shown = 0;

    function tell(value) {
        const frame = document.querySelector('.lr-avatar iframe');
        if (frame && frame.contentWindow) frame.contentWindow.postMessage({ type: 'level', value: value }, '*');
    }

    // How loud the microphone is, many times a second, for the avatar (only while the app asks for it).
    function startMeter() {
        stopMeter();
        analyser = context.createAnalyser();
        analyser.fftSize = 1024;
        source.connect(analyser);  // a side branch: it is not connected onwards, so nothing is played
        const samples = new Float32Array(analyser.fftSize);
        meter = setInterval(function () {
            if (!toAvatar) return;
            analyser.getFloatTimeDomainData(samples);
            let sum = 0;
            for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
            const loud = Math.min(1, Math.sqrt(sum / samples.length) * 6);
            shown = loud > shown ? loud : shown * 0.8;  // opens at once, closes more slowly
            tell(shown);
        }, 33);
    }

    function stopMeter() {
        if (meter) { clearInterval(meter); meter = null; }
        if (analyser) { try { analyser.disconnect(); } catch (e) {} analyser = null; }
        shown = 0;
    }

    function release() {
        stopMeter();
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

    // ---- live dictation: stream the microphone to the app while it is being said ----------------------------------
    let socket = null, ratio = 1, phase = 0, carry = new Float32Array(0), outgoing = [];
    let finishLive = null, stoppingLive = false;

    // Averages the samples down to 16 kHz a block at a time; what does not fill a block yet waits in ``carry``.
    function livePush(input) {
        const buf = new Float32Array(carry.length + input.length);
        buf.set(carry); buf.set(input, carry.length);
        const out = [];
        while (phase + ratio <= buf.length) {
            const a = Math.floor(phase), b = Math.max(a + 1, Math.floor(phase + ratio));
            let sum = 0;
            for (let j = a; j < b; j++) sum += buf[j];
            out.push(sum / (b - a));
            phase += ratio;
        }
        const drop = Math.min(buf.length, Math.floor(phase));
        carry = buf.slice(drop); phase -= drop;
        return out;
    }

    // Sends what has gathered as 16-bit audio, in pieces of about a fifth of a second.
    function liveSend(force) {
        if (!socket || socket.readyState !== 1 || !outgoing.length) return;
        if (outgoing.length < 3200 && !force) return;
        const pcm = new Int16Array(outgoing.length);
        for (let i = 0; i < pcm.length; i++) {
            const s = Math.max(-1, Math.min(1, outgoing[i]));
            pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
        outgoing = [];
        socket.send(pcm.buffer);
    }

    function liveEnded(message) {
        const wasLive = socket !== null;
        socket = null; release(); outgoing = [];
        if (finishLive) { finishLive(); }
        else if (wasLive && !stoppingLive) emitEvent('lr_dictation', { type: 'error', message: message || 'The live connection ended.' });
    }

    function openSocket() {
        return new Promise(function (resolve) {
            let settled = false, timer = null;
            const settle = function (value) { if (!settled) { settled = true; clearTimeout(timer); resolve(value); } };
            const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '__LIVE_ROUTE__');
            timer = setTimeout(function () {
                try { ws.close(); } catch (e) {}
                settle({ error: 'server', message: 'The live connection took too long to open (a speech model may still be loading).' });
            }, 120000);
            ws.onmessage = function (ev) {
                let m = null;
                try { m = JSON.parse(ev.data); } catch (e) { return; }
                if (!settled) {
                    if (m.type === 'ready') { socket = ws; settle({ ok: true }); }
                    else if (m.type === 'error') settle({ error: 'server', message: m.message });
                    return;
                }
                if (m.type === 'done') { if (finishLive) finishLive(); return; }
                if (m.type === 'error') { liveEnded(m.message); try { ws.close(); } catch (e) {} return; }
                emitEvent('lr_dictation', m);
            };
            ws.onerror = function () { settle({ error: 'server', message: 'Could not open the live connection to the app.' }); };
            ws.onclose = function () {
                settle({ error: 'server', message: 'The live connection closed.' });
                if (socket === ws) liveEnded('The live connection to the app closed.');
            };
        });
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
                startMeter();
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
        // The app turns this on while the avatar is listening and off when it is busy or speaking.
        avatarLevels: function (on) {
            toAvatar = !!on;
            if (!on) { shown = 0; tell(0); }
        },
        startLive: async function () {
            const problem = window.lrMic.problem();
            if (problem) return { error: problem };
            stoppingLive = false;
            const opened = await openSocket();  // first, so a refusal shows before the microphone is switched on
            if (!opened.ok) return opened;
            try {
                stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
            } catch (e) {
                const name = e && e.name;
                try { socket.close(); } catch (x) {}
                socket = null;
                if (name === 'NotAllowedError' || name === 'SecurityError') return { error: 'denied' };
                if (name === 'NotFoundError' || name === 'OverconstrainedError') return { error: 'nomic' };
                return { error: 'failed' };
            }
            try {
                const Context = window.AudioContext || window.webkitAudioContext;
                context = new Context();
                rate = context.sampleRate;
                ratio = rate / TARGET_RATE; phase = 0; carry = new Float32Array(0); outgoing = [];
                source = context.createMediaStreamSource(stream);
                node = context.createScriptProcessor(4096, 1, 1);
                startMeter();
                node.onaudioprocess = function (ev) {
                    const out = livePush(new Float32Array(ev.inputBuffer.getChannelData(0)));
                    for (let i = 0; i < out.length; i++) outgoing.push(out[i]);
                    liveSend(false);
                };
                source.connect(node);
                node.connect(context.destination);
                if (context.state === 'suspended') await context.resume();
            } catch (e) {
                release();
                try { socket.close(); } catch (x) {}
                socket = null;
                return { error: 'failed' };
            }
            return { ok: true };
        },
        stopLive: async function () {
            const ws = socket;
            if (!ws) { release(); return { ok: true }; }
            stoppingLive = true;
            release();  // the microphone first, then whatever audio is still waiting, then ask for the last words
            liveSend(true);
            const done = new Promise(function (resolve) { finishLive = resolve; });
            try { ws.send('stop'); } catch (e) { finishLive(); }
            await Promise.race([done, new Promise(function (resolve) { setTimeout(resolve, 15000); })]);
            finishLive = null; socket = null; stoppingLive = false;
            try { ws.close(); } catch (e) {}
            return { ok: true };
        },
    };
})();
</script>
""".replace("__MAX_SECONDS__", str(MAX_RECORD_SECONDS))
    .replace("__ROUTE__", ROUTE)
    .replace("__LIVE_ROUTE__", LIVE_ROUTE)
)

INSECURE_MESSAGE = (
    "The browser only allows the microphone on a secure address (https://, or localhost). This page was opened "
    "from a plain http:// address on another computer, so the browser blocks it. Either open the app as "
    'http://localhost, start Citraia with --https (the browser asks once to continue past a "not secure" warning), '
    "tunnel the port over SSH, or tell this browser to trust the address "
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


def speech_module() -> SpeechModule | None:
    """The Speech module of the running app, or ``None`` if there is none."""
    context = get_context()
    modules = context.modules.modules if context.modules else []
    return next((m for m in modules if isinstance(m, SpeechModule)), None)


class DictationButton:
    """The microphone button and its three states: idle, recording, working on the words.

    ``on_text`` receives each dictation. ``run_js`` and ``notify`` are injected so tests need no browser.
    """

    def __init__(
        self,
        on_text: Callable[[str], None],
        *,
        get_text: Callable[[], str] | None = None,
        set_text: Callable[[str], None] | None = None,
        live: Callable[[], bool] | None = None,
        run_js: RunJs | None = None,
        notify: Callable[..., Any] | None = None,
        on_recording: Callable[[bool], None] | None = None,
    ) -> None:
        self._on_text = on_text
        self._on_recording = on_recording or (lambda recording: None)
        self._recording = False
        # Live dictation writes into the message box as the words arrive, so it needs to read and set the text.
        self._get_text = get_text or (lambda: "")
        self._set_text = set_text or (lambda text: None)
        self._live = live or (lambda: False)
        self._live_running = False
        self._base = ""
        self._committed = ""
        self._partial = ""
        self._run_js = run_js or ui.run_javascript
        self._notify = notify or ui.notify
        self.working = False
        self.button = ui.button(icon="mic", on_click=self.clicked)
        self.button.props("flat round dense").mark("mic")
        ui.on(
            "lr_dictation", self._live_event
        )  # sent by the live recorder (MIC_JS) as words arrive
        with self.button:
            self._tip = ui.tooltip("Dictate a message")
        self._show()

    @property
    def recording(self) -> bool:
        return self._recording

    @recording.setter
    def recording(self, value: bool) -> None:
        # The page hears when the microphone goes on and off (the avatar listens while it is on).
        if value != self._recording:
            self._recording = value
            self._on_recording(value)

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
        live = self._live()
        try:
            result = await self._run_js(
                "return await window.lrMic.startLive();"
                if live
                else "return await window.lrMic.start();",
                timeout=60.0,
            )
        except (TimeoutError, RuntimeError):
            result = {"error": "failed"}
        if not isinstance(result, dict) or result.get("error") or not result.get("ok"):
            code = result.get("error", "failed") if isinstance(result, dict) else "failed"
            message = str(result.get("message", "")) if isinstance(result, dict) else ""
            self._notify(
                describe_mic_problem(code, message),
                type="warning",
                multi_line=True,
                close_button="✕",
                timeout=15000,
            )
            return
        if live:
            self._live_running = True
            self._base, self._committed, self._partial = self._get_text(), "", ""
        self.recording = True
        self._show()

    async def _finish(self) -> None:
        if self._live_running:
            await self._finish_live()
            return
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

    async def _finish_live(self) -> None:
        """Stop a live dictation: Lemonade finishes the last sentence, which arrives as one more event."""
        self.recording = False
        self.working = True
        self._show()
        try:
            await self._run_js(
                "return await window.lrMic.stopLive();", timeout=TRANSCRIBE_TIMEOUT_SECONDS
            )
        except (TimeoutError, RuntimeError):
            pass  # the words that arrived are already in the box
        finally:
            self.working = False
            self._live_running = False
            self._show()
        if not (self._committed or self._partial):
            self._notify("Nothing was heard.", type="info")

    def _live_event(self, event: Any) -> None:
        """A message from the live recorder: a draft, a finished sentence, or an error that ends the stream."""
        if not self._live_running:
            return
        args = event.args if isinstance(event.args, dict) else {}
        kind, text = args.get("type"), str(args.get("text", ""))
        if kind == "partial":
            self._partial = text
        elif kind == "final":
            self._committed = join_dictation(self._committed, text)
            self._partial = ""
        elif kind == "error":
            self.recording = False
            self.working = False
            self._live_running = False
            self._show()
            self._notify(
                describe_mic_problem("server", str(args.get("message", ""))),
                type="warning",
                multi_line=True,
                close_button="✕",
                timeout=15000,
            )
            return
        else:
            return
        self._set_text(join_dictation(self._base, join_dictation(self._committed, self._partial)))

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
