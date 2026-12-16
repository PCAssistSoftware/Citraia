"""The self-made certificate for ``--https``: what it lists, when it is made again, and that the files work together."""

from __future__ import annotations

import datetime
import ssl
import stat
import sys
from pathlib import Path

import pytest
from cryptography import x509

from citraia.webui import tls
from citraia.webui.app import build_parser, page_url
from citraia.webui.service import ServiceOptions, build_unit
from citraia.webui.service import build_parser as service_parser


@pytest.fixture(autouse=True)
def fixed_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same names and addresses on every machine, so the tests do not depend on the one they run on."""
    monkeypatch.setattr(tls, "own_names", lambda: {"localhost", "ubuntu", "ubuntu.local"})
    monkeypatch.setattr(tls, "own_addresses", lambda: {"127.0.0.1", "::1", "192.168.1.20"})


def listed(path: Path) -> tuple[set[str], set[str]]:
    return tls._listed(x509.load_pem_x509_certificate(path.read_bytes()))


def test_the_certificate_lists_this_computers_names_and_addresses(tmp_path: Path) -> None:
    made = tls.ensure_certificate(tmp_path)
    names, addresses = listed(made.certfile)
    assert made.created
    assert names == {"localhost", "ubuntu", "ubuntu.local"}
    assert addresses == {"127.0.0.1", "::1", "192.168.1.20"}


def test_the_certificate_and_key_belong_together(tmp_path: Path) -> None:
    made = tls.ensure_certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(made.certfile, made.keyfile)  # raises when the pair does not match


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no owner-only file mode")
def test_only_the_owner_can_read_the_key(tmp_path: Path) -> None:
    made = tls.ensure_certificate(tmp_path)
    assert stat.S_IMODE(made.keyfile.stat().st_mode) == 0o600


def test_a_certificate_that_still_fits_is_kept(tmp_path: Path) -> None:
    first = tls.ensure_certificate(tmp_path)
    before = first.certfile.read_bytes()
    second = tls.ensure_certificate(tmp_path)
    assert not second.created
    assert second.certfile.read_bytes() == before


def test_an_extra_name_or_address_makes_a_new_certificate(tmp_path: Path) -> None:
    tls.ensure_certificate(tmp_path)
    again = tls.ensure_certificate(tmp_path, ["citraia.home", "10.0.0.5"])
    names, addresses = listed(again.certfile)
    assert again.created
    assert "citraia.home" in names
    assert "10.0.0.5" in addresses


def test_a_new_network_address_makes_a_new_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls.ensure_certificate(tmp_path)
    monkeypatch.setattr(tls, "own_addresses", lambda: {"127.0.0.1", "::1", "192.168.1.99"})
    again = tls.ensure_certificate(tmp_path)
    assert again.created
    assert "192.168.1.99" in listed(again.certfile)[1]


def test_a_certificate_close_to_its_end_is_made_again(tmp_path: Path) -> None:
    tls.ensure_certificate(tmp_path)
    nearly_over = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=tls.VALID_DAYS - 5)
    assert tls.ensure_certificate(tmp_path, now=nearly_over).created


def test_a_damaged_certificate_file_is_replaced(tmp_path: Path) -> None:
    made = tls.ensure_certificate(tmp_path)
    made.certfile.write_text("not a certificate", encoding="utf-8")
    assert tls.ensure_certificate(tmp_path).created


def test_the_options_and_the_address_follow_https() -> None:
    assert build_parser().parse_args(
        ["--https", "--https-name", "a.home", "--https-name", "b"]
    ).https_name == [
        "a.home",
        "b",
    ]
    assert not build_parser().parse_args([]).https
    assert page_url("0.0.0.0", 8080, https=True) == "https://127.0.0.1:8080"
    assert page_url("0.0.0.0", 8080) == "http://127.0.0.1:8080"


def test_the_service_passes_https_on() -> None:
    options = ServiceOptions(port=8080, https=True)
    unit = build_unit(["/bin/citraia-web"], options, Path("/x/env"), "/bin")
    assert "--https" in unit.split("ExecStart=")[1].splitlines()[0].split()
    plain = build_unit(["/bin/citraia-web"], ServiceOptions(port=8080), Path("/x/env"), "/bin")
    assert "--https" not in plain
    assert service_parser().parse_args(["install", "--network", "--https"]).https
