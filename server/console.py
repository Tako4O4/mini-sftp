"""Operator console for the server machine.

The console runs in the server's own terminal and is never reachable over the
network. Whoever can type into that terminal already controls the server's data
directory, so the console has no login of its own.
"""

from collections.abc import Callable

from server.auth import DEFAULT_DB, list_usernames
from server.storage import delete_user_file, iter_regular_files, user_files_dir

HELP_TEXT = """Server console commands:
  users                    list registered users
  files [user]             list files of one user, or of every user
  delete <user> <file>     delete one file belonging to a user
  help                     show this list
  shutdown                 stop the server and disconnect all clients (asks first)"""


def format_files(db_path, username: str) -> list[str]:
    """Lines describing one user's files."""
    directory = user_files_dir(db_path, username)
    if not directory.is_dir():
        return ["  (no files)"]

    lines = [f"  {size:>12}  {name}" for name, size in iter_regular_files(directory)]
    return lines or ["  (no files)"]


def run_console(
    db_path=DEFAULT_DB,
    ask: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    on_shutdown: Callable[[], None] | None = None,
) -> None:
    """Run console commands until `shutdown` is confirmed or input ends.

    Ending input (Ctrl-D) only closes the console; the server keeps running.
    `on_shutdown` is called once, after the user confirms `shutdown`.
    """
    write("Server console. Type help for commands.")

    while True:
        try:
            line = ask("server> ")
        except EOFError:
            return

        # maxsplit keeps file names that contain spaces intact.
        parts = line.strip().split(maxsplit=2)
        if not parts:
            continue
        command = parts[0].lower()

        if command == "shutdown":
            try:
                answer = ask(
                    "Shut down the server and disconnect all clients? "
                    "Type yes to confirm: "
                )
            except EOFError:
                answer = ""
            if answer.strip().lower() != "yes":
                write("Shutdown cancelled.")
                continue
            write("Shutting down the server...")
            if on_shutdown is not None:
                on_shutdown()
            return

        if command == "help":
            write(HELP_TEXT)

        elif command == "users":
            usernames = list_usernames(db_path)
            if not usernames:
                write("No users.")
            for username in usernames:
                write(username)

        elif command == "files":
            known = list_usernames(db_path)
            if len(parts) > 1:
                if parts[1] not in known:
                    write("No such user")
                    continue
                known = [parts[1]]
            if not known:
                write("No users.")
            for username in known:
                write(f"{username}:")
                for text in format_files(db_path, username):
                    write(text)

        elif command == "delete":
            if len(parts) < 3:
                write("Usage: delete <user> <file>")
                continue
            username, name = parts[1], parts[2]
            if username not in list_usernames(db_path):
                write("No such user")
                continue
            try:
                delete_user_file(user_files_dir(db_path, username), name)
            except FileNotFoundError:
                write("No such file")
            except ValueError as error:
                write(str(error))
            else:
                write(f"Deleted {username}/{name}")

        else:
            write(f"Unknown command: {command}. Type help for commands.")
