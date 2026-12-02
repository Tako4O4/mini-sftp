import getpass
import hashlib
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock, Thread

from shared.config import (
    CONNECT_HOST,
    DOWNLOAD_DIR_NAME,
    PORT,
    REQUEST_TIMEOUT,
    SERVER_NAME,
)
from shared.protocol import (
    MAX_CHUNK_SIZE,
    receive_bytes,
    receive_message,
    send_bytes,
    send_message,
    wait_for_data,
)
from shared.tls import create_client_context

HELP_TEXT = """Commands:
  PING      check that the server responds
  REGISTER  create a new account (only when not logged in)
  LOGIN     log in with username and password
  LOGOUT    end the current login
  LIST      list your files (only when logged in)
  UPLOAD    send a local file to your account (only when logged in)
  DOWNLOAD  fetch one of your files into mini-sftp_downloads/ (only when logged in)
  DELETE    delete one of your files (only when logged in)
  HELP      show this list
  EXIT      close the client"""


class Terminal:
    """Input and output for the interactive client. Injectable for tests."""

    def __init__(
        self,
        ask: Callable[[str], str] = input,
        ask_password: Callable[[str], str] = getpass.getpass,
        write: Callable[[str], None] = print,
    ) -> None:
        self.ask = ask
        self.ask_password = ask_password
        self.write = write


class Client:
    """A connection to the server plus the username this terminal is logged in as."""

    def __init__(self, connection: socket.socket) -> None:
        self.connection = connection
        self.username: str | None = None
        self.disconnected = False  # Set when the server has gone away
        self.done = Event()  # Set when the terminal session ends
        self._lock = Lock()  # Held while a command talks to the server

    def exclusive(self) -> Lock:
        """Hold while a command uses the connection, so the watcher stays out."""
        return self._lock

    def request(self, message: dict) -> dict:
        send_message(self.connection, message)
        return receive_message(self.connection)

    def send_file(self, path: Path, size: int, offset: int = 0) -> None:
        """Send the bytes of a file from `offset` up to `size` as data frames."""
        sent = offset
        with path.open("rb") as file:
            file.seek(offset)
            while sent < size:
                chunk = file.read(min(MAX_CHUNK_SIZE, size - sent))
                if not chunk:
                    raise ValueError("File changed while uploading")
                send_bytes(self.connection, chunk)
                sent += len(chunk)

    def prompt(self) -> str:
        if self.username is None:
            return "mini-sftp> "
        return f"mini-sftp ({self.username})> "


def cmd_ping(client: Client, term: Terminal) -> None:
    response = client.request({"command": "PING"})
    term.write(response["response"])


def cmd_login(client: Client, term: Terminal) -> None:
    username = term.ask("Username: ").strip()
    password = term.ask_password("Password: ")

    response = client.request(
        {"command": "LOGIN", "username": username, "password": password}
    )
    if response["status"] == "OK":
        client.username = username
    term.write(response["response"])


def cmd_register(client: Client, term: Terminal) -> None:
    username = term.ask("New username: ").strip()
    password = term.ask_password("New password: ")
    confirmation = term.ask_password("Confirm password: ")

    if password != confirmation:
        term.write("Passwords do not match. Account not created.")
        return

    response = client.request(
        {"command": "REGISTER", "username": username, "password": password}
    )
    term.write(response["response"])


def cmd_logout(client: Client, term: Terminal) -> None:
    response = client.request({"command": "LOGOUT"})
    if response["status"] == "OK":
        client.username = None
    term.write(response["response"])


def cmd_list(client: Client, term: Terminal) -> None:
    response = client.request({"command": "LIST"})
    if response["status"] != "OK":
        term.write(response["response"])
        return

    files = response["files"]
    if not files:
        term.write("No files.")
        return
    for entry in files:
        term.write(f"{entry['size']:>12}  {entry['name']}")


def cmd_upload(client: Client, term: Terminal) -> None:
    local_path = Path(term.ask("Local file path: ").strip())
    if not local_path.is_file():
        term.write(f"Not a file: {local_path}")
        return

    size = local_path.stat().st_size
    digest = hashlib.sha256()
    with local_path.open("rb") as file:
        for chunk in iter(lambda: file.read(MAX_CHUNK_SIZE), b""):
            digest.update(chunk)
    checksum = digest.hexdigest()

    response = client.request(
        {
            "command": "UPLOAD",
            "name": local_path.name,
            "size": size,
            "sha256": checksum,
        }
    )
    if response["status"] != "READY":
        term.write(response["response"])
        return

    offset = response.get("offset", 0)  # Bytes the server already has from before
    client.send_file(local_path, size, offset)
    response = receive_message(client.connection)

    resumed = f", resumed from byte {offset}" if offset else ""
    if response["status"] != "OK":
        term.write(response["response"])
    elif response.get("sha256") != checksum:
        term.write("Server checksum does not match; the upload may be corrupt.")
    else:
        term.write(
            f"Uploaded {local_path.name} ({size} bytes{resumed}), SHA-256 verified."
        )


def download_destination(answer: str, name: str) -> Path:
    """Where a download is saved.

    A bare file name goes into DOWNLOAD_DIR_NAME. A typed path that includes a
    folder is used as given, so the user can still choose another location.
    """
    chosen = answer.strip() or name
    if Path(chosen).name == chosen:
        return Path(DOWNLOAD_DIR_NAME) / chosen
    return Path(chosen)


def cmd_download(client: Client, term: Terminal) -> None:
    name = term.ask("File name to download: ").strip()
    default = download_destination("", name)
    destination = download_destination(term.ask(f"Save as [{default}]: "), name)
    part_path = destination.with_name(destination.name + ".part")

    # Check the save folder before asking the server, so a local problem does not
    # leave the server waiting for us to read data.
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        term.write(f"Cannot save to {destination.parent}: {error}")
        return

    # Ask for the rest of the file: the server resumes from the bytes we already have.
    have = part_path.stat().st_size if part_path.is_file() else 0
    response = client.request({"command": "DOWNLOAD", "name": name, "offset": have})
    if response["status"] != "READY":
        term.write(response["response"])
        return

    size = response["size"]
    expected = response["sha256"]
    offset = response.get("offset", 0)  # 0 if the server decided to start over

    digest = hashlib.sha256()
    try:
        if offset:
            with part_path.open("rb") as existing:
                for chunk in iter(lambda: existing.read(MAX_CHUNK_SIZE), b""):
                    digest.update(chunk)
        received = offset
        with part_path.open("ab" if offset else "wb") as part:
            while received < size:
                chunk = receive_bytes(client.connection)
                if not chunk or received + len(chunk) > size:
                    raise ValueError("Download data does not match the declared size")
                part.write(chunk)
                digest.update(chunk)
                received += len(chunk)
    except OSError:
        raise  # Connection problem: keep the partial file for a later resume
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise

    if digest.hexdigest() != expected:
        part_path.unlink(missing_ok=True)
        send_message(client.connection, {"status": "ERROR"})
        receive_message(client.connection)
        term.write("Checksum mismatch; download discarded.")
        return

    os.replace(part_path, destination)
    send_message(client.connection, {"status": "OK"})
    receive_message(client.connection)
    resumed = f", resumed from byte {offset}" if offset else ""
    term.write(
        f"Downloaded {name} ({size} bytes{resumed}) to {destination}, SHA-256 verified."
    )


def cmd_delete(client: Client, term: Terminal) -> None:
    name = term.ask("File name to delete: ").strip()
    response = client.request({"command": "DELETE", "name": name})
    term.write(response["response"])


COMMANDS = {
    "PING": cmd_ping,
    "LOGIN": cmd_login,
    "REGISTER": cmd_register,
    "LOGOUT": cmd_logout,
    "LIST": cmd_list,
    "UPLOAD": cmd_upload,
    "DOWNLOAD": cmd_download,
    "DELETE": cmd_delete,
}


def _read_disconnect_reason(sock: socket.socket) -> str:
    """Read the server's last message, or describe the closed connection."""
    try:
        message = receive_message(sock)
    except (ConnectionError, OSError, ValueError):
        return "Server closed the connection."
    return message.get("response") or "Server closed the connection."


def watch_for_disconnect(client: Client, term: Terminal) -> None:
    """Notice when the server goes away while the user is idle at the prompt.

    Reads the connection only when no command holds client.exclusive(), so it
    never takes a response that belongs to a request. Any data it finds while
    idle is unsolicited: a SHUTDOWN notice, or the server closing the connection.
    """
    sock = client.connection
    while not client.done.is_set():
        try:
            if not wait_for_data(sock, 0.5):
                continue
            with client.exclusive():
                if client.done.is_set():
                    return
                if not wait_for_data(sock, 0):
                    continue  # Data was consumed while we waited for the lock
                reason = _read_disconnect_reason(sock)
        except (OSError, ValueError):
            return  # Socket closed locally, so nothing left to watch

        client.disconnected = True
        term.write(f"\n{reason} Press Enter to exit.")
        return


def run_terminal(client: Client, term: Terminal) -> int:
    """Run the command loop, with a watcher that reports a server shutdown."""
    term.write("Connected securely. Type HELP for a list of commands.")
    Thread(target=watch_for_disconnect, args=(client, term), daemon=True).start()
    try:
        return _command_loop(client, term)
    finally:
        client.done.set()


def _command_loop(client: Client, term: Terminal) -> int:
    """Read commands until EXIT, end of input, or the connection is lost."""
    while True:
        try:
            line = term.ask(client.prompt())
        except EOFError:
            return 0

        if client.disconnected:
            term.write("Disconnected from the server.")
            return 1

        name = line.strip().upper()
        if not name:
            continue
        if name in ("EXIT", "QUIT"):
            return 0
        if name == "HELP":
            term.write(HELP_TEXT)
            continue

        handler = COMMANDS.get(name)
        if handler is None:
            term.write(f"Unknown command: {name}. Type HELP for a list of commands.")
            continue

        try:
            with client.exclusive():
                handler(client, term)
        except (ConnectionError, OSError, ValueError) as error:
            term.write(f"Connection to server lost: {error}")
            return 1


def main() -> int:
    tls_context = create_client_context()

    try:
        raw_connection = socket.create_connection(
            (CONNECT_HOST, PORT), timeout=REQUEST_TIMEOUT
        )
    except OSError as error:
        print(f"Could not connect to {CONNECT_HOST}:{PORT}: {error}")
        return 1

    with raw_connection:
        with tls_context.wrap_socket(
            raw_connection,
            server_hostname=SERVER_NAME,
        ) as connection:
            return run_terminal(Client(connection), Terminal())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(0)
