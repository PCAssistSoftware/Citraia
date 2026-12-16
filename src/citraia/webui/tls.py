"""A certificate Citraia makes for itself, so the page can be served over ``https://``.

Why: a browser only lets a page use the microphone on ``https://`` (or on ``localhost``). Opening Citraia from another
computer by a plain ``http://server:8080`` address blocks dictation. With ``--https`` Citraia makes a *self-signed*
certificate the first time and serves the page with it. Nothing vouches for such a certificate, so each browser shows
a "not secure" warning once; after you choose to continue, the page counts as secure and the microphone works.

The certificate lists the names and addresses the page can be reached by (this computer's name, its network addresses,
and any extra names given with ``--https-name``). Browsers refuse a certificate used under a name that is not in its
list, so it is made again when that list changes (a new network address, a new name) or when it is close to expiring.
The files live in the data folder, in a ``tls`` folder, and the key can only be read by the user running Citraia.
"""

from __future__ import annotations

import datetime
import ipaddress
import os
import socket
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

TLS_FOLDER = "tls"
CERT_FILE = "citraia-cert.pem"
KEY_FILE = "citraia-key.pem"
VALID_DAYS = (
    825  # about two years: the longest lifetime that phones and Apple's browsers still accept
)
RENEW_BEFORE_DAYS = 30  # made again when it has less than this long to run


@dataclass(frozen=True)
class Certificate:
    """The two files the web server needs."""

    certfile: Path
    keyfile: Path
    created: (
        bool  # True when this call made them (the person should be told about the browser warning)
    )


def own_addresses() -> set[str]:
    """The addresses this computer can be reached by on a network (and its own loopback addresses)."""
    found = {"127.0.0.1", "::1"}
    try:
        for entry in socket.getaddrinfo(socket.gethostname(), None):
            found.add(
                str(entry[4][0]).split("%")[0]
            )  # a scope suffix ("fe80::1%eth0") is not part of the address
    except OSError:
        pass
    # The address that leads out to the network: connecting a UDP socket only picks a route, nothing is sent.
    for probe, family in (("192.0.2.1", socket.AF_INET), ("2001:db8::1", socket.AF_INET6)):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((probe, 9))
                found.add(str(sock.getsockname()[0]).split("%")[0])
        except OSError:
            pass
    return {
        address
        for address in found
        if _is_address(address) and not address.startswith(("0.", "::ffff:"))
    }


def own_names() -> set[str]:
    """The names this computer answers to: ``localhost``, its host name, and the ``.local`` form of that."""
    names = {"localhost"}
    host = socket.gethostname().strip()
    if host:
        names.add(host)
        if "." not in host:
            names.add(f"{host}.local")
    return names


def wanted_names(extra: list[str]) -> tuple[list[str], list[str]]:
    """The names and the addresses the certificate should list, sorted so that the same computer gives the same list."""
    names, addresses = own_names(), own_addresses()
    for item in extra:
        item = item.strip()
        if not item:
            continue
        (addresses if _is_address(item) else names).add(item.strip("[]"))
    return sorted(names), sorted(addresses)


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text.strip("[]"))
    except ValueError:
        return False
    return True


def _listed(certificate: x509.Certificate) -> tuple[set[str], set[str]]:
    """The names and the addresses a certificate lists."""
    try:
        alternative = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
    except x509.ExtensionNotFound:
        return set(), set()
    names = {str(name) for name in alternative.get_values_for_type(x509.DNSName)}
    addresses = {str(ip) for ip in alternative.get_values_for_type(x509.IPAddress)}
    return names, addresses


def _still_good(
    certfile: Path, keyfile: Path, names: list[str], addresses: list[str], now: datetime.datetime
) -> bool:
    """Is the certificate on disk usable as it is: readable, not near its end, and listing everything wanted?"""
    if not (certfile.is_file() and keyfile.is_file()):
        return False
    try:
        certificate = x509.load_pem_x509_certificate(certfile.read_bytes())
    except ValueError:
        return False
    if certificate.not_valid_after_utc - now < datetime.timedelta(days=RENEW_BEFORE_DAYS):
        return False
    listed_names, listed_addresses = _listed(certificate)
    return (
        set(names) <= listed_names
        and {str(ipaddress.ip_address(a)) for a in addresses} <= listed_addresses
    )


def _make(
    certfile: Path, keyfile: Path, names: list[str], addresses: list[str], now: datetime.datetime
) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Citraia")])
    alternative = x509.SubjectAlternativeName(
        [x509.DNSName(name) for name in names]
        + [x509.IPAddress(ipaddress.ip_address(a)) for a in addresses]
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)  # signs itself
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(
            now - datetime.timedelta(hours=1)
        )  # a little slack for a clock that runs slow
        .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
        .add_extension(alternative, critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem_key = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    certfile.parent.mkdir(parents=True, exist_ok=True)
    keyfile.unlink(missing_ok=True)  # an existing file keeps its old permissions when opened again
    descriptor = os.open(
        keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )  # private from the first byte
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(pem_key)
    certfile.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def ensure_certificate(
    data_dir: Path,
    extra_names: list[str] | None = None,
    *,
    now: datetime.datetime | None = None,
) -> Certificate:
    """The certificate and key to serve with: the saved ones if they still fit, else new ones."""
    folder = data_dir / TLS_FOLDER
    certfile, keyfile = folder / CERT_FILE, folder / KEY_FILE
    moment = now or datetime.datetime.now(datetime.UTC)
    names, addresses = wanted_names(extra_names or [])
    if _still_good(certfile, keyfile, names, addresses, moment):
        return Certificate(certfile, keyfile, created=False)
    _make(certfile, keyfile, names, addresses, moment)
    return Certificate(certfile, keyfile, created=True)
