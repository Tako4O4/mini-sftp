"""Settings come from MINI_SFTP_* environment variables, with local defaults."""

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SETTINGS = ["BIND_HOST", "CONNECT_HOST", "PORT", "SERVER_NAME", "DATA_DIR", "CERT_FILE"]


def _load(**env):
    """Import shared.config in a fresh process with the given environment."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MINI_SFTP_")}
    code = (
        "import json, shared.config as c;"
        f"print(json.dumps({{k: str(getattr(c, k)) for k in {SETTINGS!r}}}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env={**clean, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_defaults_suit_a_single_machine():
    settings = _load()
    assert settings["BIND_HOST"] == "127.0.0.1"
    assert settings["CONNECT_HOST"] == "127.0.0.1"
    assert settings["PORT"] == "5000"
    assert settings["SERVER_NAME"] == "localhost"
    assert settings["DATA_DIR"] == str(PROJECT_ROOT / "data")


def test_environment_overrides_every_setting(tmp_path):
    settings = _load(
        MINI_SFTP_BIND_HOST="0.0.0.0",
        MINI_SFTP_SERVER_HOST="server",
        MINI_SFTP_PORT="6000",
        MINI_SFTP_SERVER_NAME="server",
        MINI_SFTP_DATA_DIR=str(tmp_path / "d"),
        MINI_SFTP_CERT_DIR=str(tmp_path / "c"),
    )
    assert settings["BIND_HOST"] == "0.0.0.0"
    assert settings["CONNECT_HOST"] == "server"
    assert settings["PORT"] == "6000"
    assert settings["SERVER_NAME"] == "server"
    assert settings["DATA_DIR"] == str(tmp_path / "d")
    assert settings["CERT_FILE"] == str(tmp_path / "c" / "server.crt")
