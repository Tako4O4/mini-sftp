import socket
import time
from threading import Event, Thread

import pytest

from server import main as server_main
from server.auth import create_user
from server.main import close_all_connections, handle_client, serve


@pytest.fixture
def no_clients(monkeypatch):
    """Start each test with an empty connection registry."""
    monkeypatch.setattr(server_main, "_connections", set())


def test_close_all_connections_unblocks_a_waiting_client(tmp_path, no_clients):
    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)

    client_side, server_side = socket.socketpair()
    thread = Thread(target=handle_client, args=(server_side, db_path), daemon=True)
    server_main._connections.add(server_side)
    thread.start()  # blocks reading the next request, as a connected client would

    # Give the handler a moment to reach its blocking read.
    time.sleep(0.1)
    disconnected = close_all_connections()

    thread.join(timeout=5)
    assert disconnected == 1
    assert not thread.is_alive(), "client thread did not stop after shutdown"
    client_side.close()


def test_close_all_connections_with_no_clients(no_clients):
    assert close_all_connections() == 0


def test_serve_returns_once_stop_is_set(no_clients):
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.1)
    stop = Event()
    stop.set()  # already requested: serve must return without accepting anyone

    thread = Thread(target=serve, args=(server, None, stop), daemon=True)
    thread.start()
    thread.join(timeout=2)

    assert not thread.is_alive()
    server.close()


def test_connected_client_is_told_before_disconnect(tmp_path, no_clients, monkeypatch):
    from shared.protocol import receive_message

    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)
    monkeypatch.setattr(server_main, "SHUTDOWN", Event())
    server_main.SHUTDOWN.set()

    client_side, server_side = socket.socketpair()
    client_side.settimeout(3)
    thread = Thread(target=handle_client, args=(server_side, db_path), daemon=True)
    server_main._connections.add(server_side)
    thread.start()
    time.sleep(0.1)  # let the handler reach its blocking read

    close_all_connections()
    thread.join(timeout=5)
    server_side.close()  # serve_connection does this in real use

    notice = receive_message(client_side)
    assert notice == {"status": "SHUTDOWN", "response": server_main.SHUTDOWN_NOTICE}
    with pytest.raises(ConnectionError):  # then the connection ends
        receive_message(client_side)
    client_side.close()
    assert not thread.is_alive()
