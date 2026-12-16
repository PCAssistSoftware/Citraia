"""The assistant's face: an animated holographic lemon (or cat) that shows what the assistant is doing.

The avatar itself is a self-contained web page shown in an ``<iframe>``: ``assets/holo-lemon.html`` draws the lemons
(Citron is the default) and ``assets/holo-cat.html`` the cats. Both pages take the same messages
(``{"type": "state", "value": "thinking"}``), so all this module has to do is decide which message to send when:

* **listening** while you type,
* **thinking** from sending a message until the first words of the reply arrive, and while a tool runs,
* **speaking** while the reply streams in (the reply text is passed on, so the mouth moves with the words),
* **idle** otherwise, with the avatar's own little habits,
* **sleep** when no chat model is loaded, or after a few minutes with nothing happening.

A reply that finishes well makes the avatar happy for a moment; one that fails makes it annoyed.

The decisions live in ``AvatarBrain``, which only calls a ``send`` function, so they can be tested without a browser.
``Avatar`` is the screen part: the iframe, and the timers that drive the brain.

Python ideas used here:

* ``Literal`` types for the small fixed sets of states and moods.
* Dependency injection: the brain is given ``send`` and ``clock`` functions instead of reaching for the screen and the
  system clock, which is what makes it easy to test.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from nicegui import app, ui

from citraia.chats import ToolStarted
from citraia.lemonade import ReasoningDelta, TextDelta

log = logging.getLogger(__name__)

type AvatarState = Literal["idle", "listening", "thinking", "speaking", "sleep"]
type Mood = Literal["neutral", "happy", "curious", "annoyed"]

ASSETS = Path(__file__).parent / "assets"
URL_PREFIX = "/avatar"
LEMON_PAGE = "holo-lemon.html"
CAT_PAGE = "holo-cat.html"

# The avatars offered in Settings, lemons first. (The cat page also has a plain "classic" cat, kept but not offered.)
LEMONS = {
    "citron": "Citron",
    "zest": "Agent Zest",
    "peel": "Mr Peel",
    "rind": "Inspector Rind",
    "lemotron": "Lemotron",
    "lemi": "Lemi",
}
CATS = {"genie": "Genie", "jess": "Jess", "sid": "Sid"}
FIGURES = {**LEMONS, **{name: f"{title} (cat)" for name, title in CATS.items()}}
DEFAULT_FIGURE = "citron"
STYLES = {"solid": "Solid (turns to a wireframe while asleep)", "wire": "Wireframe"}
POSITIONS = {"left": "Top of the chat list (left)", "right": "Top of the stats panel (right)"}

SLEEP_AFTER_SECONDS = 300  # nothing happening for this long: the avatar goes to sleep
# The page is told its state again this often. A message is sent once, when the state changes, so one that a browser
# drops (a tab in the background, a connection that wobbled) would otherwise leave the picture wrong until the next change.
REMIND_SECONDS = 15
LISTEN_SECONDS = 4.0  # after the last key press, back to idle
DICTATION_TAIL_SECONDS = 1.0  # after the microphone goes off, the avatar listens a moment longer
MOOD_SECONDS = 6.0  # how long a happy or annoyed look lasts
TALK_AFTER_SECONDS = 2.5  # the mouth keeps going this long after the reply has arrived, then stops
# A reply that is read aloud ends when the voice does. If the page never says so (a browser that dropped the message),
# the avatar stops waiting after this long with no sound.
VOICE_WAIT_SECONDS = 60.0
ZOOM = 1.1  # the avatar a little larger in its box: with no caption, the ring (and a lemon's arms and legs) still fit
TEXT_SPEED = (
    45  # characters per second the mouth follows (the page's own default is a slow reading pace)
)


def serve_avatar() -> None:
    """Serve the avatar pages at ``/avatar`` (called once when the app starts)."""
    app.add_static_files(URL_PREFIX, ASSETS)


def avatar_url(figure: str, style: str = "solid") -> str:
    """The page address for one avatar. Solid is the pages' own default, so only the wireframe look is asked for."""
    page = CAT_PAGE if figure in CATS else LEMON_PAGE
    url = f"{URL_PREFIX}/{page}?debug=0&label=0&zoom={ZOOM}&cat={figure}&cps={TEXT_SPEED}"
    return url + "&style=wire" if style == "wire" else url


class IdleSince:
    """When the app last had anything happen (a key press, a reply), as a time.

    One of these is shared by every page of the running app. A page that is reloaded (the connection dropped
    overnight, a computer woke up, a tab was refreshed) starts a brand-new avatar, and without this it would start
    awake with a full five minutes ahead of it, however long the app had really been quiet. With it, a reloaded page
    knows how long it has been idle, and goes straight back to sleep. The time is wall-clock time, so a computer
    that was asleep part of the night counts that time too.
    """

    def __init__(self) -> None:
        self.at: float | None = None


APP_IDLE = IdleSince()  # the one the real pages share


class AvatarBrain:
    """Decides what the avatar should be doing; ``send`` passes each message on to the page."""

    def __init__(
        self,
        send: Callable[[dict[str, Any]], None],
        clock: Callable[[], float] = time.time,
        idle: IdleSince | None = None,
    ) -> None:
        self._send = send
        self._clock = clock
        self._idle = idle if idle is not None else IdleSince()
        self.state: AvatarState = "idle"
        self.mood: Mood = "neutral"
        self.busy = False  # a reply is being worked on
        self.job_active = False  # a scheduled job is running (its work is not a reply on this page)
        self.model_ready = (
            True  # a chat model is loaded (unknown counts as yes until a check says otherwise)
        )
        if self._idle.at is None:  # a brand-new app: its quiet time starts now
            self._touch()
        else:
            log.info(
                "Avatar page opened; the app has been quiet for %.0f s",
                self._clock() - self._idle.at,
            )
        self._listening_until = 0.0
        self._mood_until = 0.0
        self._stop_talk_at = 0.0
        self._text = ""  # reply text not yet passed to the page
        # Reading aloud: the voice, not the text, moves the mouth. ``voiced`` is set by the page while a reply is being
        # read; ``audio_playing`` is true from the first sound to the last.
        self.voiced = False
        self.audio_playing = False
        self._voice_deadline = 0.0
        # Dictation: while the microphone is on, the avatar listens, and the page sends how loud the room is.
        self.dictating = False

    # --- what happened ---------------------------------------------------------------------------------------

    def typing(self) -> None:
        """A key was pressed in the message box."""
        self._touch()
        if self.busy or not self.model_ready:
            return
        self._listening_until = self._clock() + LISTEN_SECONDS
        self._set_state("listening")

    def dictation_started(self) -> None:
        """The microphone was switched on: the avatar listens for as long as it stays on."""
        self.dictating = True
        self.typing()

    def dictation_ended(self) -> None:
        """The microphone was switched off: listening ends a moment later, as it does after typing."""
        self.dictating = False
        self._touch()
        self._listening_until = self._clock() + DICTATION_TAIL_SECONDS

    @property
    def levels_wanted(self) -> bool:
        """Whether the microphone's loudness should move the avatar: only while it listens, not while it works
        or speaks (it would fight the mouth)."""
        return (
            self.dictating
            and self.model_ready
            and not self.busy
            and not self.job_active
            and not self.voiced
            and not self.audio_playing
            and self.state == "listening"
        )

    def turn_started(self) -> None:
        """A message was sent: think until the first words arrive."""
        self.busy = True
        self._touch()
        self._text = ""
        self._stop_talk_at = 0.0
        self._send({"type": "textStop"})
        self._set_mood("neutral")
        self._set_state("thinking")

    def on_event(self, event: object) -> None:
        """One event from the conversation while the reply arrives."""
        match event:
            case TextDelta(text=piece):
                if self.voiced:
                    return  # the voice moves the mouth; the avatar speaks when the first sound plays
                self._text += piece  # passed on in batches by ``tick``
                self.state = "speaking"  # the page switches itself when the first text arrives
            case ReasoningDelta() | ToolStarted():
                if self.voiced and self.audio_playing:
                    return  # still speaking what came before: keep the mouth going
                self.flush()
                if self.state == "speaking":
                    self._send({"type": "textStop"})
                self._set_state("thinking")

    def turn_finished(self, *, ok: bool) -> None:
        """The reply is complete (``ok``), or failed."""
        self.busy = False
        self._touch()
        self.flush()
        if ok and self.voiced:
            # The words are still being spoken: the voice ending, not a timer, stops the mouth.
            self._voice_deadline = self._clock() + VOICE_WAIT_SECONDS
            self._set_mood("happy")
        elif ok:
            self._send({"type": "textEnd"})
            self._stop_talk_at = self._clock() + TALK_AFTER_SECONDS
            self._set_mood("happy")
        else:
            self.voiced = False
            self._send({"type": "textStop"})
            self._set_state("idle")
            self._set_mood("annoyed")
        self._mood_until = self._clock() + MOOD_SECONDS

    def turn_stopped(self) -> None:
        """The Stop button."""
        self.busy = False
        self.voiced = False
        self._touch()
        self._text = ""
        self._send({"type": "textStop"})
        self._set_state("idle")

    def voice_started(self) -> None:
        """Sound has begun to play: the avatar speaks (the page sends the loudness, which moves the mouth)."""
        self.audio_playing = True
        self._touch()
        self._set_state("speaking")

    def voice_ended(self) -> None:
        """The reading is over (finished, stopped or failed)."""
        self.audio_playing = False
        self.voiced = False
        self._voice_deadline = 0.0
        self._touch()
        if self.busy:
            if self.state == "speaking":
                self._set_state("thinking")
        elif self.job_active:
            self._set_state("thinking")
        elif self.state in ("speaking", "thinking"):
            self._set_state("idle")

    def job_running(self, running: bool) -> None:
        """A scheduled job is running (or has just ended). Called every second or so by the page.

        The work of a job never passes through this page's own replies, so without this the avatar slept through it:
        it saw no key presses and no reply, and a job only loads its model when it starts, so even the "model ready"
        check said nothing. While a job runs the avatar is awake and thinking, and the job counts as activity, so it
        does not doze off in the middle of one. When the job ends it goes back to idle and the quiet time starts again.
        """
        if running:
            self._touch()
            if not self.job_active:
                self.job_active = True
                if not self.busy and self.state in ("sleep", "idle", "listening"):
                    self._set_state("thinking")
        elif self.job_active:
            self.job_active = False
            self._touch()
            if not self.busy and self.state == "thinking":
                self._set_state("idle")

    def set_model_ready(self, ready: bool) -> None:
        """Whether a chat model is loaded: with none, the avatar sleeps."""
        self.model_ready = ready
        if self.busy or self.job_active:
            return  # sending a message (or starting a job) loads the model; the work decides the state
        if not ready:
            self._set_state("sleep")
        elif self.state == "sleep" and not self._sleepy():
            self._set_state("idle")

    # --- time passing ----------------------------------------------------------------------------------------

    def tick(self) -> None:
        """Called a few times a second: pass on new text, and end listening, moods, talking and wakefulness."""
        self.flush()
        now = self._clock()
        if self._voice_deadline and now >= self._voice_deadline and not self.audio_playing:
            self.voice_ended()  # the page never said the reading ended: stop waiting for it
        if self._stop_talk_at and now >= self._stop_talk_at:
            self._stop_talk_at = 0.0
            self._send({"type": "textStop"})
            self._set_state("idle")
        if self.dictating:
            # Still dictating (live dictation carries on while a reply is written): back to listening when free.
            self._listening_until = now + LISTEN_SECONDS
            if (
                self.state == "idle"
                and self.model_ready
                and not (self.busy or self.job_active or self.voiced or self.audio_playing)
            ):
                self._set_state("listening")
        elif self.state == "listening" and now >= self._listening_until:
            self._set_state("idle")
        if self.mood != "neutral" and now >= self._mood_until:
            self._set_mood("neutral")
        if self.job_active and not self.busy and self.state == "idle":
            self._set_state(
                "thinking"
            )  # back from listening or a mood while the job is still going
        if (
            not self.busy
            and not self.job_active
            and self.state == "idle"
            and (not self.model_ready or self._sleepy())
        ):
            self._set_state("sleep")

    def flush(self) -> None:
        if self._text:
            self._send({"type": "text", "value": self._text})
            self._text = ""

    def resend(self) -> None:
        """Tell a freshly loaded page the current state and mood."""
        self._send({"type": "state", "value": self.state})
        self._send({"type": "mood", "value": self.mood})

    # --- helpers ---------------------------------------------------------------------------------------------

    def _touch(self) -> None:
        """Something happened (a key, a reply): the quiet time starts again."""
        self._idle.at = self._clock()

    def _sleepy(self) -> bool:
        return self._idle.at is not None and self._clock() - self._idle.at >= SLEEP_AFTER_SECONDS

    def _set_state(self, state: AvatarState) -> None:
        if state != self.state:
            if "sleep" in (
                state,
                self.state,
            ):  # the log shows when it slept or woke, and why it may not have
                log.info(
                    "Avatar %s -> %s (quiet for %.0f s, chat model ready: %s)",
                    self.state,
                    state,
                    self._clock() - (self._idle.at or self._clock()),
                    self.model_ready,
                )
            self.state = state
            self._send({"type": "state", "value": state})

    def _set_mood(self, mood: Mood) -> None:
        if mood != self.mood:
            self.mood = mood
            self._send({"type": "mood", "value": mood})


class Avatar:
    """The avatar on screen: an iframe at the top of one of the side panels, driven by an ``AvatarBrain``."""

    def __init__(self, enabled: bool, cat: str, style: str = "solid") -> None:
        self.enabled = enabled
        self.cat = cat if cat in FIGURES else DEFAULT_FIGURE
        self.style = style if style in STYLES else "solid"
        self.brain = AvatarBrain(self._post, idle=APP_IDLE)
        self.root: ui.element | None = None
        self._frame: ui.element | None = None
        self._levels_on = False  # whether the page has been told to send the microphone's loudness

    def build(self) -> None:
        """Create the avatar in the current container (one of the panels)."""
        with ui.element("div").classes("lr-avatar").mark("avatar") as self.root:
            self._frame = ui.element("iframe").props(
                f'src="{avatar_url(self.cat, self.style)}" title="Assistant status"'
            )
        self.root.set_visibility(self.enabled)
        ui.timer(0.2, self._tick)
        # The page needs a moment to load before it can take messages: then tell it where things stand.
        ui.timer(2.0, self.brain.resend, once=True)
        ui.timer(REMIND_SECONDS, self.brain.resend)

    def move_to(self, container: ui.element) -> None:
        """Put the avatar at the top of the other panel. A browser reloads a moved iframe, so it is told the state again."""
        if self.root is not None and self.root.parent_slot is not None:
            if self.root.parent_slot.parent is container:
                return
            self.root.move(container, target_index=0)
            ui.timer(2.0, self.brain.resend, once=True)

    def apply(self, *, enabled: bool, cat: str, style: str = "solid") -> None:
        """New settings: show or hide, and change the avatar or its look."""
        was_enabled = self.enabled
        self.enabled = enabled
        if self.root is not None:
            self.root.set_visibility(enabled)
        changed = (cat in FIGURES and cat != self.cat) or (style in STYLES and style != self.style)
        if changed and self._frame is not None:
            self.cat = cat if cat in FIGURES else self.cat
            self.style = style if style in STYLES else self.style
            # A new address (not just a message): a lemon and a cat are different pages, and the page keeps this
            # avatar if it is ever reloaded.
            self._frame.props(f'src="{avatar_url(self.cat, self.style)}"')
            ui.timer(2.0, self.brain.resend, once=True)
        elif enabled and not was_enabled:
            self.brain.resend()  # messages are not sent while hidden: catch the page up

    def _tick(self) -> None:
        self.brain.tick()
        wanted = self.enabled and self.brain.levels_wanted
        if wanted != self._levels_on and self._frame is not None and not self._frame.is_deleted:
            self._levels_on = wanted
            self._frame.client.run_javascript(
                f"window.lrMic && lrMic.avatarLevels({json.dumps(wanted)})"
            )

    def _post(self, message: dict[str, Any]) -> None:
        if not self.enabled or self._frame is None or self._frame.is_deleted:
            return
        code = (
            f"(function(f){{if(f&&f.contentWindow)f.contentWindow.postMessage({json.dumps(message)},'*');}})"
            "(document.querySelector('.lr-avatar iframe'))"  # by class: the id NiceGUI gives it changed in version 4
        )
        self._frame.client.run_javascript(code)
