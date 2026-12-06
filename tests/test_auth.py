"""The optional web password: the small pieces, then the whole login flow in a running page."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User
from starlette.middleware import Middleware

from citraia.webui import auth
from citraia.webui.auth import (
    LoginThrottle,
    load_or_create_secret,
    password_ok,
    safe_redirect,
)


def test_only_the_exact_password_is_accepted():
    assert password_ok("hunter2", "hunter2")
    assert not password_ok("hunter", "hunter2")
    assert not password_ok("", "hunter2")
    assert password_ok("pässwörd", "pässwörd")  # non-ASCII works too


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/chat/5", "/chat/5"),
        ("/?x=1&y=2", "/?x=1&y=2"),
        (None, "/"),
        ("", "/"),
        ("https://evil.example", "/"),
        ("//evil.example", "/"),
        ("/\\evil.example", "/"),
        ("/ok\nSet-Cookie: x=1", "/"),
        ("evil", "/"),
    ],
)
def test_after_login_you_can_only_be_sent_to_a_page_on_this_site(target, expected):
    assert safe_redirect(target) == expected


def test_the_signing_secret_is_made_once_and_then_reused(tmp_path: Path):
    first = load_or_create_secret(tmp_path / "data")  # the folder does not exist yet
    second = load_or_create_secret(tmp_path / "data")

    assert first == second and len(first) >= 40
    assert (tmp_path / "data" / "session_secret").read_text(encoding="utf-8") == first


def test_five_wrong_passwords_lock_an_address_out_for_a_while_then_it_may_try_again():
    now = [100.0]
    throttle = LoginThrottle(max_failures=5, lockout_seconds=30, clock=lambda: now[0])

    for _ in range(4):
        throttle.record_failure("1.2.3.4")
    assert throttle.seconds_locked("1.2.3.4") == 0
    throttle.record_failure("1.2.3.4")
    assert throttle.seconds_locked("1.2.3.4") == 30
    assert throttle.seconds_locked("5.6.7.8") == 0  # someone else is not affected

    now[0] += 12
    assert throttle.seconds_locked("1.2.3.4") == 18
    now[0] += 19
    assert throttle.seconds_locked("1.2.3.4") == 0


def test_a_correct_password_clears_the_count_of_wrong_ones():
    throttle = LoginThrottle(max_failures=3, lockout_seconds=30, clock=lambda: 0.0)

    throttle.record_failure("a")
    throttle.record_failure("a")
    throttle.record_success("a")
    throttle.record_failure("a")
    throttle.record_failure("a")

    assert throttle.seconds_locked("a") == 0  # two, not four, wrong tries in a row


# --- the flow in a running page -----------------------------------------------------------------------------------------------


async def test_without_the_password_you_are_sent_to_the_login_page_and_with_it_you_get_in(
    user: User, monkeypatch
):
    monkeypatch.setattr(auth, "_penalty", _no_wait)  # a wrong guess normally costs a second
    # In the real app, ui.run() adds NiceGUI's own middleware *after* ours, which puts ours inside it (it needs the
    # request tracking NiceGUI sets up). The test fixture has already run ui.run(), so add ours innermost by hand.
    monkeypatch.setattr(
        auth.app, "add_middleware", lambda cls: auth.app.user_middleware.append(Middleware(cls))
    )
    monkeypatch.setattr(
        auth.app, "middleware_stack", None
    )  # make Starlette rebuild its chain with ours in it

    @ui.page("/")
    def home() -> None:
        ui.label("The secret home page")

    auth.install_login("open sesame")

    await user.open("/")
    await user.should_see(marker="login-password")
    await user.should_see(marker="login-brand")  # the logo and name above the password box
    await user.should_not_see("The secret home page")

    user.find(marker="login-password").type("wrong").trigger("keydown.enter")
    await user.should_see("Wrong password.")

    user.find(marker="login-password").type("open sesame").trigger("keydown.enter")
    await user.should_see("The secret home page")


async def _no_wait() -> None:
    return None


# --- logging out --------------------------------------------------------------------------------------------------------------
# These look the module up fresh (not the one imported at the top): the web-UI tests reload the app's modules, and the page
# under test reads the login flag from the reloaded one.


def _live_auth():
    return importlib.import_module("citraia.webui.auth")


async def test_there_is_no_log_out_button_when_no_password_is_set(user: User, web, monkeypatch):
    monkeypatch.setattr(_live_auth(), "_login_installed", False)

    await user.open("/")
    await user.should_see(marker="settings")  # the page is up

    await user.should_not_see(marker="logout")


async def test_log_out_ends_the_login_and_asks_for_the_password_again(user: User, web, monkeypatch):
    live = _live_auth()
    monkeypatch.setattr(
        live, "_login_installed", False
    )  # install_login turns it on, as in the real app
    monkeypatch.setattr(live, "_penalty", _no_wait)
    monkeypatch.setattr(
        live.app, "add_middleware", lambda cls: live.app.user_middleware.append(Middleware(cls))
    )
    monkeypatch.setattr(live.app, "middleware_stack", None)
    live.install_login("open sesame")

    await user.open("/")
    user.find(marker="login-password").type("open sesame").trigger("keydown.enter")
    await user.should_see(marker="logout")  # logged in: the app is showing, with its Log out button

    user.find(marker="logout").click()

    await user.should_see(marker="login-password")  # back at the login page
    await user.open("/")
    await user.should_see(marker="login-password")  # and the app is closed to this browser again
    await user.should_not_see(marker="settings")
