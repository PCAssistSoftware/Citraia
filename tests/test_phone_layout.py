"""On a phone the message box takes the whole width and the buttons sit under it (the rule is CSS, so the test checks
that the page carries the classes the rule needs and that the rule is in the stylesheet)."""

from __future__ import annotations

from nicegui.testing import User

from citraia.webui.context import AppContext
from citraia.webui.styles import CSS
from tests.conftest import elements


async def test_the_message_row_carries_the_classes_the_phone_rule_needs(
    user: User, web: AppContext
):
    await user.open("/")
    await user.should_see(marker="message-input")

    (box,) = elements(user, "message-input")
    (send,) = elements(user, "send")
    assert "lr-composer-input" in box.classes
    assert "lr-composer-send" in send.classes
    row = box.parent_slot.parent
    assert "lr-composer" in row.classes


def test_the_stylesheet_wraps_the_row_on_narrow_screens():
    assert "@media (max-width: 599px)" in CSS
    for part in (
        ".lr-composer {",
        ".lr-composer .lr-composer-input {",
        ".lr-composer .lr-composer-send {",
    ):
        assert part in CSS
