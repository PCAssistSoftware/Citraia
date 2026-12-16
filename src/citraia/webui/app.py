"""Start the web UI: ``citraia-web`` or ``python -m citraia.webui``.

Python ideas used here:

* ``app.on_shutdown`` - register a function NiceGUI calls when the server stops (to close the database).
* ``ui.run`` - starts the web server (uvicorn) and blocks until it stops.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket

# Security scanners flag any use of subprocess; here it only starts the browser (see open_browser).
import subprocess  # nosec B404
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nicegui import app, ui

from citraia import __version__
from citraia.attachments import ATTACHED_URL, attachments_dir
from citraia.config import resolve_data_dir
from citraia.logging_setup import configure_logging
from citraia.modules import ImagesModule
from citraia.modules.images import URL_PREFIX
from citraia.webui.auth import install_login, load_or_create_secret
from citraia.webui.avatar import serve_avatar
from citraia.webui.brand import FAVICON
from citraia.webui.context import AppContext, set_context
from citraia.webui.dictation import serve_dictation
from citraia.webui.live_dictation import serve_live_dictation
from citraia.webui.page import register_pages
from citraia.webui.tls import ensure_certificate
from citraia.webui.voice_out import serve_speak

# The name of an environment variable, not a password (hence the scanner exemption).
PASSWORD_ENV = "CITRAIA_PASSWORD"  # nosec B105
# The same, under the name it had before the app was renamed from Lemon Rind; still read so old setups keep working.
OLD_PASSWORD_ENV = "LEMONRIND_PASSWORD"  # nosec B105
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="citraia-web",
        description="Citraia in your browser.",
        epilog="To run it in the background on Linux, see: citraia-web service --help",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to listen on (default: this computer only; 0.0.0.0 shares it with your network:"
        " set a password first, see --password)",
    )
    parser.add_argument(
        "--password",
        help="require this password to use the web UI (better: set the CITRAIA_PASSWORD environment"
        " variable, because command-line arguments are visible to other programs)",
    )
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--https",
        action="store_true",
        help="serve over https:// with a certificate Citraia makes for itself (the first time, each browser shows a"
        ' one-off "not secure" warning; the microphone only works from other computers over https)',
    )
    parser.add_argument(
        "--https-name",
        action="append",
        default=[],
        metavar="NAME",
        help="an extra name or address the page is reached by, added to the certificate (repeat for more)",
    )
    parser.add_argument("--base-url", help="Lemonade API address, e.g. http://localhost:13305/v1/")
    parser.add_argument(
        "--data-dir",
        help="data folder (default: $CITRAIA_DATA_DIR, else the project's data folder)",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="do not open a browser tab on start-up"
    )
    parser.add_argument("--version", action="version", version=f"citraia {__version__}")
    return parser


def serve_images(context: AppContext) -> None:
    """Serve the generated pictures folder at ``/generated`` so a chat's Markdown image links work."""
    if context.modules is None:
        return
    module = next((m for m in context.modules.modules if isinstance(m, ImagesModule)), None)
    if module is not None:
        module.images_dir.mkdir(parents=True, exist_ok=True)  # the route needs the folder to exist
        app.add_static_files(URL_PREFIX, module.images_dir)


def serve_attachments(data_dir: Path) -> None:
    """Serve the folder of pictures attached to messages at ``/attached`` so a chat can show them again."""
    folder = attachments_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    app.add_static_files(ATTACHED_URL, folder)


def page_url(host: str, port: int, *, https: bool = False) -> str:
    """The address to open for a server listening on ``host``: a wildcard address means "this computer"."""
    # Only a comparison: nothing is bound to the wildcard address here (hence the scanner exemption).
    shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host  # nosec B104
    scheme = "https" if https else "http"
    return f"{scheme}://[{shown}]:{port}" if ":" in shown else f"{scheme}://{shown}:{port}"


def open_browser(url: str) -> None:
    """Open ``url`` in the default browser, keeping the browser's own console chatter out of this terminal.

    A browser started by Python inherits the terminal, and on Linux browsers print warnings there (D-Bus, GTK, push
    services) that look like errors but are not. ``xdg-open`` (or ``open`` on macOS) with its output thrown away
    avoids that; anywhere else the standard ``webbrowser`` module is used.
    """
    opener = {"linux": "xdg-open", "darwin": "open"}.get(sys.platform)
    if opener and shutil.which(opener):
        # A fixed program name and one URL, no shell involved (hence the scanner exemption).
        subprocess.Popen(  # nosec B603
            [opener, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return
    webbrowser.open(url)


def port_in_use(host: str, port: int) -> bool:
    """Is something already listening on ``port``?

    It asks by *connecting*, not by trying to claim the port: a connection that succeeds means a program answers there.
    That has no side effects and, unlike a trial bind, is not fooled by a port that was only just released. A wildcard
    address ("listen on every interface") is checked through this computer's own address.
    """
    # Only a lookup table: nothing is bound to the wildcard address here (hence the scanner exemption).
    probe = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)  # nosec B104
    try:
        with socket.create_connection((probe, port), timeout=0.5):
            return True
    except OSError:
        return False


def main(argv: Sequence[str] | None = None) -> None:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["service"]:  # citraia-web service install | uninstall | restart | status
        from citraia.webui.service import main as service_main  # only needed for these commands

        sys.exit(service_main(arguments[1:]))
    args = build_parser().parse_args(arguments)

    if port_in_use(args.host, args.port):
        sys.exit(
            f"Port {args.port} is already in use: another program (or another copy of Citraia) is listening on it.\n"
            f"Start it on a different port, for example:  citraia-web --port {args.port + 10}"
        )

    data_dir = resolve_data_dir(args.data_dir)
    configure_logging(data_dir, to_screen=True)
    context = AppContext.create(data_dir, base_url=args.base_url)
    password = args.password or os.environ.get(PASSWORD_ENV) or os.environ.get(OLD_PASSWORD_ENV, "")
    if password:
        install_login(password)
    elif args.host not in LOCAL_HOSTS:
        print(
            "WARNING: listening on the network with no password. Anyone who can reach this address can read your "
            f"chats and make the assistant run its tools. Set {PASSWORD_ENV} (or --password) first."
        )
    secure: dict[str, Any] = {}
    if args.https:
        certificate = ensure_certificate(data_dir, args.https_name)
        secure = {
            "ssl_certfile": str(certificate.certfile),
            "ssl_keyfile": str(certificate.keyfile),
        }
        if certificate.created:
            print(
                f'Made a certificate for https:// in {certificate.certfile.parent}. Each browser shows a "not secure"'
                " warning the first time (nothing vouches for a certificate Citraia made itself): choose Advanced,"
                " then continue to the page. After that the microphone works."
            )
    set_context(context)
    if context.modules is not None:
        app.on_startup(context.modules.start_enabled)  # modules start once the server is up
    app.on_shutdown(context.aclose)
    serve_images(context)
    serve_attachments(data_dir)
    serve_avatar()
    serve_dictation()
    serve_live_dictation()
    serve_speak()
    register_pages()

    print(f"Settings: {context.settings_file}")
    url = page_url(args.host, args.port, https=args.https)
    print(f"Open {url}")
    if not args.no_browser:
        app.on_startup(
            lambda: open_browser(url)
        )  # once the server is up, so the page loads at the first try
    try:
        ui.run(
            title="Citraia",
            host=args.host,
            port=args.port,
            favicon=FAVICON,  # the logo's lemon, as an SVG drawing
            reload=False,  # auto-reload on code changes needs extra set-up; off keeps start-up simple
            show=False,  # the browser is opened by open_browser above
            show_welcome_message=False,
            storage_secret=load_or_create_secret(data_dir),  # signs the login cookie
            **secure,  # the certificate and key, when serving over https
        )
    except KeyboardInterrupt:
        # Ctrl+C. The server has already shut down properly (the modules and the database are closed by the shutdown
        # hook); Python's asyncio re-raises the interrupt once that is done, which would print a long, alarming traceback.
        print("\nCitraia stopped.")
