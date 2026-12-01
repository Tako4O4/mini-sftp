import shutil
import subprocess

import pytest

from shared import tls

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="needs the openssl command"
)


def _make_pair(directory, days=365):
    cert = directory / "server.crt"
    key = directory / "server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            str(days),
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=localhost",
        ],
        check=True,
        capture_output=True,
    )
    key.chmod(0o600)
    return cert, key


@pytest.fixture
def pair(tmp_path):
    return _make_pair(tmp_path)


def test_fresh_certificate_has_no_warnings(pair):
    cert, key = pair
    assert tls.certificate_warnings(cert, key) == []


def test_expiring_soon_is_reported(tmp_path, monkeypatch):
    cert, key = _make_pair(tmp_path, days=365)
    expires = tls.ssl.cert_time_to_seconds(
        tls.ssl._ssl._test_decode_cert(str(cert))["notAfter"]
    )
    # Five days before expiry: inside the 30-day warning window.
    monkeypatch.setattr(tls, "_now", lambda: expires - 5 * tls.SECONDS_PER_DAY)

    warnings = tls.certificate_warnings(cert, key)

    assert len(warnings) == 1
    assert "expires in 5 day(s)" in warnings[0]


def test_certificate_outside_window_has_no_warning(tmp_path, monkeypatch):
    cert, key = _make_pair(tmp_path, days=365)
    expires = tls.ssl.cert_time_to_seconds(
        tls.ssl._ssl._test_decode_cert(str(cert))["notAfter"]
    )
    # Sixty days before expiry: outside the 30-day window.
    monkeypatch.setattr(tls, "_now", lambda: expires - 60 * tls.SECONDS_PER_DAY)

    assert tls.certificate_warnings(cert, key) == []


def test_expired_certificate_is_reported(pair, monkeypatch):
    cert, key = pair
    monkeypatch.setattr(tls, "_now", lambda: 4102444800.0)  # year 2100

    warnings = tls.certificate_warnings(cert, key)

    assert len(warnings) == 1
    assert "EXPIRED" in warnings[0]


def test_missing_certificate_is_reported(tmp_path, pair):
    _, key = pair
    warnings = tls.certificate_warnings(tmp_path / "nope.crt", key)
    assert any("Cannot read certificate" in w for w in warnings)


def test_missing_key_is_reported(pair, tmp_path):
    cert, _ = pair
    warnings = tls.certificate_warnings(cert, tmp_path / "nope.key")
    assert any("Cannot read private key" in w for w in warnings)


def test_world_readable_key_is_reported(pair):
    cert, key = pair
    key.chmod(0o644)

    warnings = tls.certificate_warnings(cert, key)

    assert len(warnings) == 1
    assert "accessible to other users" in warnings[0]
    assert f"chmod 600 {key}" in warnings[0]
