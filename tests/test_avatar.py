"""The assistant's cat: what it does when (the brain), and where it sits on the page (the settings)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from nicegui import ui
from nicegui.testing import User

from citraia.chats import ToolStarted
from citraia.lemonade import ReasoningDelta, TextDelta, ToolCall
from citraia.webui.avatar import (
    LISTEN_SECONDS,
    MOOD_SECONDS,
    SLEEP_AFTER_SECONDS,
    TALK_AFTER_SECONDS,
    Avatar,
    AvatarBrain,
    IdleSince,
)
from citraia.webui.context import AppContext
from tests.conftest import must
from tests.test_settings_sections import box, open_section, save, saved_settings


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def brain() -> tuple[AvatarBrain, list[dict[str, Any]], Clock]:
    sent: list[dict[str, Any]] = []
    clock = Clock()
    return AvatarBrain(sent.append, clock), sent, clock


def states(sent: list[dict[str, Any]]) -> list[str]:
    return [m["value"] for m in sent if m["type"] == "state"]


# --- the brain -------------------------------------------------------------------------------------------------------


def test_typing_makes_it_listen_until_you_pause():
    cat, sent, clock = brain()
    cat.typing()
    assert cat.state == "listening"
    clock.now += LISTEN_SECONDS + 0.1
    cat.tick()
    assert states(sent) == ["listening", "idle"]


def test_a_reply_goes_thinking_speaking_and_back_to_idle_happy():
    cat, sent, clock = brain()
    cat.turn_started()
    assert cat.state == "thinking"
    cat.on_event(ReasoningDelta("hmm"))
    cat.on_event(TextDelta("Hello "))
    cat.on_event(TextDelta("there."))
    cat.tick()
    assert {"type": "text", "value": "Hello there."} in sent  # batched, not one message per piece
    cat.turn_finished(ok=True)
    assert {"type": "textEnd"} in sent and cat.mood == "happy"
    clock.now += TALK_AFTER_SECONDS + 0.1
    cat.tick()
    assert cat.state == "idle"
    clock.now += MOOD_SECONDS
    cat.tick()
    assert cat.mood == "neutral"


def test_a_tool_step_goes_back_to_thinking():
    cat, sent, _ = brain()
    cat.turn_started()
    cat.on_event(TextDelta("Let me look that up."))
    cat.on_event(ToolStarted(ToolCall("1", "search", "{}")))
    assert cat.state == "thinking"
    assert {"type": "text", "value": "Let me look that up."} in sent  # said before the tool ran


def test_a_failed_reply_is_annoying_and_stop_goes_idle():
    cat, _, _ = brain()
    cat.turn_started()
    cat.turn_finished(ok=False)
    assert (cat.state, cat.mood) == ("idle", "annoyed")
    cat.turn_started()
    cat.turn_stopped()
    assert cat.state == "idle" and not cat.busy


def test_it_sleeps_while_no_model_is_loaded_and_wakes_when_one_is():
    cat, sent, _ = brain()
    cat.set_model_ready(False)
    assert cat.state == "sleep"
    cat.typing()  # no model: typing does not wake it
    assert cat.state == "sleep"
    cat.set_model_ready(True)
    assert states(sent) == ["sleep", "idle"]


def test_a_reply_in_progress_is_not_put_to_sleep_by_a_model_check():
    cat, _, _ = brain()
    cat.turn_started()
    cat.set_model_ready(False)  # Lemonade is loading the model for this very reply
    assert cat.state == "thinking"


def test_it_dozes_off_after_a_quiet_spell_and_typing_wakes_it():
    cat, _, clock = brain()
    clock.now += SLEEP_AFTER_SECONDS + 1
    cat.tick()
    assert cat.state == "sleep"
    cat.typing()
    assert cat.state == "listening"


def test_a_page_that_reloads_after_a_long_quiet_spell_starts_asleep_not_awake():
    # The connection dropped overnight, so the page reloaded and got a brand-new avatar. It must know the app has been
    # quiet for hours, not start awake with a fresh five minutes.
    idle = IdleSince()
    clock = Clock()
    first = AvatarBrain([].append, clock, idle)
    first.typing()  # the last thing that happened
    clock.now += 8 * 3600  # a night passes
    second = AvatarBrain([].append, clock, idle)  # the reloaded page
    second.tick()
    assert second.state == "sleep"
    second.typing()  # and a key wakes it, as ever
    assert second.state == "listening"


def test_a_page_reloaded_soon_after_something_happened_stays_awake_and_pages_share_activity():
    idle = IdleSince()
    clock = Clock()
    one = AvatarBrain([].append, clock, idle)
    clock.now += SLEEP_AFTER_SECONDS - 10
    other_tab = AvatarBrain([].append, clock, idle)
    other_tab.typing()  # typing in one tab counts for every tab
    clock.now += 20
    one.tick()
    assert one.state == "idle"  # only 20 s since the key press, though 290 s since it was made


def test_a_brand_new_app_starts_its_quiet_time_now():
    clock = Clock()
    cat = AvatarBrain([].append, clock, IdleSince())
    cat.tick()
    assert cat.state == "idle"


def test_messages_to_the_page_find_the_avatar_by_class_not_by_nicegui_id():
    """NiceGUI 4 renamed its element ids (c12 became ng-12): looking the avatar up by id silently stopped every message."""
    sent: list[str] = []
    frame = SimpleNamespace(
        is_deleted=False, id=12, client=SimpleNamespace(run_javascript=sent.append)
    )
    avatar = Avatar(True, "citron")
    avatar._frame = cast(Any, frame)
    avatar._post({"type": "state", "value": "sleep"})
    (code,) = sent
    assert "querySelector('.lr-avatar iframe')" in code
    assert "getElementById" not in code and "12" not in code
    assert '"value": "sleep"' in code


def test_a_freshly_loaded_page_is_told_the_state_and_mood():
    cat, sent, _ = brain()
    cat.set_model_ready(False)
    sent.clear()
    cat.resend()
    assert sent == [{"type": "state", "value": "sleep"}, {"type": "mood", "value": "neutral"}]


# --- the page --------------------------------------------------------------------------------------------------------


def panel_of(element: ui.element) -> str:
    """Which side panel an element is in: 'left', 'right' or ''."""
    current: ui.element | None = element
    while current is not None:
        name = type(current).__name__
        if name == "LeftDrawer":
            return "left"
        if name == "RightDrawer":
            return "right"
        current = current.parent_slot.parent if current.parent_slot else None
    return ""


async def test_the_avatar_starts_at_the_top_left_and_settings_move_hide_and_change_it(
    user: User, web: AppContext
):
    await user.open("/")
    (avatar,) = user.find(marker="avatar").elements
    assert panel_of(avatar) == "left" and avatar.visible
    frame = avatar.default_slot.children[0]
    # Citron, the main lemon, in the solid look (the pages' own default, so not asked for).
    assert "holo-lemon.html" in frame.props["src"] and "cat=citron" in frame.props["src"]
    assert "style=" not in frame.props["src"] and "zoom=1.1" in frame.props["src"]

    await open_section(user, "interface")
    box(user, "settings-avatar-position").value = "right"
    box(user, "settings-avatar-cat").value = "sid"
    box(user, "settings-avatar-style").value = "wire"
    await save(user)

    assert panel_of(avatar) == "right"
    # A cat is on the other page.
    assert "holo-cat.html" in frame.props["src"] and "cat=sid" in frame.props["src"]
    assert "style=wire" in frame.props["src"]
    assert saved_settings(web)["ui"]["avatar_position"] == "right"
    assert saved_settings(web)["ui"]["avatar_style"] == "wire"

    await open_section(user, "interface")
    box(user, "settings-avatar-cat").value = "zest"
    box(user, "settings-avatar-style").value = "solid"
    await save(user)
    assert "holo-lemon.html" in frame.props["src"] and "cat=zest" in frame.props["src"]
    assert "style=" not in frame.props["src"]

    await open_section(user, "interface")
    box(user, "settings-avatar").value = False
    await save(user)
    assert not avatar.visible


def test_both_avatar_pages_ship_with_the_app_and_take_the_zoom_option():
    from citraia.webui.avatar import ASSETS, CATS, FIGURES, LEMONS

    assert list(FIGURES)[0] == "citron" and set(FIGURES) == set(LEMONS) | set(CATS)
    for page in ("holo-lemon.html", "holo-cat.html"):
        text = (ASSETS / page).read_text(encoding="utf-8")
        assert "num('zoom', 1)" in text and "* cfg.zoom" in text
        assert "Citraia" in text and "LemonRind" not in text
    lemon_page = (ASSETS / "holo-lemon.html").read_text(encoding="utf-8")
    for name in LEMONS:
        assert (
            f"  {name}: {{ name: '{name}'" in lemon_page
        )  # every lemon offered is drawn by the page


def test_an_old_settings_file_with_a_cat_still_loads_and_new_ones_default_to_citron():
    from citraia.config import UiSettings

    assert UiSettings().avatar_cat == "citron" and UiSettings().avatar_style == "solid"
    assert UiSettings.model_validate({"avatar_cat": "genie"}).avatar_cat == "genie"


# --- scheduled jobs --------------------------------------------------------------------------------------------------


def test_a_running_job_wakes_a_sleeping_avatar_and_it_thinks_until_the_job_ends():
    cat, sent, clock = brain()
    clock.now += SLEEP_AFTER_SECONDS + 1
    cat.tick()
    assert cat.state == "sleep"

    cat.job_running(True)
    assert cat.state == "thinking"

    clock.now += SLEEP_AFTER_SECONDS * 3  # a long job: no doze-off in the middle of it
    cat.job_running(True)
    cat.tick()
    assert cat.state == "thinking"

    cat.job_running(False)
    assert cat.state == "idle"
    assert states(sent) == ["sleep", "thinking", "idle"]


def test_the_model_check_does_not_put_a_job_to_sleep_while_it_loads_its_model():
    cat, _, _ = brain()
    cat.job_running(True)

    cat.set_model_ready(False)  # the job has not loaded its model yet
    cat.tick()

    assert cat.state == "thinking"


def test_a_job_that_ends_starts_a_fresh_quiet_spell_so_the_avatar_stays_awake_for_a_while():
    cat, _, clock = brain()
    clock.now += SLEEP_AFTER_SECONDS - 10
    cat.job_running(True)
    clock.now += 600
    cat.job_running(False)
    cat.tick()

    assert cat.state == "idle"
    clock.now += SLEEP_AFTER_SECONDS + 1
    cat.tick()
    assert cat.state == "sleep"


def test_a_job_does_not_interrupt_a_reply_being_written_on_the_page():
    cat, _, _ = brain()
    cat.turn_started()
    cat.on_event(TextDelta("hello"))

    cat.job_running(True)

    assert cat.state == "speaking"


def test_typing_during_a_job_listens_and_then_goes_back_to_thinking():
    cat, _, clock = brain()
    cat.job_running(True)
    cat.typing()
    assert cat.state == "listening"

    clock.now += LISTEN_SECONDS + 0.1
    cat.tick()

    assert cat.state == "thinking"


# --- listening while the microphone is on ------------------------------------------------------------------------------


def test_the_avatar_listens_for_as_long_as_the_microphone_is_on():
    cat, sent, clock = brain()
    cat.dictation_started()
    assert cat.state == "listening" and cat.levels_wanted
    clock.now += LISTEN_SECONDS * 5  # far longer than the pause after a key press
    cat.tick()
    assert cat.state == "listening"

    cat.dictation_ended()
    assert not cat.levels_wanted
    cat.tick()
    assert cat.state == "listening"  # a moment longer
    clock.now += 1.1
    cat.tick()
    assert states(sent) == ["listening", "idle"]


def test_the_microphones_loudness_is_not_wanted_while_it_thinks_or_speaks():
    cat, _, clock = brain()
    cat.dictation_started()
    cat.turn_started()  # live dictation can go on while the reply is written
    assert cat.state == "thinking" and not cat.levels_wanted
    cat.voiced = True
    cat.voice_started()
    assert cat.state == "speaking" and not cat.levels_wanted
    cat.voice_ended()
    cat.turn_finished(ok=True)
    clock.now += 3.0  # the mouth stops a moment after the reply
    cat.tick()
    assert cat.state == "listening" and cat.levels_wanted  # still dictating: back to listening


def test_dictating_does_not_wake_an_avatar_with_no_model():
    cat, _, _ = brain()
    cat.set_model_ready(False)
    cat.dictation_started()
    assert cat.state == "sleep" and not cat.levels_wanted


async def test_the_page_tells_the_recorder_when_to_send_the_loudness(user: User):
    from nicegui import ui

    from citraia.webui.avatar import Avatar

    holder: dict[str, Avatar] = {}
    codes: list[str] = []

    @ui.page("/levels-test")
    def page() -> None:
        avatar = Avatar(True, "citron")
        avatar.build()
        holder["a"] = avatar

    await user.open("/levels-test")
    avatar = holder["a"]
    frame = must(avatar._frame)
    original = frame.client.run_javascript

    def record(code: str, **kw: Any) -> Any:
        codes.append(code)
        return original(code, **kw)

    frame.client.run_javascript = record  # type: ignore[method-assign, assignment]
    avatar.brain.dictation_started()
    avatar._tick()
    avatar._tick()  # said once, not every tick
    assert [c for c in codes if "avatarLevels" in c] == ["window.lrMic && lrMic.avatarLevels(true)"]
    avatar.brain.turn_started()  # the reply is being worked on: the loudness is no longer wanted
    avatar._tick()
    assert codes[-1] == "window.lrMic && lrMic.avatarLevels(false)"


def test_the_recorder_script_can_send_the_loudness_to_the_avatar():
    from citraia.webui.dictation import MIC_JS

    assert "avatarLevels" in MIC_JS and "createAnalyser" in MIC_JS
    assert MIC_JS.count("startMeter();") == 2  # both the plain and the live recorder
