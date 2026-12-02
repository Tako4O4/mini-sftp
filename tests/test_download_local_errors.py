import socket
from threading import Thread

from client.main import Client, Terminal, run_terminal
from server.auth import create_user
from server.main import handle_client


def test_download_into_unusable_folder_reports_locally(tmp_path, monkeypatch):
    """A save folder that cannot be created is reported before the server is asked."""
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "users.db"
    create_user("Alice", "correct-password", db_path)
    files = tmp_path / "files" / "Alice"
    files.mkdir(parents=True)
    (files / "report.txt").write_bytes(b"data")
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so it cannot become a folder")

    client_side, server_side = socket.socketpair()
    thread = Thread(target=handle_client, args=(server_side, db_path), daemon=True)
    thread.start()
    client_side.settimeout(3)

    lines = iter(
        [
            "LOGIN",
            "Alice",
            "DOWNLOAD",
            "report.txt",
            str(blocker / "x" / "report.txt"),
            "EXIT",
        ]
    )
    output = []
    term = Terminal(
        ask=lambda prompt: next(lines),
        ask_password=lambda prompt: "correct-password",
        write=output.append,
    )
    run_terminal(Client(client_side), term)
    client_side.close()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert any(line.startswith("Cannot save to") for line in output)
    assert not any("Connection to server lost" in line for line in output)
