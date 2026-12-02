import os
import ssl
import stat
import time
from pathlib import Path

from shared.config import CERT_FILE, KEY_FILE

CERT_WARNING_DAYS = 30  # Warn this long before the certificate expires
SECONDS_PER_DAY = 24 * 60 * 60


def _now() -> float:
    """Current time in seconds since the epoch. Separate so tests can fake it."""
    return time.time()


def certificate_warnings(
    cert_file: Path = CERT_FILE,
    key_file: Path = KEY_FILE,
) -> list[str]:
    """Describe problems with the TLS files that clients will notice. Empty if none.

    Checks that the certificate can be read, whether it has expired or is about
    to, and whether the private key is readable by other users.
    """
    warnings = []

    try:
        # Private but long-standing helper: parses a PEM certificate file.
        info = ssl._ssl._test_decode_cert(str(cert_file))  # type: ignore[attr-defined]
        expires = ssl.cert_time_to_seconds(info["notAfter"])
    except (OSError, ValueError, KeyError, ssl.SSLError) as error:
        warnings.append(f"Cannot read certificate {cert_file}: {error}")
        expires = None

    if expires is not None:
        remaining = expires - _now()
        if remaining <= 0:
            warnings.append(
                f"Certificate {cert_file} EXPIRED on {info['notAfter']}. "
                "Clients will refuse to connect. Generate a new certificate."
            )
        elif remaining < CERT_WARNING_DAYS * SECONDS_PER_DAY:
            days = int(remaining // SECONDS_PER_DAY)
            warnings.append(
                f"Certificate {cert_file} expires in {days} day(s) "
                f"({info['notAfter']}). Generate a new certificate soon."
            )

    # Unix permission bits mean nothing on Windows, so only check them elsewhere.
    try:
        mode = stat.S_IMODE(os.stat(key_file).st_mode)
    except OSError as error:
        warnings.append(f"Cannot read private key {key_file}: {error}")
    else:
        if os.name == "nt":
            return warnings
        if mode & (stat.S_IRGRP | stat.S_IROTH | stat.S_IWGRP | stat.S_IWOTH):
            warnings.append(
                f"Private key {key_file} is accessible to other users "
                f"(mode {mode:o}). Run: chmod 600 {key_file}"
            )

    return warnings


def create_server_context(
    cert_file: Path = CERT_FILE,
    key_file: Path = KEY_FILE,
) -> ssl.SSLContext:
    """Create a TLS context for the server"""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    # TLS 1.3 servers send session tickets right after the handshake. They are not
    # protocol messages, but they make the socket look readable, which confuses the
    # client's idle watcher. Clients gain nothing from them here, so turn them off.
    context.num_tickets = 0
    return context


def create_client_context(cert_file: Path = CERT_FILE) -> ssl.SSLContext:
    """Create a client context that verifies the server"""
    context = ssl.create_default_context(cafile=str(cert_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
