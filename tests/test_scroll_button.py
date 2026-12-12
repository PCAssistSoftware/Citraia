"""The round button over a long chat that has been scrolled up (the behaviour itself lives in the page's script)."""

from __future__ import annotations

from citraia.webui.styles import CSS, JS


def test_the_page_script_adds_a_scroll_to_bottom_button_that_shows_only_when_scrolled_up():
    assert "lr-scroll-down" in JS
    assert "Scroll to the latest message" in JS  # its hover text and accessible name
    assert "away > 300" in JS  # shown only when well above the newest message
    assert ".lr-scroll-down.lr-scroll-down-on { display: flex; }" in CSS
    assert (
        "display: none" in CSS.split(".lr-scroll-down {", 1)[1].split("}", 1)[0]
    )  # hidden until needed
