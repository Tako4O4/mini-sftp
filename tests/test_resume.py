import hashlib
import os
import socket
from threading import Thread

import pytest

from client.main import Client, Terminal, run_terminal
from server import storage
from server.auth import create_user
from server.main import handle_client
from shared.protocol import (
    MAX_CHUNK_SIZE,
    receive_bytes,
    receive_message,
    send_bytes,
    send_message,
)


def _serve(db_path):
    """Serve one connection on a socket pair.

    Returns (client socket, thread, errors).
    """
    client_side, server_side = socket.socketpair()
    errors = []

    def run():
        try:
            with server_side:
                server_side.settimeout(3)
                handle_client(server_side, db_path)
        except (OSError, ValueError) as error:
            errors.append(error)

    thread = Thread(target=run, daemon=True)
    thread.start()
    client_side.settimeout(3)
    return client_side, thread, errors


def _end(sock, thread, errors):
    sock.close()
    thread.join(timeout=5)
    assert not thread.is_alive()
    return errors


def _login(sock):
    send_message(
        sock, {"command": "LOGIN", "username": "Alice", "password": "pw-123456"}
    )
    assert receive_message(sock)["status"] == "OK"


def _header(name, data, sha=None):
    return {
        "command": "UPLOAD",
        "name": name,
        "size": len(data),
        "sha256": sha or hashlib.sha256(data).hexdigest(),
    }


def _send(sock, data):
    for start in range(0, len(data), MAX_CHUNK_SIZE):
        send_bytes(sock, data[start : start + MAX_CHUNK_SIZE])


def _files(db_path):
    return db_path.parent / "files" / "Alice"


@pytest.fixture
def alice(tmp_path):
    db_path = tmp_path / "users.db"
    create_user("Alice", "pw-123456", db_path)
    return db_path


# --- upload ----------------------------------------------------------------


def test_interrupted_upload_resumes_from_stored_bytes(alice):
    data = os.urandom(3 * MAX_CHUNK_SIZE + 123)

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, _header("big.bin", data))
    assert receive_message(sock) == {
        "status": "READY",
        "response": "Send the file data",
        "offset": 0,
    }
    send_bytes(sock, data[:MAX_CHUNK_SIZE])  # first chunk, then the connection drops
    errors = _end(sock, thread, errors)
    assert len(errors) == 1 and isinstance(errors[0], ConnectionError)
    assert (_files(alice) / "big.bin.part").stat().st_size == MAX_CHUNK_SIZE

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, _header("big.bin", data))
    response = receive_message(sock)
    assert response["status"] == "READY"
    assert response["offset"] == MAX_CHUNK_SIZE
    _send(sock, data[response["offset"] :])
    assert receive_message(sock)["status"] == "OK"

    assert not _end(sock, thread, errors)
    assert (_files(alice) / "big.bin").read_bytes() == data
    assert not (_files(alice) / "big.bin.part").exists()


def test_resumed_upload_with_wrong_checksum_is_discarded(alice):
    data = b"0123456789" * 10
    _files(alice).mkdir(parents=True)
    (_files(alice) / "wrong.bin.part").write_bytes(b"X" * 40)  # old, different bytes

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, _header("wrong.bin", data))
    response = receive_message(sock)
    assert response["offset"] == 40
    _send(sock, data[40:])

    assert receive_message(sock)["status"] == "ERROR"  # checksum catches the old bytes
    assert not (_files(alice) / "wrong.bin.part").exists()
    assert not _end(sock, thread, errors)


def test_partial_longer_than_upload_starts_over(alice):
    data = b"short"
    _files(alice).mkdir(parents=True)
    (_files(alice) / "long.bin.part").write_bytes(b"Z" * 50)

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, _header("long.bin", data))
    response = receive_message(sock)
    assert response["offset"] == 0
    _send(sock, data)

    assert receive_message(sock)["status"] == "OK"
    assert not _end(sock, thread, errors)
    assert (_files(alice) / "long.bin").read_bytes() == data


def test_partial_counts_toward_quota(alice, monkeypatch):
    monkeypatch.setattr(storage, "USER_QUOTA_BYTES", 10)
    monkeypatch.setattr(storage, "_reserved_bytes", {})
    _files(alice).mkdir(parents=True)
    (_files(alice) / "abandoned.bin.part").write_bytes(b"12345678")  # 8 of 10 bytes

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, _header("new.bin", b"abc"))  # 8 + 3 > 10

    response = receive_message(sock)
    assert response["status"] == "ERROR"
    assert "Quota exceeded" in response["response"]
    assert not _end(sock, thread, errors)


# --- download --------------------------------------------------------------


def test_download_from_offset_sends_only_the_rest(alice):
    content = os.urandom(2 * MAX_CHUNK_SIZE + 77)
    _files(alice).mkdir(parents=True)
    (_files(alice) / "big.bin").write_bytes(content)

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, {"command": "DOWNLOAD", "name": "big.bin", "offset": 100})
    header = receive_message(sock)

    assert header["status"] == "READY"
    assert header["offset"] == 100
    assert header["size"] == len(content)
    assert header["sha256"] == hashlib.sha256(content).hexdigest()

    received = bytearray()
    while len(received) < len(content) - 100:
        received.extend(receive_bytes(sock))
    assert bytes(received) == content[100:]

    send_message(sock, {"status": "OK"})
    assert receive_message(sock)["status"] == "OK"
    assert not _end(sock, thread, errors)


@pytest.mark.parametrize(
    ("offset", "expected_offset"),
    [(0, 0), (1000, 1000), (99999, 0)],  # 99999 is past the end: start over
)
def test_download_offset_is_clamped_to_file_length(alice, offset, expected_offset):
    content = b"x" * 1000
    _files(alice).mkdir(parents=True)
    (_files(alice) / "f.bin").write_bytes(content)

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, {"command": "DOWNLOAD", "name": "f.bin", "offset": offset})
    header = receive_message(sock)
    assert header["offset"] == expected_offset
    remaining = len(content) - expected_offset
    received = 0
    while received < remaining:
        received += len(receive_bytes(sock))
    send_message(sock, {"status": "OK"})
    receive_message(sock)
    assert not _end(sock, thread, errors)


@pytest.mark.parametrize("offset", [-1, "10", True])
def test_download_rejects_bad_offset(alice, offset):
    _files(alice).mkdir(parents=True)
    (_files(alice) / "f.bin").write_bytes(b"data")

    sock, thread, errors = _serve(alice)
    _login(sock)
    send_message(sock, {"command": "DOWNLOAD", "name": "f.bin", "offset": offset})
    response = receive_message(sock)
    assert response["status"] == "ERROR"
    assert not _end(sock, thread, errors)


# --- client ----------------------------------------------------------------


def test_terminal_download_resumes_partial_file(alice, tmp_path):
    content = b"quarterly numbers, all of them"
    _files(alice).mkdir(parents=True)
    (_files(alice) / "report.txt").write_bytes(content)
    destination = tmp_path / "report.txt"
    destination.with_name("report.txt.part").write_bytes(
        content[:10]
    )  # earlier attempt

    sock, thread, errors = _serve(alice)
    lines = iter(["LOGIN", "Alice", "DOWNLOAD", "report.txt", str(destination), "EXIT"])
    output = []
    term = Terminal(
        ask=lambda prompt: next(lines),
        ask_password=lambda prompt: "pw-123456",
        write=output.append,
    )
    run_terminal(Client(sock), term)
    _end(sock, thread, errors)

    assert destination.read_bytes() == content
    assert not destination.with_name("report.txt.part").exists()
    assert any("resumed from byte 10" in line for line in output)


def test_terminal_upload_reports_resume(alice, tmp_path):
    content = b"hello from the terminal, resumed"
    local_file = tmp_path / "hello.txt"
    local_file.write_bytes(content)
    _files(alice).mkdir(parents=True)
    (_files(alice) / "hello.txt.part").write_bytes(content[:6])  # earlier attempt

    sock, thread, errors = _serve(alice)
    lines = iter(["LOGIN", "Alice", "UPLOAD", str(local_file), "EXIT"])
    output = []
    term = Terminal(
        ask=lambda prompt: next(lines),
        ask_password=lambda prompt: "pw-123456",
        write=output.append,
    )
    run_terminal(Client(sock), term)
    _end(sock, thread, errors)

    assert (_files(alice) / "hello.txt").read_bytes() == content
    assert any("resumed from byte 6" in line for line in output)
