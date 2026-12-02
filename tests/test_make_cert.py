import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "make_cert.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32"
    or shutil.which("openssl") is None
    or shutil.which("sh") is None,
    reason="needs sh and openssl",
)


def _run(*args):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True)


def test_creates_key_and_certificate_with_names(tmp_path):
    cert_dir = tmp_path / "certs"
    result = _run(str(cert_dir), "localhost", "127.0.0.1", "server")
    assert result.returncode == 0, result.stderr

    text = subprocess.run(
        [
            "openssl",
            "x509",
            "-in",
            str(cert_dir / "server.crt"),
            "-noout",
            "-subject",
            "-ext",
            "subjectAltName",
        ],
        capture_output=True,
        text=True,
    ).stdout
    assert "CN=localhost" in text
    assert (
        "DNS:localhost" in text
        and "DNS:server" in text
        and "IP Address:127.0.0.1" in text
    )
    assert (cert_dir / "server.key").stat().st_mode & 0o777 == 0o600


def test_never_overwrites_existing_files(tmp_path):
    cert_dir = tmp_path / "certs"
    assert _run(str(cert_dir), "localhost").returncode == 0
    before = (cert_dir / "server.crt").read_bytes()

    result = _run(str(cert_dir), "other")
    assert result.returncode == 0
    assert "already exists" in result.stdout
    assert (cert_dir / "server.crt").read_bytes() == before


def test_usage_error_without_folder():
    assert _run().returncode == 2
