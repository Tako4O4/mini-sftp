"""Settings shared by the client and the server."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Network
HOST = "127.0.0.1"  # Where the server listens and the client connects
PORT = 5000
SERVER_NAME = "localhost"  # The name the server certificate must match
REQUEST_TIMEOUT = 10  # Seconds the client waits for a reply
IDLE_TIMEOUT = 300  # Seconds a connection may sit idle before the server drops it

# Files. Absolute paths, so the server works from any working directory.
DATA_DIR = PROJECT_ROOT / "data"  # Users database and per-user file folders
DEFAULT_DB = DATA_DIR / "users.db"
CERT_FILE = PROJECT_ROOT / "certs" / "server.crt"
KEY_FILE = PROJECT_ROOT / "certs" / "server.key"
DOWNLOAD_DIR_NAME = "mini-sftp_downloads"  # Client folder for downloaded files
