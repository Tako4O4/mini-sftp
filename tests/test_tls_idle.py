"""After the TLS handshake, an idle client connection must have nothing to read.

Session tickets sent right after the handshake once made an idle client look
busy. This test catches that regression.
"""

import shutil
import socket
import subprocess
import sys
from pathlib import Path
from threading import Thread

import pytest

from shared.protocol import wait_for_data
from shared.tls import create_client_context, create_server_context

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "make_cert.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32"
    or shutil.which("openssl") is None
    or shutil.which("sh") is None,
    reason="needs sh and openssl",
)


def test_idle_connection_has_no_data_after_handshake(tmp_path):
    cert_dir = tmp_path / "certs"
    subprocess.run(["sh", str(SCRIPT), str(cert_dir), "localhost"], check=True)

    server_ctx = create_server_context(cert_dir / "server.crt", cert_dir / "server.key")
    client_ctx = create_client_context(cert_dir / "server.crt")
    raw_client, raw_server = socket.socketpair()
    raw_client.settimeout(5)
    raw_server.settimeout(5)
    server_errors = []

    def serve():
        try:
            with server_ctx.wrap_socket(raw_server, server_side=True) as secure:
                # Stay connected and idle while the client checks its socket.
                secure.recv(1)
        except OSError as error:
            server_errors.append(error)

    thread = Thread(target=serve, daemon=True)
    thread.start()

    with client_ctx.wrap_socket(raw_client, server_hostname="localhost") as client:
        assert client.version() == "TLSv1.3"
        assert not wait_for_data(client, 0.5), "idle TLS connection reported data"

    thread.join(timeout=5)
