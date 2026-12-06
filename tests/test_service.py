"""``citraia-web service``: the files it writes and the commands it runs, with fakes (no systemd is touched)."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from citraia.webui import service
from citraia.webui.service import ServiceOptions, build_env, build_unit, read_saved_password


class FakeSystem:
    """Stands in for ``systemctl`` and ``loginctl``: remembers every command and answers like a healthy system."""

    def __init__(self, *, active: str = "active", linger_works: bool = True) -> None:
        self.commands: list[list[str]] = []
        self.active = active
        self.linger_works = linger_works

    def __call__(self, command):
        self.commands.append(list(command))
        text, code = "", 0
        if command[:1] == ["loginctl"] and not self.linger_works:
            code = 1
        if command[-2:-1] == ["is-active"] or "is-active" in command:
            text = self.active + "\n"
        return subprocess.CompletedProcess(command, code, stdout=text, stderr="")

    def ran(self, *words: str) -> bool:
        return any(all(w in c for w in words) for c in self.commands)


class Answers:
    """Typed answers for the password prompts, in order."""

    def __init__(self, *answers: str) -> None:
        self.left = list(answers)
        self.asked: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.left.pop(0)


@pytest.fixture(autouse=True)
def fake_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private config folder, a Linux with systemctl, nothing listening on the port, and no stray password."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("CITRAIA_PASSWORD", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    real_which = service.shutil.which
    monkeypatch.setattr(
        service.shutil,
        "which",
        lambda name: (
            "/home/me/.local/bin/citraia-web"
            if name == "citraia-web"
            else ("/usr/bin/systemctl" if name == "systemctl" else real_which(name))
        ),
    )
    monkeypatch.setattr(service, "port_taken", lambda port: False)
    return tmp_path / "config"


def install(system: FakeSystem, answers: Answers, *arguments: str, say=None, **keywords) -> int:
    lines: list[str] = [] if say is None else say
    code = service.main(
        ["install", *arguments],
        run=system,
        ask=answers,
        say=lines.append,
        interactive=False,
        wait=lambda seconds: None,
        environ={},
        **keywords,
    )
    install.lines = lines  # type: ignore[attr-defined]
    return code


# --- the text of the two files -----------------------------------------------------------------------------------------------


def test_the_unit_file_starts_the_web_ui_without_a_browser_and_reads_the_password_file():
    unit = build_unit(
        ["/home/me/.local/bin/citraia-web"],
        ServiceOptions(port=8090),
        Path("/home/me/.config/citraia.env"),
        "/home/me/.local/bin:/usr/bin",
    )

    assert (
        "ExecStart=/home/me/.local/bin/citraia-web --no-browser --host 0.0.0.0 --port 8090\n"
        in unit
    )
    assert "EnvironmentFile=-/home/me/.config/citraia.env\n" in unit
    assert "Environment=PATH=/home/me/.local/bin:/usr/bin\n" in unit
    assert "Restart=on-failure" in unit
    assert "WantedBy=default.target" in unit


def test_local_only_listens_on_this_computer_and_options_are_passed_on():
    unit = build_unit(
        ["/x/citraia-web"],
        ServiceOptions(
            network=False, data_dir="/data/my citraia", base_url="http://lemon:13305/v1/"
        ),
        Path("/x/env"),
        "/usr/bin",
    )

    assert "--host 127.0.0.1" in unit
    assert (
        '--data-dir "/data/my citraia"' in unit
    )  # a space means the path has to be quoted for systemd
    assert "--base-url http://lemon:13305/v1/" in unit


def test_percent_and_dollar_signs_in_a_path_mean_themselves_to_systemd():
    unit = build_unit(["/odd%dir/$HOME/citraia-web"], ServiceOptions(), Path("/x/env"), "/usr/bin")

    assert "ExecStart=/odd%%dir/$$HOME/citraia-web" in unit


@pytest.mark.parametrize(
    "password", ["plain", "with space", 'say "hi"', "back\\slash", "#hash $dollar %percent", "ünï"]
)
def test_the_password_file_round_trips_whatever_characters_are_in_it(password: str, tmp_path: Path):
    path = tmp_path / "citraia.env"
    path.write_text(build_env(password), encoding="utf-8")

    assert read_saved_password(path) == password
    assert build_env(password).count("\n") == 1  # one line, so systemd reads it as one setting


# --- install -------------------------------------------------------------------------------------------------------------------


def test_install_writes_a_private_password_file_and_the_unit_then_starts_the_service(
    fake_linux: Path,
):
    system = FakeSystem()
    answers = Answers("a long secret", "a long secret")

    code = install(system, answers, "--network")

    env = fake_linux / "citraia.env"
    unit = fake_linux / "systemd" / "user" / "citraia.service"
    assert code == 0
    assert read_saved_password(env) == "a long secret"
    if os.name == "posix":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600  # only the owner can read it
    assert "--host 0.0.0.0" in unit.read_text(encoding="utf-8")
    assert system.commands[:1] == [["systemctl", "--user", "show-environment"]]
    assert (
        system.ran("daemon-reload")
        and system.ran("enable", "citraia")
        and system.ran("restart", "citraia")
    )
    assert system.ran("loginctl", "enable-linger")
    assert "Citraia is running as a service" in "\n".join(install.lines)  # type: ignore[attr-defined]


def test_the_password_is_asked_twice_and_a_mismatch_asks_again():
    system = FakeSystem()
    answers = Answers("first try", "different", "second try", "second try")

    assert install(system, answers, "--network") == 0

    assert len(answers.asked) == 4
    assert "did not match" in "\n".join(install.lines)  # type: ignore[attr-defined]


def test_a_network_service_will_not_install_without_a_password(fake_linux: Path):
    system = FakeSystem()

    code = install(system, Answers("", "", ""), "--network")

    assert code == 1
    assert not (fake_linux / "systemd").exists()  # nothing was written
    assert not system.ran("enable")


def test_a_computer_only_service_may_have_no_password(fake_linux: Path):
    system = FakeSystem()

    code = install(system, Answers(""), "--local-only")

    assert code == 0
    assert not (fake_linux / "citraia.env").exists()
    assert "--host 127.0.0.1" in (fake_linux / "systemd" / "user" / "citraia.service").read_text(
        encoding="utf-8"
    )


def test_the_password_in_the_environment_is_used_without_asking(fake_linux: Path):
    system = FakeSystem()
    answers = Answers()
    lines: list[str] = []

    code = service.main(
        ["install", "--network"],
        run=system,
        ask=answers,
        say=lines.append,
        interactive=False,
        wait=lambda seconds: None,
        environ={"CITRAIA_PASSWORD": "from the shell"},
    )

    assert code == 0
    assert answers.asked == []
    assert read_saved_password(fake_linux / "citraia.env") == "from the shell"


def test_installing_again_keeps_the_saved_password_when_enter_is_pressed(fake_linux: Path):
    install(FakeSystem(), Answers("keep me", "keep me"), "--network")

    code = install(FakeSystem(), Answers(""), "--network", "--port", "8123")

    assert code == 0
    assert read_saved_password(fake_linux / "citraia.env") == "keep me"
    assert "--port 8123" in (fake_linux / "systemd" / "user" / "citraia.service").read_text(
        encoding="utf-8"
    )


def test_without_a_person_to_ask_and_no_choice_given_it_stays_on_this_computer(fake_linux: Path):
    install(FakeSystem(), Answers(""))

    assert "--host 127.0.0.1" in (fake_linux / "systemd" / "user" / "citraia.service").read_text(
        encoding="utf-8"
    )


def test_the_question_about_the_network_is_asked_when_there_is_a_person():
    asked: list[str] = []

    def answer(prompt: str) -> str:
        asked.append(prompt)
        return "y"

    code = service.main(
        ["install"],
        run=FakeSystem(),
        ask=Answers("pw", "pw"),
        ask_line=answer,
        say=lambda text: None,
        interactive=True,
        wait=lambda seconds: None,
        environ={},
    )

    assert code == 0
    assert len(asked) == 1 and "network" in asked[0]


def test_a_port_that_is_taken_stops_a_first_install(
    monkeypatch: pytest.MonkeyPatch, fake_linux: Path
):
    monkeypatch.setattr(service, "port_taken", lambda port: True)

    code = install(FakeSystem(), Answers("pw", "pw"), "--network")

    assert code == 1
    assert "already in use" in "\n".join(install.lines)  # type: ignore[attr-defined]
    assert not (fake_linux / "systemd").exists()


def test_a_service_that_does_not_start_is_reported_with_the_way_to_see_why():
    code = install(FakeSystem(active="failed"), Answers("pw", "pw"), "--network")

    assert code == 1
    assert "journalctl --user -u citraia" in "\n".join(install.lines)  # type: ignore[attr-defined]


def test_failing_to_allow_running_when_logged_out_is_a_warning_not_a_failure():
    code = install(FakeSystem(linger_works=False), Answers("pw", "pw"), "--network")

    assert code == 0
    assert "loginctl enable-linger" in "\n".join(install.lines)  # type: ignore[attr-defined]


def test_it_says_so_where_there_is_no_systemd(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "platform", "win32")

    code = install(FakeSystem(), Answers("pw", "pw"), "--network")

    assert code == 1
    assert "Linux" in "\n".join(install.lines)  # type: ignore[attr-defined]


# --- uninstall, restart, status -------------------------------------------------------------------------------------------------


def test_uninstall_stops_the_service_and_removes_both_files(fake_linux: Path):
    install(FakeSystem(), Answers("pw", "pw"), "--network")
    system = FakeSystem()
    lines: list[str] = []

    code = service.main(["uninstall"], run=system, say=lines.append)

    assert code == 0
    assert not (fake_linux / "citraia.env").exists()
    assert not (fake_linux / "systemd" / "user" / "citraia.service").exists()
    assert system.ran("disable", "--now", "citraia")
    assert system.ran("daemon-reload")
    assert any("untouched" in line for line in lines)


def test_uninstall_with_nothing_installed_just_says_so():
    system = FakeSystem()
    lines: list[str] = []

    assert service.main(["uninstall"], run=system, say=lines.append) == 0

    assert not system.ran("disable")
    assert "no Citraia service" in lines[0]


def test_restart_and_status_run_the_matching_command():
    system = FakeSystem()

    service.main(["restart"], run=system, say=lambda text: None)
    service.main(["status"], run=system, say=lambda text: None)

    assert system.ran("restart", "citraia")
    assert system.ran("status", "citraia", "--no-pager")


def test_the_web_command_hands_service_over_to_this_module(monkeypatch: pytest.MonkeyPatch):
    from citraia.webui import app as web_app

    seen: list[list[str]] = []

    def fake_main(arguments):
        seen.append(list(arguments))
        return 0

    monkeypatch.setattr(service, "main", fake_main)

    with pytest.raises(SystemExit) as stop:
        web_app.main(["service", "status"])

    assert stop.value.code == 0
    assert seen == [["status"]]
