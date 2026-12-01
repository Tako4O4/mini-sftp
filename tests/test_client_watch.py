import socket
from threading import Event

import pytest

from client.main import Client, Terminal, run_terminal
from server.main import SHUTDOWN_NOTICE
from shared.protocol import send_message


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"status": "SHUTDOWN", "response": SHUTDOWN_NOTICE}, SHUTDOWN_NOTICE),
        (None, "Server closed the connection."),  # server just hangs up
    ],
)
def test_client_reports_server_going_away_while_idle(message, expected):
    client_side, server_side = socket.socketpair()
    if message is not None:
        send_message(server_side, message)
    server_side.close()

    written = []
    reported = Event()

    def write(text):
        written.append(text)
        if expected in text:
            reported.set()

    def ask(prompt):
        # Like a user idle at the prompt: wait until the notice appears, then Enter.
        assert reported.wait(5), "client never noticed the server going away"
        return ""

    code = run_terminal(Client(client_side), Terminal(ask=ask, write=write))

    assert code == 1
    assert any(expected in text and "Press Enter" in text for text in written)
    assert "Disconnected from the server." in written
    client_side.close()


def test_command_after_disconnect_is_refused():
    client_side, server_side = socket.socketpair()
    send_message(server_side, {"status": "SHUTDOWN", "response": SHUTDOWN_NOTICE})
    server_side.close()

    written = []
    reported = Event()

    def write(text):
        written.append(text)
        if SHUTDOWN_NOTICE in text:
            reported.set()

    lines = iter(["PING"])  # would be sent to a dead server if not refused

    def ask(prompt):
        assert reported.wait(5)
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    code = run_terminal(Client(client_side), Terminal(ask=ask, write=write))

    assert code == 1
    assert "Disconnected from the server." in written
    assert not any("PONG" in text for text in written)
    client_side.close()
