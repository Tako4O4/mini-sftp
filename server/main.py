import signal
import socket
import ssl
import time
from dataclasses import dataclass
from threading import Event, Lock, Thread

from server.auth import DEFAULT_DB, create_user, verify_password
from server.console import run_console
from server.ratelimit import LoginLimiter
from server.storage import (
    QuotaExceeded,
    check_quota,
    delete_user_file,
    describe_file,
    discard_upload_data,
    find_user_file,
    list_files,
    partial_size,
    receive_upload,
    release_quota,
    remove_stale_partials,
    reserve_quota,
    send_file_data,
    user_files_dir,
    validate_upload_request,
)
from shared.config import BIND_HOST, IDLE_TIMEOUT, PORT
from shared.protocol import receive_message, send_message, wait_for_data
from shared.tls import certificate_warnings, create_server_context

# Commands that may run before login. Every other command needs a logged-in session.
PUBLIC_COMMANDS = {"LOGIN", "PING", "REGISTER"}

# Shared by all connections, so failures from every client are counted together.
LOGIN_LIMITER = LoginLimiter()


@dataclass
class Session:
    """State for one client connection."""

    username: str | None = None
    ip: str | None = None  # Client address, used for login rate limiting


def handle_login(
    message: dict, session: Session, db_path, limiter: LoginLimiter
) -> dict:
    """Check credentials and mark the session as logged in on success."""
    username = message.get("username")
    password = message.get("password")

    if not isinstance(username, str) or not isinstance(password, str):
        return {
            "status": "ERROR",
            "response": "LOGIN requires string username and password",
        }

    if session.username is not None:
        return {
            "status": "ERROR",
            "response": f"Already logged in as {session.username}; LOGOUT first",
        }

    if limiter.is_blocked(username, session.ip):
        return {
            "status": "ERROR",
            "response": "Too many failed login attempts. Try again later.",
        }

    if not verify_password(username, password, db_path):
        limiter.record_failure(username, session.ip)
        return {"status": "ERROR", "response": "Invalid username or password"}

    limiter.record_success(username)
    # Forget unfinished uploads nobody has continued for a week.
    remove_stale_partials(user_files_dir(db_path, username))
    session.username = username
    return {"status": "OK", "response": f"Logged in as {username}"}


def handle_register(message: dict, session: Session, db_path) -> dict:
    """Create a new account. Only allowed when not logged in."""
    username = message.get("username")
    password = message.get("password")

    if not isinstance(username, str) or not isinstance(password, str):
        return {
            "status": "ERROR",
            "response": "REGISTER requires string username and password",
        }

    if session.username is not None:
        return {
            "status": "ERROR",
            "response": "Log out before creating an account",
        }

    try:
        create_user(username, password, db_path)
    except ValueError as error:
        return {"status": "ERROR", "response": str(error)}

    return {
        "status": "OK",
        "response": f"Account '{username}' created. You can now LOGIN.",
    }


def handle_logout(session: Session) -> dict:
    """End the current login."""
    session.username = None
    return {"status": "OK", "response": "Logged out"}


def handle_list(session: Session, db_path) -> dict:
    """List the logged-in user's files."""
    directory = user_files_dir(db_path, session.username, create=True)
    return list_files(directory)


def handle_upload_header(message: dict, session: Session, db_path) -> dict:
    """Check an UPLOAD header. READY tells the client to send the file data.

    This early quota check spares the client a useless transfer. finish_upload
    checks again, because another upload may use the space first.
    """
    try:
        name, size, _ = validate_upload_request(message)
        directory = user_files_dir(db_path, session.username, create=True)
        check_quota(directory, name, size)
    except ValueError as error:
        return {"status": "ERROR", "response": str(error)}

    # Bytes an earlier, interrupted attempt already stored. The client resumes
    # from here. A partial file longer than the upload is useless: start over.
    offset = partial_size(directory, name)
    if offset > size:
        offset = 0
    return {"status": "READY", "response": "Send the file data", "offset": offset}


def finish_upload(
    connection: socket.socket, session: Session, request, db_path, offset: int = 0
):
    """Receive the rest of an UPLOAD that was accepted with READY at `offset`."""
    name, size, digest = validate_upload_request(request)
    directory = user_files_dir(db_path, session.username, create=True)
    remaining = size - offset  # Bytes the client is about to send

    if offset and partial_size(directory, name) != offset:
        # Another upload changed the unfinished file since READY. The client's
        # data no longer matches, so refuse it and let the client retry.
        discard_upload_data(connection, remaining)
        return {
            "status": "ERROR",
            "response": "The unfinished upload changed; please retry",
        }

    try:
        reserve_quota(directory, name, size)
    except QuotaExceeded as error:
        # The client has already started sending data. Read it so the
        # connection stays in step, then refuse.
        discard_upload_data(connection, remaining)
        return {"status": "ERROR", "response": str(error)}

    try:
        return receive_upload(connection, directory, name, size, digest, offset)
    finally:
        release_quota(directory, size)


def handle_delete(message: dict, session: Session, db_path) -> dict:
    """Delete one of the logged-in user's own files."""
    name = message.get("name")
    try:
        delete_user_file(user_files_dir(db_path, session.username), name)
    except FileNotFoundError:
        return {"status": "ERROR", "response": "No such file"}
    except ValueError as error:
        return {"status": "ERROR", "response": str(error)}
    return {"status": "OK", "response": f"Deleted '{name}'"}


def handle_download_header(message: dict, session: Session, db_path) -> dict:
    """Check a DOWNLOAD request and describe the file. READY means data follows."""
    try:
        path = find_user_file(
            user_files_dir(db_path, session.username), message.get("name")
        )
    except FileNotFoundError:
        return {"status": "ERROR", "response": "No such file"}
    except ValueError as error:
        return {"status": "ERROR", "response": str(error)}

    size, digest = describe_file(path)
    offset = message.get("offset", 0)  # Bytes the client already has
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return {"status": "ERROR", "response": "offset must be a non-negative integer"}
    if offset > size:
        offset = 0  # The client's copy is longer than the file: start over
    return {
        "status": "READY",
        "response": "Sending file data",
        "size": size,
        "sha256": digest,
        "offset": offset,
    }


def finish_download(
    connection: socket.socket, session: Session, request, db_path, header
):
    """Send the file data for a DOWNLOAD, then record the client's verdict."""
    name = request["name"]
    path = find_user_file(user_files_dir(db_path, session.username), name)
    send_file_data(connection, path, header["size"], header["offset"])

    verdict = receive_message(connection)  # Client's SHA-256 check result
    if verdict.get("status") == "OK":
        return {"status": "OK", "response": f"Downloaded '{name}'"}
    return {"status": "ERROR", "response": "Client reported a failed download"}


def handle_command(
    message: dict,
    session: Session | None = None,
    db_path=DEFAULT_DB,
    limiter: LoginLimiter | None = None,
) -> dict:
    """Process the received command and return a response."""
    if session is None:
        session = Session()
    if limiter is None:
        limiter = LOGIN_LIMITER

    command = message.get("command")
    if not isinstance(command, str):
        return {"status": "ERROR", "response": "Command must be a string"}

    if command not in PUBLIC_COMMANDS and session.username is None:
        return {"status": "ERROR", "response": "Login required"}

    if command == "LOGIN":
        return handle_login(message, session, db_path, limiter)

    if command == "REGISTER":
        return handle_register(message, session, db_path)

    if command == "LOGOUT":
        return handle_logout(session)

    if command == "LIST":
        return handle_list(session, db_path)

    if command == "UPLOAD":
        return handle_upload_header(message, session, db_path)

    if command == "DOWNLOAD":
        return handle_download_header(message, session, db_path)

    if command == "DELETE":
        return handle_delete(message, session, db_path)

    if command == "PING":
        return {"status": "OK", "response": "PONG"}

    return {"status": "ERROR", "response": f"Unknown command: {command}"}


def format_endpoint(address) -> str:
    """Render a client address as `ip:port`, bracketing IPv6 addresses."""
    if not address:
        return "unknown"
    host, port = address[0], address[1]
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def source_label(address, session: Session) -> str:
    """Name a client for log lines: its address, plus its username once logged in."""
    endpoint = format_endpoint(address)
    if session.username is None:
        return endpoint
    return f"{session.username} ({endpoint})"


MAX_LOGGED_NAME = 64


def log_name(value) -> str:
    """Render an untrusted name safely for one log line.

    repr() quotes the value and escapes control characters, so a name containing
    a newline cannot forge extra log lines. The length is capped.
    """
    if not isinstance(value, str):
        return "<invalid>"
    if len(value) > MAX_LOGGED_NAME:
        return repr(value[:MAX_LOGGED_NAME]) + "..."
    return repr(value)


KNOWN_COMMANDS = {
    "DELETE",
    "DOWNLOAD",
    "LIST",
    "LOGIN",
    "LOGOUT",
    "PING",
    "REGISTER",
    "UPLOAD",
}
DATA_COMMANDS = ("UPLOAD", "DOWNLOAD")  # Commands followed by raw file data
FILE_COMMANDS = ("UPLOAD", "DOWNLOAD", "DELETE")  # Commands that name a file


def command_for_log(request: dict) -> str:
    """Command name for logging: known names as-is, anything else escaped."""
    command = request.get("command")
    if isinstance(command, str) and command in KNOWN_COMMANDS:
        return command
    return log_name(command)


def command_detail(request: dict) -> str:
    """Extra log text naming the account or file a request is about, if any."""
    command = request.get("command")
    if command in ("LOGIN", "REGISTER"):
        return f" for user {log_name(request.get('username'))}"
    if command in FILE_COMMANDS:
        return f" file {log_name(request.get('name'))}"
    return ""


SHUTDOWN_NOTICE = "Server is shutting down. You have been disconnected."
POLL_INTERVAL = 1.0  # How often an idle connection checks for a shutdown


def wait_for_request(connection: socket.socket) -> str:
    """Wait for the client to send a request, checking for shutdown while waiting.

    Returns "ready", "shutdown" or "idle". Polling keeps the connection's read side
    open, so the handler can still send its shutdown notice over TLS.
    """
    waited = 0.0
    while True:
        if SHUTDOWN.is_set():
            return "shutdown"
        if wait_for_data(connection, POLL_INTERVAL):
            return "ready"
        waited += POLL_INTERVAL
        if waited >= IDLE_TIMEOUT:
            return "idle"


def notify_shutdown(connection: socket.socket) -> None:
    """Tell a client the server is going away. Best effort: it may already be gone."""
    try:
        send_message(connection, {"status": "SHUTDOWN", "response": SHUTDOWN_NOTICE})
    except OSError:
        pass


def handle_client(connection: socket.socket, db_path=DEFAULT_DB, address=None) -> None:
    """Handle requests on one connection until the client closes it."""
    session = Session(ip=address[0] if address else None)

    try:
        while True:
            state = wait_for_request(connection)
            if state == "shutdown":
                notify_shutdown(connection)
                return
            if state == "idle":
                raise TimeoutError("Client was idle too long")

            try:
                request = receive_message(connection)
            except ConnectionError:
                return  # Client closed the connection

            command = request.get("command")
            response = handle_command(request, session, db_path)

            if command in DATA_COMMANDS and response["status"] == "READY":
                header = response
                send_message(connection, header)  # Data frames follow this reply
                if command == "UPLOAD":
                    response = finish_upload(
                        connection, session, request, db_path, header["offset"]
                    )
                else:
                    response = finish_download(
                        connection, session, request, db_path, header
                    )

            # Log only the command name and outcome: requests can contain passwords.
            print(
                f"Command {command_for_log(request)} from "
                f"{source_label(address, session)}{command_detail(request)} "
                f"-> {response.get('status')}",
                flush=True,
            )
            send_message(connection, response)
    finally:
        print(f"Client {source_label(address, session)} disconnected", flush=True)


# Set by the operator console's `shutdown` command to stop accepting clients.
SHUTDOWN = Event()
SHUTDOWN_GRACE = 5  # Seconds clients get to finish after shutdown starts

# Live client connections, so a shutdown can close them. Guarded by _connections_lock.
_connections: set[ssl.SSLSocket] = set()
_connections_lock = Lock()


def close_all_connections() -> int:
    """Tell every live client the server is stopping, then disconnect them.

    Each handler notices within POLL_INTERVAL, sends its notice and exits. Clients
    still connected after SHUTDOWN_GRACE seconds are cut off. Returns how many
    clients were connected when shutdown started.
    """
    SHUTDOWN.set()
    with _connections_lock:
        live = list(_connections)

    deadline = time.monotonic() + SHUTDOWN_GRACE
    while time.monotonic() < deadline:
        with _connections_lock:
            if not _connections:
                return len(live)
        time.sleep(0.05)

    with _connections_lock:
        stragglers = list(_connections)
    for connection in stragglers:
        try:
            # Plain socket call, bypassing TLS, to force the stuck handler to stop.
            socket.socket.shutdown(connection, socket.SHUT_RDWR)
        except OSError:
            pass  # Already closed
    return len(live)


def serve_connection(
    connection: socket.socket, address, tls_context: ssl.SSLContext
) -> None:
    """Run the TLS handshake and session for one client. Runs in its own thread."""
    with connection:
        connection.settimeout(IDLE_TIMEOUT)

        try:
            with tls_context.wrap_socket(
                connection,
                server_side=True,
            ) as secure_connection:
                print(
                    f"TLS connection from {address} established: "
                    f"{secure_connection.version()}",
                    flush=True,
                )
                with _connections_lock:
                    _connections.add(secure_connection)
                try:
                    handle_client(secure_connection, address=address)
                finally:
                    with _connections_lock:
                        _connections.discard(secure_connection)
        except (ssl.SSLError, ConnectionError, OSError, ValueError) as error:
            print(f"Error handling client {address}: {error}", flush=True)


def serve(
    server: socket.socket, tls_context: ssl.SSLContext, stop: Event = SHUTDOWN
) -> None:
    """Accept clients, each in its own thread, until `stop` is set.

    The listening socket must have a timeout so the loop can notice `stop`.
    """
    while not stop.is_set():
        try:
            connection, address = server.accept()
        except TimeoutError:
            continue

        print(f"Client connected from {address}", flush=True)
        Thread(
            target=serve_connection,
            args=(connection, address, tls_context),
            daemon=True,
        ).start()


def main() -> None:
    for warning in certificate_warnings():
        print(f"WARNING: {warning}", flush=True)

    tls_context = create_server_context()

    # The operator console runs beside the accept loop. Its `shutdown` command
    # (after confirmation) sets SHUTDOWN; Ctrl-C also stops the server.
    Thread(
        target=run_console, kwargs={"on_shutdown": SHUTDOWN.set}, daemon=True
    ).start()

    # `docker stop` and systemd send SIGTERM. Treat it like the console's shutdown,
    # so connected clients are told and the server exits cleanly.
    signal.signal(signal.SIGTERM, lambda signum, frame: SHUTDOWN.set())

    with socket.create_server((BIND_HOST, PORT)) as server:
        server.settimeout(1)  # Lets serve() check SHUTDOWN once a second
        print(f"Secure server listening on {BIND_HOST}:{PORT}", flush=True)
        try:
            serve(server, tls_context)
        finally:
            disconnected = close_all_connections()
            print(
                f"Server shut down. Disconnected {disconnected} client(s).",
                flush=True,
            )


if __name__ == "__main__":
    main()
