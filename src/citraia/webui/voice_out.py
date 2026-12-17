"""Reading answers aloud: the speaker button, "read every reply", and the avatar's mouth following the sound.

The pieces, from the text to the ear:

1. ``clean_for_speech`` and ``SpeechStream`` turn Markdown into plain sentences worth saying (no code blocks, tables, link
   addresses or asterisks) and cut them into pieces of a sensible size. ``SpeechStream`` does it on a reply that is still
   arriving, so the first sentence can be spoken while the model is still writing the rest.
2. ``VOICE_JS`` is the player in the browser. Each piece is fetched from ``/api/speak`` (this app asks Lemonade's
   text-to-speech model and returns an MP3), decoded, and queued behind the one before so the sentences run together.
   While it plays, the loudness of the sound is passed to the avatar page many times a second, so the mouth moves with the
   voice instead of with the text.
3. ``ReadAloud`` is the page's side: it starts, feeds and stops the player, and hears back (``start``, ``end``, ``error``)
   so the speaker button and the avatar can follow.

Python ideas used here:

* A small class with state (``SpeechStream``) that is fed text in pieces of any size and gives back finished sentences.
* Regular expressions (``re``) for the Markdown clean-up, each one with a comment on what it removes.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from nicegui import app, ui
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from citraia.modules.speech import (
    MAX_PAUSE,
    MAX_PITCH,
    MAX_SPEAK_CHARS,
    MAX_SPEED,
    MIN_PITCH,
    MIN_SPEED,
    SpeechError,
)
from citraia.webui.dictation import speech_module
from citraia.webui.speakable import speakable

log = logging.getLogger(__name__)

ROUTE = "/api/speak"
RATE_HEADER = "X-Voice-Rate"  # how much faster than recorded the browser plays a piece (the pitch)
GAP_HEADER = "X-Voice-Gap"  # seconds of silence the browser leaves after the piece
# Two lines, so the pause between paragraphs can be heard too.
SAMPLE_TEXT = "Hello, I am Citraia. This is how I sound.\nThis is a second line, so you can hear the pause after a paragraph."
# A piece that ends a paragraph, list item or heading carries this mark at its end (the speaker ignores it; the
# route turns it into a longer pause).
PARAGRAPH_END = "\n"
# A piece is not sent to the speaker until it has this many characters (a whole reply of one-word sentences would
# otherwise be a hundred requests), except the first, which is spoken as soon as it makes a sentence so the voice starts
# quickly.
FIRST_MIN_CHARS = 25
MIN_CHARS = 70
# A longer sentence is cut at a comma or a space so no single request is long.
MAX_CHARS = 320

_ABBREVIATIONS = re.compile(r"\b(?:e\.g|i\.e|dr|mr|mrs|ms|vs|st|prof)\.$", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿⌀-⏿⬀-⯿️‍]", re.UNICODE)


def clean_for_speech(text: str) -> str:
    """Plain sentences from Markdown: one line per paragraph, list item or heading, each ending in a full stop."""
    # A fenced code block (and one that has not been closed yet): not worth hearing.
    text = re.sub(r"```.*?(?:```|\Z)", "\n", text, flags=re.DOTALL)
    # HTML tags.
    text = re.sub(r"<[^>\n]+>", "", text)
    # A picture: nothing to say. A link: say its words, not its address.
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    # A bare web address.
    text = re.sub(r"https?://\S+", "", text)
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.fullmatch(r"[|\-:+\s]+", line) or line.startswith("|"):
            continue  # a table row or the line under its header
        if re.fullmatch(r"([-*_])\1{2,}", line.replace(" ", "")):
            continue  # a horizontal rule
        line = re.sub(r"^#{1,6}\s*", "", line)  # heading marks
        line = re.sub(r"^>+\s*", "", line)  # quote marks
        line = re.sub(r"^(?:[-*+•]|\d+[.)])\s+", "", line)  # list markers
        line = re.sub(r"(\*\*|__)(.+?)\1", r"\2", line)  # bold
        line = re.sub(r"(?<![\w*])[*_](?=\S)(.+?)(?<=\S)[*_](?![\w*])", r"\1", line)  # italic
        line = re.sub(r"~~(.+?)~~", r"\1", line)  # strike-through
        line = line.replace("`", "")  # inline code: say the words
        line = _EMOJI.sub("", line)
        line = speakable(re.sub(r"\s+", " ", line).strip(" *_#>"))
        if not re.search(r"\w", line):
            continue
        if line[-1] not in ".!?…:;,":
            line += "."  # a pause after a heading or list item
        lines.append(line)
    return "\n".join(lines)


def _sentences(clean: str) -> list[tuple[str, bool]]:
    """The sentences of already-clean text, each with whether it ends its line (a paragraph, item or heading).

    'Dr.' and the like stay with what follows.
    """
    found: list[tuple[str, bool]] = []
    for line in clean.splitlines():
        in_line: list[str] = []
        for piece in _SENTENCE_END.split(line):
            piece = piece.strip()
            if not piece:
                continue
            if in_line and _ABBREVIATIONS.search(in_line[-1]):
                in_line[-1] += " " + piece  # "e.g." or "Dr." does not end a sentence
            else:
                in_line.append(piece)
        found.extend((s, i == len(in_line) - 1) for i, s in enumerate(in_line))
    return found


def _cut_long(sentence: str) -> list[str]:
    """Pieces of at most ``MAX_CHARS``, cut at a comma or semicolon where possible, else at a space."""
    pieces: list[str] = []
    rest = sentence
    while len(rest) > MAX_CHARS:
        window = rest[:MAX_CHARS]
        cut = max(window.rfind(", "), window.rfind("; "), window.rfind(" - "))
        if cut < MAX_CHARS // 3:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = MAX_CHARS
        pieces.append(rest[: cut + 1].strip())
        rest = rest[cut + 1 :].strip()
    if rest:
        pieces.append(rest)
    return pieces


class SpeechStream:
    """Turns a reply that arrives in pieces into the pieces of text to speak, as soon as each is ready.

    ``feed`` takes each new bit of the reply and returns the pieces that are now complete (often none); ``finish`` returns
    whatever is left once the reply is over. Nothing inside a code block that is still open is released.
    """

    def __init__(self) -> None:
        self._buffer = ""  # raw Markdown not yet released
        self._waiting: list[
            tuple[str, bool]
        ] = []  # clean sentences (and whether each ends a line) waiting for a piece
        self._first = True

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        cut = self._safe_cut()
        if cut:
            head, self._buffer = self._buffer[:cut], self._buffer[cut:]
            sentences = _sentences(clean_for_speech(head))
            if sentences and not head.endswith("\n"):
                # The cut came after a sentence with more of the same line still to arrive.
                sentences[-1] = (sentences[-1][0], False)
            self._waiting.extend(sentences)
        return self._release(final=False)

    def finish(self) -> list[str]:
        self._waiting.extend(_sentences(clean_for_speech(self._buffer)))
        self._buffer = ""
        return self._release(final=True)

    def _release(self, *, final: bool) -> list[str]:
        pieces: list[str] = []
        while self._waiting:
            wanted = FIRST_MIN_CHARS if self._first else MIN_CHARS
            taken: list[str] = []
            size = 0
            line_end = False
            for sentence, line_end in self._waiting:
                taken.append(sentence)
                size += len(sentence) + 1
                # A short paragraph or list item is a piece of its own: the pause after it is heard.
                if size >= wanted or (line_end and size >= wanted // 2):
                    break
            if size < wanted and not (line_end and size >= wanted // 2) and not final:
                break
            del self._waiting[: len(taken)]
            cut = _cut_long(" ".join(taken))
            if line_end:
                cut[-1] += PARAGRAPH_END
            pieces.extend(cut)
            self._first = False
        if final and pieces:
            pieces[-1] = pieces[-1].removesuffix(PARAGRAPH_END)  # nothing follows the last one
        return pieces

    def _safe_cut(self) -> int:
        """Where in the buffer the text so far can be released: after a sentence or a line, never inside a code block."""
        buffer = self._buffer
        best = 0
        for match in re.finditer(r"[.!?…]\s|\n", buffer):
            end = match.end()
            if buffer.count("```", 0, match.start()) % 2 == 1:
                continue  # inside a code block (open, or its closing line not yet seen)
            if match.group() != "\n":
                line_start = buffer.rfind("\n", 0, match.start()) + 1
                if buffer[line_start:].lstrip().startswith("|"):
                    continue  # inside a table row: wait for the end of the line
                before = buffer[line_start : match.start() + 1]
                if before.count("[") > before.count("]"):
                    continue  # inside a link's words: cutting here would leave its address to be read out
                unaddressed = re.sub(
                    r"<[^>\n]+>|https?://\S+", "", before
                )  # neither is ever read out
                if _ABBREVIATIONS.search(before) or re.fullmatch(r"\s*\d+[.)]\s*", unaddressed):
                    continue  # "e.g." or the "1." of a numbered list does not end a sentence
            best = end
        return best


def pieces_for(text: str) -> list[str]:
    """All the pieces to speak for a finished piece of text."""
    stream = SpeechStream()
    return [*stream.feed(text), *stream.finish()]


VOICE_JS = (
    r"""
<script>
window.lrVoice = (function () {
    const ROUTE = '__ROUTE__';
    const LOOKAHEAD = 3;  // pieces fetched ahead of the one playing
    let ctx = null, analyser = null, run = null, meter = null, level = 0, paused = false;

    function context() {
        if (!ctx) {
            const Context = window.AudioContext || window.webkitAudioContext;
            ctx = new Context();
            analyser = ctx.createAnalyser();
            analyser.fftSize = 1024;
            analyser.connect(ctx.destination);
        }
        return ctx;
    }
    // Browsers only let a page make sound after the person has used it, so the first click or key press readies the sound.
    function unlock() { if (paused) return; try { const c = context(); if (c.state === 'suspended') c.resume(); } catch (e) {} }
    document.addEventListener('pointerdown', unlock, true);
    document.addEventListener('keydown', unlock, true);

    function emit(type, id, message) { emitEvent('lr_voice', { type: type, id: id, message: message || '' }); }

    function avatarLevel(value) {
        const frame = document.querySelector('.lr-avatar iframe');
        if (frame && frame.contentWindow) frame.contentWindow.postMessage({ type: 'level', value: value }, '*');
    }
    function startMeter() {
        if (meter) return;
        const samples = new Float32Array(analyser.fftSize);
        meter = setInterval(function () {
            analyser.getFloatTimeDomainData(samples);
            let sum = 0;
            for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
            const loud = ctx.state === 'running' ? Math.min(1, Math.sqrt(sum / samples.length) * 5) : 0;  // paused: a still mouth
            level = loud > level ? loud : level * 0.6 + loud * 0.4;  // open quickly, close a little slower
            avatarLevel(level);
        }, 33);
    }
    function stopMeter() {
        if (meter) { clearInterval(meter); meter = null; }
        level = 0;
        avatarLevel(0);
    }

    function fetchPiece(r, text) {
        return fetch(ROUTE, {
            method: 'POST', credentials: 'same-origin', signal: r.abort.signal,
            headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(Object.assign({}, r.opts, { text: text })),
        }).then(async function (response) {
            if (response.redirected) throw new Error('Your sign-in has ended. Reload the page.');
            if (!response.ok) {
                const data = await response.json().catch(function () { return {}; });
                throw new Error(data.error || ('HTTP ' + response.status));
            }
            const rate = Math.max(0.25, Math.min(4, parseFloat(response.headers.get('__RATE__')) || 1));
            const gap = Math.max(0, Math.min(5, parseFloat(response.headers.get('__GAP__')) || 0));
            return { buffer: await context().decodeAudioData(await response.arrayBuffer()), rate: rate, gap: gap };
        });
    }
    // Starts the requests for the pieces about to be played (not all of a long text at once).
    function prefetch(r) {
        for (let i = r.next; i < Math.min(r.texts.length, r.next + LOOKAHEAD); i++) {
            if (!r.fetches[i]) { r.fetches[i] = fetchPiece(r, r.texts[i]); r.fetches[i].catch(function () {}); }
        }
    }
    function finishRun(r) {
        if (r.over) return;
        r.over = true;
        if (paused) { paused = false; try { ctx.resume(); } catch (e) {} }
        if (run === r) { run = null; stopMeter(); }
        emit('end', r.id);
        if (r.done) r.done(r.message);
    }
    function maybeEnd(r) {
        if (r.pumped && r.playing === 0) finishRun(r);
    }
    function fail(r, message) {
        if (r.over) return;
        r.dead = true;
        r.message = message;
        try { r.abort.abort(); } catch (e) {}
        r.sources.forEach(function (s) { try { s.stop(); } catch (e) {} });
        emit('error', r.id, message);
        finishRun(r);
    }
    async function pump(r) {
        while (!r.dead) {
            if (r.next < r.texts.length) {
                prefetch(r);
                const index = r.next++;
                let got;
                try { got = await r.fetches[index]; } catch (e) {
                    if (!r.dead) fail(r, (e && e.message) || 'The voice could not be reached.');
                    return;
                }
                if (r.dead) return;
                const c = context();
                if (c.state === 'suspended' && !paused) { try { await c.resume(); } catch (e) {} }
                if (c.state === 'suspended' && !paused) { fail(r, 'The browser is not allowing sound yet. Click anywhere on the page and try again.'); return; }
                const buffer = got.buffer;
                const source = c.createBufferSource();
                source.buffer = buffer;
                source.playbackRate.value = got.rate;
                source.connect(analyser);
                const at = Math.max(c.currentTime + 0.03, r.playAt);
                source.start(at);
                r.playAt = at + buffer.duration / got.rate + got.gap;
                r.sources.push(source);
                r.playing++;
                source.onended = function () { r.playing--; maybeEnd(r); };
                if (!r.started) { r.started = true; startMeter(); emit('start', r.id); }
            } else if (r.closed) {
                break;
            } else {
                await new Promise(function (resolve) { r.wake = resolve; });
            }
        }
        r.pumped = true;
        maybeEnd(r);
    }
    function wake(r) { if (r.wake) { const w = r.wake; r.wake = null; w(); } }

    const self = {
        // Begin a new reading (anything being read is stopped first).
        // ``opts`` (voice, speed, pitch, model) are sent with every piece in place of the saved settings.
        start: function (id, opts) {
            self.stop();
            const r = { id: id, texts: [], fetches: [], next: 0, closed: false, dead: false, over: false, started: false,
                        pumped: false, playing: 0, playAt: 0, sources: [], abort: new AbortController(), wake: null,
                        opts: opts || {}, message: '', done: null };
            run = r;
            pump(r);
        },
        // Add a piece of text to the reading with this id.
        add: function (id, text) {
            const r = run;
            if (!r || r.id !== id || r.closed) return;
            r.texts.push(text);
            prefetch(r);
            wake(r);
        },
        // No more text is coming: the reading ends when what is queued has been said.
        close: function (id) {
            const r = run;
            if (!r || r.id !== id) return;
            r.closed = true;
            wake(r);
        },
        // Hold the sound where it is (and the avatar's mouth still), or carry on from there.
        pause: function () {
            if (!run || !ctx || paused) return;
            paused = true;
            ctx.suspend();
            emit('pause', run.id);
        },
        resume: function () {
            if (!paused) return;
            paused = false;
            ctx.resume();
            if (run) emit('resume', run.id);
        },
        // Says a short text (each line a paragraph) with the given options; the promise gives '' when it was heard,
        // else what went wrong.
        sample: function (text, opts) {
            return new Promise(function (resolve) {
                const id = 'sample-' + Date.now();
                self.start(id, opts);
                run.done = resolve;
                const lines = String(text).split('\n').filter(function (l) { return l.trim(); });
                lines.forEach(function (l, i) { self.add(id, i < lines.length - 1 ? l + '\n' : l); });
                self.close(id);
            });
        },
        stop: function () {
            if (paused) { paused = false; try { ctx.resume(); } catch (e) {} }
            const r = run;
            if (!r) return;
            r.dead = true;
            try { r.abort.abort(); } catch (e) {}
            r.sources.forEach(function (s) { try { s.onended = null; s.stop(); } catch (e) {} });
            wake(r);
            finishRun(r);
        },
    };
    return self;
})();
</script>
""".replace("__ROUTE__", ROUTE)
    .replace("__RATE__", RATE_HEADER)
    .replace("__GAP__", GAP_HEADER)
)

RunJs = Callable[[str], Any]


class ReadAloud:
    """The page's side of reading aloud: starts, feeds and stops the player, and hears when it starts and ends.

    ``on_change(kind, id)`` is called with ``"start"`` and ``"end"`` (the speaker button and the avatar follow these);
    an ``"error"`` is shown as a notice. ``run_js`` and ``notify`` are injected so tests need no browser.
    """

    def __init__(
        self,
        on_change: Callable[[str, str], None],
        *,
        run_js: RunJs | None = None,
        notify: Callable[..., Any] | None = None,
    ) -> None:
        self._on_change = on_change
        self._run_js = run_js or ui.run_javascript
        self._notify = notify or ui.notify
        self.id: str | None = None  # the reading that is on now (from ``begin`` until its ``end``)
        self.playing = False  # sound is coming out
        self.paused = False  # the reading is held (the sound waits where it is)
        ui.on("lr_voice", self._event)  # sent by the player (VOICE_JS)

    @property
    def active(self) -> bool:
        return self.id is not None

    def begin(self, voice_id: str) -> None:
        """Start a new reading; one that is going stops."""
        self.id = voice_id
        self.playing = False
        self.paused = False
        self._run_js(f"lrVoice.start({json.dumps(voice_id)})")

    def add(self, text: str) -> None:
        if self.id is not None and text.strip():
            self._run_js(f"lrVoice.add({json.dumps(self.id)}, {json.dumps(text)})")

    def close(self) -> None:
        """The text is complete: the reading ends once it has been said."""
        if self.id is not None:
            self._run_js(f"lrVoice.close({json.dumps(self.id)})")

    def stop(self) -> None:
        if self.id is not None:
            self._run_js("lrVoice.stop()")

    def toggle_pause(self) -> None:
        """Hold the reading where it is, or carry on (the player says when it has done so)."""
        if self.id is not None:
            self._run_js("lrVoice.resume()" if self.paused else "lrVoice.pause()")

    def _event(self, event: Any) -> None:
        args = event.args if isinstance(event.args, dict) else {}
        kind, voice_id = str(args.get("type", "")), str(args.get("id", ""))
        if voice_id != self.id:
            return  # a straggler from a reading that has already been replaced
        if kind == "start":
            self.playing = True
        elif kind == "error":
            self._notify(
                str(args.get("message") or "The voice failed."),
                type="warning",
                multi_line=True,
                close_button="✕",
                timeout=15000,
            )
            return  # the player sends ``end`` right after
        elif kind == "pause":
            self.paused = True
        elif kind == "resume":
            self.paused = False
        elif kind == "end":
            self.id = None
            self.playing = False
            self.paused = False
        else:
            return
        self._on_change(kind, voice_id)


def _overrides(body: dict[str, Any]) -> dict[str, Any]:
    """The voice, model, speed and pitch a request asks for in place of the saved ones (numbers are kept in range)."""
    found: dict[str, Any] = {}
    for key in ("voice", "model"):
        if body.get(key):
            found[key] = str(body[key])[:100]
    for key, low, high in (
        ("speed", MIN_SPEED, MAX_SPEED),
        ("pitch", MIN_PITCH, MAX_PITCH),
        ("pause", 0.0, MAX_PAUSE),
        ("paragraph_pause", 0.0, MAX_PAUSE),
    ):
        if body.get(key) not in (None, ""):
            found[key] = max(low, min(high, float(body[key])))
    return found


def sample_js(options: dict[str, Any]) -> str:
    """The script that says the sample sentence with the voice, speed, pitch and model of the Settings form."""
    return f"lrVoice.sample({json.dumps(SAMPLE_TEXT)}, {json.dumps(options)})"


def serve_speak() -> None:
    """Add the ``/api/speak`` route: ``{"text": ...}`` in, an MP3 recording out (called once when the app starts)."""

    @app.post(ROUTE)
    async def speak(request: Request) -> Response:
        speech = speech_module()
        if speech is None or not speech.enabled:
            return JSONResponse(
                {"error": "Speech is switched off (Settings > Modules)."}, status_code=409
            )
        try:
            body = await request.json()
            text = str(body.get("text", "")) if isinstance(body, dict) else ""
            overrides = _overrides(body if isinstance(body, dict) else {})
            gaps = {k: overrides.pop(k) for k in ("pause", "paragraph_pause") if k in overrides}
        except (ValueError, TypeError):
            return JSONResponse({"error": "That was not a request to speak."}, status_code=400)
        if len(text) > MAX_SPEAK_CHARS:
            return JSONResponse(
                {"error": "That is too much to read in one piece."}, status_code=413
            )
        try:
            audio = await speech.speak(text, **overrides)
        except SpeechError as error:
            return JSONResponse({"error": str(error)}, status_code=422)
        except Exception:  # a failed reading must never take the page down
            log.exception("Reading aloud failed")
            return JSONResponse({"error": "Reading aloud failed (see the log)."}, status_code=500)
        rate = speech.rate_for(overrides.get("pitch"))
        gap = speech.gap_for(text.endswith(PARAGRAPH_END), **gaps)
        return Response(
            audio,
            media_type="audio/mpeg",
            headers={RATE_HEADER: f"{rate:.4f}", GAP_HEADER: f"{gap:.3f}"},
        )


def reading_enabled() -> bool:
    """Is the Speech module on? (The speaker buttons only show then.)"""
    speech = speech_module()
    return speech is not None and speech.enabled
