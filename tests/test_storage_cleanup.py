import os
import socket
import time
from threading import Thread

from server.auth import create_user
from server.main import handle_client
from server.storage import PARTIAL_MAX_AGE, remove_stale_partials
from shared.protocol import receive_message, send_message


def _age(path, seconds):
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_only_old_partial_files_are_removed(tmp_path):
    directory = tmp_path / "Alice"
    directory.mkdir()
    old = directory / "old.bin.part"
    recent = directory / "recent.bin.part"
    finished = directory / "done.bin"
    for path in (old, recent, finished):
        path.write_bytes(b"data")
    _age(old, PARTIAL_MAX_AGE + 60)
    _age(finished, PARTIAL_MAX_AGE + 60)  # old but not a partial: must stay

    assert remove_stale_partials(directory) == 1
    assert not old.exists()
    assert recent.exists()
    assert finished.exists()


def test_cleanup_handles_missing_folder(tmp_path):
    assert remove_stale_partials(tmp_path / "nobody") == 0


def test_login_removes_stale_partials(tmp_path):
    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)
    directory = db_path.parent / "files" / "Alice"
    directory.mkdir(parents=True)
    stale = directory / "abandoned.bin.part"
    stale.write_bytes(b"x" * 100)
    _age(stale, PARTIAL_MAX_AGE + 60)

    client_side, server_side = socket.socketpair()
    thread = Thread(target=handle_client, args=(server_side, db_path), daemon=True)
    thread.start()
    client_side.settimeout(3)
    send_message(
        client_side,
        {"command": "LOGIN", "username": "Alice", "password": "correct-password"},
    )
    assert receive_message(client_side)["status"] == "OK"
    client_side.close()
    thread.join(timeout=5)

    assert not stale.exists()
