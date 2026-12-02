"""Settings shared by the client and the server.

Every network and file setting can be overridden with an environment variable.
The defaults suit a single machine running the server and client by hand.
"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _path_setting(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else default


# Network
BIND_HOST = os.environ.get("MINI_SFTP_BIND_HOST", "127.0.0.1")  # Server listens here
CONNECT_HOST = os.environ.get(
    "MINI_SFTP_SERVER_HOST", "127.0.0.1"
)  # Client connects here
PORT = int(os.environ.get("MINI_SFTP_PORT", "5000"))
SERVER_NAME = os.environ.get("MINI_SFTP_SERVER_NAME", "localhost")  # Certificate name
REQUEST_TIMEOUT = 10  # Seconds the client waits for a reply
IDLE_TIMEOUT = 300  # Seconds a connection may sit idle before the server drops it

# Files. Absolute paths, so the server works from any working directory.
DATA_DIR = _path_setting("MINI_SFTP_DATA_DIR", PROJECT_ROOT / "data")
DEFAULT_DB = DATA_DIR / "users.db"
CERT_DIR = _path_setting("MINI_SFTP_CERT_DIR", PROJECT_ROOT / "certs")
CERT_FILE = CERT_DIR / "server.crt"
KEY_FILE = CERT_DIR / "server.key"
DOWNLOAD_DIR_NAME = "mini-sftp_downloads"  # Client folder for downloaded files
