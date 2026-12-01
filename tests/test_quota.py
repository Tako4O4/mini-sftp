import hashlib
import socket
from threading import Thread

import pytest

from server import main as server_main
from server import storage
from server.auth import create_user
from server.main import handle_client
from server.storage import QuotaExceeded, release_quota, reserve_quota, user_files_dir
from shared.protocol import MAX_CHUNK_SIZE, receive_message, send_bytes, send_message


@pytest.fixture
def alice(tmp_path, monkeypatch):
    """A user with a 10-byte quota, so tests can hit the limit with tiny files."""
    monkeypatch.setattr(storage, "USER_QUOTA_BYTES", 10)
    monkeypatch.setattr(storage, "_reserved_bytes", {})
    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)
    return db_path


def _start_server(db_path):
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


def _finish(client_side, thread, errors):
    client_side.close()
    thread.join(timeout=5)
    assert not thread.is_alive(), "Server thread did not finish"
    return errors


def _login(sock):
    send_message(
        sock,
        {"command": "LOGIN", "username": "Alice", "password": "correct-password"},
    )
    assert receive_message(sock)["status"] == "OK"


def _header(name, data):
    return {
        "command": "UPLOAD",
        "name": name,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _send_data(sock, data):
    for start in range(0, len(data), MAX_CHUNK_SIZE):
        send_bytes(sock, data[start : start + MAX_CHUNK_SIZE])


def _files_dir(db_path):
    return db_path.parent / "files" / "Alice"


def test_upload_within_quota_is_accepted(alice):
    data = b"0123456789"  # exactly the 10-byte quota
    sock, thread, errors = _start_server(alice)
    _login(sock)

    send_message(sock, _header("fits.bin", data))
    assert receive_message(sock)["status"] == "READY"
    _send_data(sock, data)

    assert receive_message(sock)["status"] == "OK"
    assert (_files_dir(alice) / "fits.bin").read_bytes() == data
    assert not _finish(sock, thread, errors)


def test_upload_over_quota_is_refused_before_data(alice):
    sock, thread, errors = _start_server(alice)
    _login(sock)
    send_message(sock, _header("a.txt", b"12345678"))  # 8 of 10 bytes used
    assert receive_message(sock)["status"] == "READY"
    _send_data(sock, b"12345678")
    assert receive_message(sock)["status"] == "OK"

    data = b"abc"  # 8 + 3 > 10
    send_message(sock, _header("b.txt", data))
    response = receive_message(sock)

    assert response["status"] == "ERROR"
    assert "Quota exceeded" in response["response"]
    assert not (_files_dir(alice) / "b.txt").exists()

    send_message(sock, {"command": "PING"})  # no data was expected
    assert receive_message(sock)["response"] == "PONG"
    assert not _finish(sock, thread, errors)


def test_overwrite_counts_only_the_size_difference(alice):
    sock, thread, errors = _start_server(alice)
    _login(sock)
    send_message(sock, _header("doc.txt", b"12345678"))
    assert receive_message(sock)["status"] == "READY"
    _send_data(sock, b"12345678")
    assert receive_message(sock)["status"] == "OK"

    # Replacing the 8-byte file with a 10-byte one uses 10 bytes in total.
    new = b"ABCDEFGHIJ"
    send_message(sock, _header("doc.txt", new))
    assert receive_message(sock)["status"] == "READY"
    _send_data(sock, new)

    assert receive_message(sock)["status"] == "OK"
    assert (_files_dir(alice) / "doc.txt").read_bytes() == new
    assert not _finish(sock, thread, errors)


def test_quota_checked_again_when_data_arrives(alice, monkeypatch):
    """Another upload can take the space after the header check passes.

    The server must refuse at the real reservation, still read the data, and
    stay in step with the client. A competing upload is simulated by reserving
    8 bytes just before this upload's own reservation.
    """
    real_reserve = server_main.reserve_quota

    def with_competitor(directory, name, size):
        storage.reserve_quota(directory, "other.bin", 8)  # the competing upload
        real_reserve(directory, name, size)  # 8 + 6 > 10: refused

    monkeypatch.setattr(server_main, "reserve_quota", with_competitor)

    sock, thread, errors = _start_server(alice)
    _login(sock)
    send_message(sock, _header("late.bin", b"123456"))
    assert receive_message(sock)["status"] == "READY"

    _send_data(sock, b"123456")
    response = receive_message(sock)
    assert response["status"] == "ERROR"
    assert "Quota exceeded" in response["response"]
    assert not (_files_dir(alice) / "late.bin").exists()

    send_message(sock, {"command": "PING"})
    assert receive_message(sock)["response"] == "PONG"
    assert not _finish(sock, thread, errors)


def test_reservations_block_a_second_upload_until_released(alice):
    directory = user_files_dir(alice, "Alice", create=True)

    reserve_quota(directory, "one.bin", 6)
    with pytest.raises(QuotaExceeded):
        reserve_quota(directory, "two.bin", 6)  # 6 + 6 > 10

    release_quota(directory, 6)
    reserve_quota(directory, "two.bin", 6)  # fits again
    release_quota(directory, 6)
    assert storage._reserved_bytes == {}


def test_quota_is_per_user(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "USER_QUOTA_BYTES", 10)
    monkeypatch.setattr(storage, "_reserved_bytes", {})
    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)
    create_user("Bob", "correct-password", db_path)

    alice_dir = user_files_dir(db_path, "Alice", create=True)
    bob_dir = user_files_dir(db_path, "Bob", create=True)
    (alice_dir / "full.bin").write_bytes(b"0123456789")

    with pytest.raises(QuotaExceeded):
        storage.check_quota(alice_dir, "more.bin", 1)
    storage.check_quota(bob_dir, "mine.bin", 10)  # Bob's space is untouched
