"""Run the web UI in the background as a Linux service: ``citraia-web service install``.

A terminal that runs ``citraia-web`` stays busy for as long as the app runs, and closing it stops the app. systemd (the
program that starts everything on a Linux computer) can run Citraia for you instead: at boot, again if it ever stops
with an error, and with your terminal left free. This module does the steps the README used to list by hand:

* ``install`` asks for a password, writes it to a private file (only you can read it), writes the *unit file* (systemd's
  description of the program), starts it, and lets it run when nobody is logged in.
* ``uninstall`` stops it and removes those two files (your chats and settings are not touched).
* ``restart`` and ``status`` are short ways to run the matching ``systemctl`` command.

It is a *user* service: it needs no ``sudo`` and runs as you, with your own data folder and your own tools (such as
``npx`` for MCP servers).

Python ideas used here:

* Everything that touches the outside world (running ``systemctl``, asking for a password, the clock) is passed in as a
  parameter with a real default, so the tests can use fakes and never start anything.
* ``os.open`` with a file mode, to create the password file private from the very first byte (writing it first and
  restricting it afterwards would leave a moment when others could read it).
* ``getpass.getpass``: reads what you type without showing it.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import socket

# Security scanners flag any use of subprocess; here it only runs systemctl and loginctl with fixed arguments.
import subprocess  # nosec B404
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

SERVICE_NAME = "citraia"
UNIT_FILE = f"{SERVICE_NAME}.service"
ENV_FILE = f"{SERVICE_NAME}.env"
# The name of an environment variable, not a password (hence the scanner exemption).
PASSWORD_ENV = "CITRAIA_PASSWORD"  # nosec B105
# The address that means "every network interface": this is what lets a phone or another computer connect.
NETWORK_HOST = "0.0.0.0"  # nosec B104
LOCAL_HOST = "127.0.0.1"
BASIC_PATH = ("/usr/local/bin", "/usr/bin", "/bin")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
Asker = Callable[[str], str]


class ServiceError(Exception):
    """Something the person has to fix or know about (its message is shown as it is, with no traceback)."""


@dataclass(frozen=True)
class ServiceOptions:
    """What the service is told to do when it starts."""

    port: int = 8080
    network: bool = True  # listen on the network (needs a password) or on this computer only
    data_dir: str | None = None
    base_url: str | None = None
    https: bool = False  # serve over https:// with a certificate Citraia makes itself (the microphone needs it)


def config_home() -> Path:
    """Where per-user settings files live (``~/.config`` unless ``XDG_CONFIG_HOME`` says otherwise)."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def unit_path() -> Path:
    return config_home() / "systemd" / "user" / UNIT_FILE


def env_path() -> Path:
    return config_home() / ENV_FILE


# --- the two files ------------------------------------------------------------------------------------------------------------


def _quote_exec(word: str) -> str:
    """One word of an ``ExecStart`` line, as systemd reads it.

    systemd splits the line on spaces, understands double quotes and backslashes, and treats ``%`` and ``$`` as the
    start of a substitution, so those are doubled to mean themselves.
    """
    word = word.replace("%", "%%").replace("$", "$$")
    if word and not any(c in word for c in " \t\"'\\"):
        return word
    return '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'


def web_command() -> list[str]:
    """The command that starts the web UI: the installed ``citraia-web`` program, else this Python running the module."""
    found = shutil.which("citraia-web")
    if found:
        return [
            str(Path(found).absolute())
        ]  # the stable path (not followed through a link), so upgrades keep working
    return [str(Path(sys.executable).absolute()), "-m", "citraia.webui"]


def service_path() -> str:
    """The ``PATH`` the service gets. A service starts with a short one, so add the folders of the tools it will want.

    The folder holding the program itself comes first, then the folder that holds ``npx`` (MCP servers start with it,
    and when Node.js came from ``nvm`` or another place under the home folder it is not on the short default).
    """
    folders: list[str] = []
    for tool in (web_command()[0], shutil.which("npx")):
        if tool and (folder := str(Path(tool).absolute().parent)) not in folders:
            folders.append(folder)
    folders += [str(Path.home() / ".local" / "bin")]
    folders += BASIC_PATH
    return ":".join(dict.fromkeys(folders))  # in this order, each folder once


def build_unit(command: Sequence[str], options: ServiceOptions, env_file: Path, path: str) -> str:
    """The text of the unit file."""
    arguments = [
        *command,
        "--no-browser",
        "--host",
        NETWORK_HOST if options.network else LOCAL_HOST,
    ]
    arguments += ["--port", str(options.port)]
    if options.https:
        arguments += ["--https"]
    if options.data_dir:
        arguments += ["--data-dir", options.data_dir]
    if options.base_url:
        arguments += ["--base-url", options.base_url]
    exec_line = " ".join(_quote_exec(word) for word in arguments)
    path_setting = _quote_exec(f"PATH={path}")
    return (
        "[Unit]\n"
        "Description=Citraia\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        f"ExecStart={exec_line}\n"
        # The leading "-" means "no problem if the file is not there" (a computer-only service may have no password).
        f"EnvironmentFile=-{_quote_exec(env_file.as_posix())}\n"
        f"Environment={path_setting}\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def build_env(password: str) -> str:
    """The password file's text. Quoted, so spaces, ``#`` and similar in the password mean themselves."""
    return f'{PASSWORD_ENV}="' + password.replace("\\", "\\\\").replace('"', '\\"') + '"\n'


def read_saved_password(path: Path) -> str:
    """The password in a file written by :func:`build_env` ("" if there is none)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name.strip() == PASSWORD_ENV:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            return value
    return ""


def write_private(path: Path, text: str) -> None:
    """Write ``text`` to a file only its owner can read, created that way from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # a file that already exists keeps its old mode when opened again
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


# --- the password -------------------------------------------------------------------------------------------------------------


def yes(ask_line: Asker, question: str) -> bool:
    """A yes/no question where Enter means yes."""
    return ask_line(f"{question} [Y/n] ").strip().lower() not in ("n", "no")


def choose_password(
    network: bool,
    saved: str,
    *,
    interactive: bool,
    ask: Asker = getpass.getpass,
    ask_line: Asker = input,
    say: Callable[[str], None] = print,
    environ: os._Environ[str] | dict[str, str] | None = None,
) -> str:
    """Decide the password ("" means none).

    With a person at the keyboard, ask: keep the saved password (if there is one), else whether to use a password at
    all and, if so, what it is (typed twice, so a typo is caught). Nothing is taken from the environment then, because
    a variable left over in a shell would silently decide for the person.

    With nobody to ask (a script), use ``CITRAIA_PASSWORD`` if it is set, else the saved password. A service on the
    network will not install without one of those.
    """
    if not interactive:
        given = (os.environ if environ is None else environ).get(PASSWORD_ENV, "")
        if given:
            _check_password(given)
            say(f"Using the password from the {PASSWORD_ENV} environment variable.")
            return given
        if saved:
            return saved
        if network:
            raise ServiceError(
                f"A service that other devices can reach needs a password. Run this command in a terminal to be asked"
                f" for one, or set {PASSWORD_ENV} first."
            )
        return ""
    if saved and yes(ask_line, "A password is already saved. Keep it?"):
        return saved
    if not yes(ask_line, "Protect it with a password?"):
        if network:
            say(
                "Without a password, anyone who can reach this computer on your network can read your chats and make"
                " the assistant run its tools."
            )
        return ""
    for _ in range(3):
        first = ask("Password: ")
        if not first:
            say("The password cannot be empty.")
            continue
        try:
            _check_password(first)
        except ServiceError as problem:
            say(str(problem))
            continue
        if ask("Type it again: ") == first:
            return first
        say("The two did not match.")
    raise ServiceError("No password was set, so nothing was installed.")


def _check_password(password: str) -> None:
    if any(ord(c) < 32 or ord(c) == 127 for c in password):
        raise ServiceError("A password cannot contain a new line or other control characters.")


# --- running systemctl --------------------------------------------------------------------------------------------------------


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a program (no shell) and keep what it prints."""
    # A fixed program (systemctl or loginctl) with fixed arguments, no shell involved (hence the scanner exemption).
    return subprocess.run(command, capture_output=True, text=True, check=False)  # nosec B603


def _systemctl(
    run: Runner, *arguments: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = run(["systemctl", "--user", *arguments])
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ServiceError(f"systemctl --user {' '.join(arguments)} failed:\n{detail}")
    return result


def require_systemd(run: Runner) -> None:
    """Stop with a clear message where this cannot work (not Linux, or no per-user systemd)."""
    if not sys.platform.startswith("linux"):
        raise ServiceError(
            "Installing as a service is for Linux (systemd). On Windows and macOS, start Citraia from a terminal"
            " or from a start-up item of your own."
        )
    if not shutil.which("systemctl"):
        raise ServiceError(
            "This computer has no systemctl, so there is no systemd to run a service."
        )
    result = _systemctl(run, "show-environment", check=False)
    if result.returncode != 0:
        raise ServiceError(
            "systemd's per-user part is not running for this login, so it cannot run a user service from here."
            " Log in directly or over SSH (not through `su` or `sudo`) and try again.\n"
            + (result.stderr or "").strip()
        )


# --- the commands -------------------------------------------------------------------------------------------------------------


def install(
    options: ServiceOptions,
    *,
    run: Runner = run_command,
    interactive: bool = True,
    ask: Asker = getpass.getpass,
    ask_line: Asker = input,
    say: Callable[[str], None] = print,
    environ: os._Environ[str] | dict[str, str] | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> None:
    """Write the two files, start the service, and let it run at boot."""
    require_systemd(run)
    unit, env = unit_path(), env_path()
    already = unit.exists() or env.exists()
    password = choose_password(
        options.network,
        read_saved_password(env),
        interactive=interactive,
        ask=ask,
        ask_line=ask_line,
        say=say,
        environ=environ,
    )

    if not already and port_taken(options.port):
        raise ServiceError(
            f"Port {options.port} is already in use by another program (perhaps a copy of Citraia you started in a"
            f" terminal). Stop it, or choose another port with --port, and run this again."
        )

    if password:
        write_private(env, build_env(password))
    else:
        env.unlink(missing_ok=True)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(build_unit(web_command(), options, env, service_path()), encoding="utf-8")
    say(f"Wrote {unit}" + (f" and {env}" if password else ""))

    _systemctl(run, "daemon-reload")
    _systemctl(run, "enable", SERVICE_NAME)
    _systemctl(
        run, "restart", SERVICE_NAME
    )  # restart, not start: an old copy of the service picks up new settings
    linger = run(["loginctl", "enable-linger", getpass.getuser()])
    if linger.returncode != 0:
        say(
            "Could not let it run while nobody is logged in (it will stop when you log out). To allow that, run:\n"
            f"    loginctl enable-linger {getpass.getuser()}"
        )

    wait(2)  # a failure to start shows up a moment after systemd accepts the job
    if _systemctl(run, "is-active", SERVICE_NAME, check=False).stdout.strip() != "active":
        raise ServiceError(
            "The service was installed but is not running. See why with:\n"
            f"    journalctl --user -u {SERVICE_NAME} -n 30 --no-pager"
        )
    say(f"Citraia is running as a service. Open {describe_address(options)}")
    say(f"Look at its log with:  journalctl --user -u {SERVICE_NAME} -f")


def port_taken(port: int) -> bool:
    """Is a program already listening on this computer's ``port``?"""
    try:
        with socket.create_connection((LOCAL_HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def describe_address(options: ServiceOptions) -> str:
    scheme = "https" if options.https else "http"
    if not options.network:
        return f"{scheme}://localhost:{options.port}"
    return f"{scheme}://localhost:{options.port}  (from another device: {scheme}://{socket.gethostname()}:{options.port})"


def uninstall(
    *,
    run: Runner = run_command,
    say: Callable[[str], None] = print,
) -> None:
    """Stop the service and remove its two files. Chats, settings and memories are left alone."""
    require_systemd(run)
    unit, env = unit_path(), env_path()
    if not unit.exists() and not env.exists():
        say("There is no Citraia service installed (no files to remove).")
        return
    _systemctl(run, "disable", "--now", SERVICE_NAME, check=False)  # fine if it was never enabled
    unit.unlink(missing_ok=True)
    env.unlink(missing_ok=True)
    _systemctl(run, "daemon-reload")
    _systemctl(run, "reset-failed", SERVICE_NAME, check=False)
    say("The Citraia service is stopped and removed. Your chats and settings are untouched.")
    say(
        f"If you no longer want any service to start at boot, also run:  loginctl disable-linger {getpass.getuser()}"
    )


def restart(*, run: Runner = run_command, say: Callable[[str], None] = print) -> None:
    require_systemd(run)
    _systemctl(run, "restart", SERVICE_NAME)
    say("Restarted.")


def status(*, run: Runner = run_command, say: Callable[[str], None] = print) -> None:
    require_systemd(run)
    say(_systemctl(run, "status", SERVICE_NAME, "--no-pager", check=False).stdout.rstrip())


# --- the command line ---------------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="citraia-web service",
        description="Run Citraia's web UI in the background as a Linux (systemd) user service.",
    )
    actions = parser.add_subparsers(
        dest="action", required=True, metavar="{install,uninstall,restart,status}"
    )
    add = actions.add_parser(
        "install", help="install (or change) the service, start it, and start it at boot"
    )
    where = add.add_mutually_exclusive_group()
    where.add_argument(
        "--network",
        action="store_true",
        help="let other devices on your network use it (needs a password)",
    )
    where.add_argument("--local-only", action="store_true", help="only this computer can use it")
    add.add_argument("--port", type=int, default=8080, help="port to listen on (default 8080)")
    secure = add.add_mutually_exclusive_group()
    secure.add_argument(
        "--https",
        action="store_true",
        help="serve over https:// with a certificate Citraia makes for itself, so the microphone works from other computers",
    )
    secure.add_argument(
        "--no-https", action="store_true", help="serve over plain http:// (do not ask)"
    )
    add.add_argument("--data-dir", help="data folder (default: the usual one)")
    add.add_argument("--base-url", help="Lemonade API address, e.g. http://localhost:13305/v1/")
    actions.add_parser("uninstall", help="stop the service and remove it (your data is kept)")
    actions.add_parser("restart", help="restart the service, for example after an upgrade")
    actions.add_parser("status", help="show whether the service is running")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    run: Runner = run_command,
    ask: Asker = getpass.getpass,
    ask_line: Asker = input,
    say: Callable[[str], None] = print,
    interactive: bool | None = None,
    environ: os._Environ[str] | dict[str, str] | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> int:
    """Run one ``citraia-web service ...`` command. Returns the exit code (0 means it worked)."""
    args = build_parser().parse_args(argv)
    if interactive is None:
        interactive = sys.stdin.isatty()
    try:
        if args.action == "install":
            network = args.network
            if not args.network and not args.local_only:
                # Without a say from the command line, ask (and without a person to ask, stay on this computer only).
                network = interactive and yes(
                    ask_line, "Let other devices on your network (phone, laptop) use it?"
                )
            https = args.https or bool(
                network
                and interactive
                and not args.no_https
                and yes(
                    ask_line,
                    "Serve it over https:// so dictation works from other computers? Each browser shows a one-off"
                    ' "not secure" warning, because Citraia makes the certificate itself.',
                )
            )
            options = ServiceOptions(
                port=args.port,
                network=bool(network),
                https=https,
                data_dir=args.data_dir,
                base_url=args.base_url,
            )
            install(
                options,
                run=run,
                interactive=interactive,
                ask=ask,
                ask_line=ask_line,
                say=say,
                environ=environ,
                wait=wait,
            )
        elif args.action == "uninstall":
            uninstall(run=run, say=say)
        elif args.action == "restart":
            restart(run=run, say=say)
        else:
            status(run=run, say=say)
    except ServiceError as problem:
        say(str(problem))
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\nCancelled.")
        return 1
    return 0
