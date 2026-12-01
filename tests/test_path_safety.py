"""Path traversal: no request may read, write or delete outside a user's folder."""

import hashlib
import socket
from threading import Thread

import pytest

from server.auth import create_user
from server.main import handle_client
from server.storage import find_user_file, user_path
from shared.protocol import receive_message, send_bytes, send_message

HOSTILE_NAMES = [
    "../secret.txt",
    "../../etc/passwd",
    "/etc/passwd",
    "..\\secret.txt",
    "..",
    ".",
    "sub/../secret.txt",
    "C:\\secret.txt",
    "back\\slash",
    "nul\x00byte",
]


@pytest.fixture
def layout(tmp_path):
    """A user database, Alice's folder, and a secret file just outside that folder."""
    db_path = tmp_path / "data" / "users.db"
    create_user("Alice", "correct-password", db_path)
    files = tmp_path / "data" / "files" / "Alice"
    files.mkdir(parents=True)
    (tmp_path / "data" / "secret.txt").write_bytes(b"do not read")
    return db_path


def _session(db_path):
    client_side, server_side = socket.socketpair()
    thread = Thread(target=handle_client, args=(server_side, db_path), daemon=True)
    thread.start()
    client_side.settimeout(3)
    return client_side, thread


def _login(sock):
    send_message(
        sock, {"command": "LOGIN", "username": "Alice", "password": "correct-password"}
    )
    assert receive_message(sock)["status"] == "OK"


def _close(sock, thread):
    sock.close()
    thread.join(timeout=5)


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_download_refuses_hostile_names(layout, name):
    sock, thread = _session(layout)
    _login(sock)
    send_message(sock, {"command": "DOWNLOAD", "name": name})
    response = receive_message(sock)
    assert response["status"] == "ERROR"
    _close(sock, thread)


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_upload_refuses_hostile_names_and_writes_nothing(layout, name):
    data = b"payload"
    sock, thread = _session(layout)
    _login(sock)
    send_message(
        sock,
        {
            "command": "UPLOAD",
            "name": name,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
    )
    assert receive_message(sock)["status"] == "ERROR"
    _close(sock, thread)

    outside = list(layout.parent.rglob("*"))
    assert not any(p.read_bytes() == data for p in outside if p.is_file())


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_delete_refuses_hostile_names(layout, name):
    sock, thread = _session(layout)
    _login(sock)
    send_message(sock, {"command": "DELETE", "name": name})
    assert receive_message(sock)["status"] == "ERROR"
    _close(sock, thread)
    assert (layout.parent / "secret.txt").read_bytes() == b"do not read"


def test_symlink_pointing_outside_is_not_served(layout):
    files = layout.parent / "files" / "Alice"
    (files / "link.txt").symlink_to(layout.parent / "secret.txt")

    sock, thread = _session(layout)
    _login(sock)
    send_message(sock, {"command": "DOWNLOAD", "name": "link.txt"})
    assert receive_message(sock)["status"] == "ERROR"
    _close(sock, thread)


def test_symlinked_user_folder_is_resolved_before_checks(layout, tmp_path):
    # A folder whose real location is elsewhere: names must still stay inside it.
    files = layout.parent / "files" / "Alice"
    outside_folder = tmp_path / "elsewhere"
    outside_folder.mkdir()
    (outside_folder / "mine.txt").write_bytes(b"inside the folder")
    (files / "mine.txt").symlink_to(outside_folder / "mine.txt")

    with pytest.raises(FileNotFoundError):
        find_user_file(files, "mine.txt")


def test_user_path_stays_in_directory(layout):
    files = layout.parent / "files" / "Alice"
    assert user_path(files, "notes.txt").parent == files.resolve()
    with pytest.raises(ValueError):
        user_path(files, "../secret.txt")


def test_url_encoded_names_are_literal_names_inside_the_folder(layout):
    # The server never decodes URL escapes, so these are ordinary file names.
    data = b"literal"
    name = "%2e%2e%2fsecret.txt"
    sock, thread = _session(layout)
    _login(sock)
    send_message(
        sock,
        {
            "command": "UPLOAD",
            "name": name,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
    )
    assert receive_message(sock)["status"] == "READY"
    send_bytes(sock, data)
    assert receive_message(sock)["status"] == "OK"
    _close(sock, thread)

    folder = layout.parent / "files" / "Alice"
    assert (folder / name).read_bytes() == data
    assert (layout.parent / "secret.txt").read_bytes() == b"do not read"
