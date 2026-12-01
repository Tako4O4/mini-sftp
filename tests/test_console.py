import pytest

from server.auth import create_user
from server.console import run_console
from server.main import Session, handle_command
from server.storage import delete_user_file, user_files_dir


def _setup(tmp_path):
    db_path = tmp_path / "users.db"
    create_user("Alice", "alice-password", db_path)
    create_user("Bob", "bob-password", db_path)
    alice_dir = user_files_dir(db_path, "Alice", create=True)
    bob_dir = user_files_dir(db_path, "Bob", create=True)
    (alice_dir / "a.txt").write_bytes(b"alpha")  # 5 bytes
    (alice_dir / "my file.txt").write_bytes(b"abc")  # 3 bytes
    (bob_dir / "b.txt").write_bytes(b"bb")  # 2 bytes
    return db_path


def _logged_in(db_path, username, password):
    session = Session(ip="10.0.0.1")
    response = handle_command(
        {"command": "LOGIN", "username": username, "password": password},
        session,
        db_path,
    )
    assert response["status"] == "OK"
    return session


# --- storage -----------------------------------------------------------------


def test_delete_user_file_removes_regular_file(tmp_path):
    db_path = _setup(tmp_path)
    directory = user_files_dir(db_path, "Alice")

    delete_user_file(directory, "a.txt")

    assert not (directory / "a.txt").exists()


def test_delete_missing_file_raises(tmp_path):
    db_path = _setup(tmp_path)
    with pytest.raises(FileNotFoundError):
        delete_user_file(user_files_dir(db_path, "Alice"), "nothing.txt")


def test_delete_never_follows_symlinks(tmp_path):
    db_path = _setup(tmp_path)
    directory = user_files_dir(db_path, "Alice")
    target = tmp_path / "outside.txt"
    target.write_bytes(b"keep me")
    (directory / "link.txt").symlink_to(target)

    with pytest.raises(FileNotFoundError):
        delete_user_file(directory, "link.txt")

    assert target.read_bytes() == b"keep me"


@pytest.mark.parametrize("name", ["../b.txt", "a/b", ".hidden", "x.part", ""])
def test_delete_rejects_invalid_names(tmp_path, name):
    db_path = _setup(tmp_path)
    with pytest.raises(ValueError):
        delete_user_file(user_files_dir(db_path, "Alice"), name)


# --- user DELETE command -----------------------------------------------------


def test_user_deletes_own_file(tmp_path):
    db_path = _setup(tmp_path)
    session = _logged_in(db_path, "Alice", "alice-password")

    response = handle_command({"command": "DELETE", "name": "a.txt"}, session, db_path)

    assert response == {"status": "OK", "response": "Deleted 'a.txt'"}
    assert not (user_files_dir(db_path, "Alice") / "a.txt").exists()


def test_user_cannot_delete_another_users_file(tmp_path):
    db_path = _setup(tmp_path)
    session = _logged_in(db_path, "Alice", "alice-password")

    response = handle_command({"command": "DELETE", "name": "b.txt"}, session, db_path)

    assert response == {"status": "ERROR", "response": "No such file"}
    assert (user_files_dir(db_path, "Bob") / "b.txt").exists()


def test_delete_requires_login(tmp_path):
    db_path = _setup(tmp_path)
    response = handle_command(
        {"command": "DELETE", "name": "a.txt"}, Session(), db_path
    )
    assert response == {"status": "ERROR", "response": "Login required"}


def test_delete_rejects_bad_name_over_protocol(tmp_path):
    db_path = _setup(tmp_path)
    session = _logged_in(db_path, "Alice", "alice-password")

    response = handle_command(
        {"command": "DELETE", "name": "../b.txt"}, session, db_path
    )

    assert response["status"] == "ERROR"
    assert (user_files_dir(db_path, "Bob") / "b.txt").exists()


# --- operator console --------------------------------------------------------


def _console(db_path, commands):
    lines = iter(commands)

    def ask(prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None  # what a closed terminal looks like

    output = []
    run_console(db_path, ask=ask, write=output.append)
    return output


def test_console_lists_users_and_files(tmp_path):
    db_path = _setup(tmp_path)

    output = _console(db_path, ["users", "files"])

    assert output[1:3] == ["Alice", "Bob"]
    assert "Alice:" in output
    assert "Bob:" in output
    assert any(line.endswith("5  a.txt") for line in output)
    assert any(line.endswith("3  my file.txt") for line in output)
    assert any(line.endswith("2  b.txt") for line in output)


def test_console_files_for_one_user(tmp_path):
    db_path = _setup(tmp_path)

    output = _console(db_path, ["files Bob", "files Nobody"])

    assert output[1] == "Bob:"
    assert output[2].endswith("2  b.txt")
    assert "No such user" in output


def test_console_delete_handles_spaces_and_errors(tmp_path):
    db_path = _setup(tmp_path)

    output = _console(
        db_path,
        [
            "delete Alice my file.txt",
            "delete Alice my file.txt",  # already gone
            "delete Nobody x.txt",
            "delete Bob",
            "delete Bob ../Alice/a.txt",
        ],
    )

    assert "Deleted Alice/my file.txt" in output
    assert "No such file" in output
    assert "No such user" in output
    assert "Usage: delete <user> <file>" in output
    assert not (user_files_dir(db_path, "Alice") / "my file.txt").exists()
    assert (user_files_dir(db_path, "Alice") / "a.txt").exists()


def test_console_unknown_command_and_end_of_input(tmp_path):
    db_path = _setup(tmp_path)

    output = _console(db_path, ["frobnicate"])  # input ends without `shutdown`

    assert "Unknown command: frobnicate. Type help for commands." in output


def test_shutdown_needs_yes_to_confirm(tmp_path):
    db_path = _setup(tmp_path)
    called = []
    output = []
    run_console(
        db_path,
        ask=_script(["shutdown", "no", "users"]),
        write=output.append,
        on_shutdown=lambda: called.append(True),
    )
    assert called == []
    assert "Shutdown cancelled." in output
    assert "Alice" in output  # console kept running after the cancel


def test_shutdown_confirmed_calls_callback_and_stops(tmp_path):
    db_path = _setup(tmp_path)
    called = []
    output = []
    run_console(
        db_path,
        ask=_script(["shutdown", "yes", "users"]),
        write=output.append,
        on_shutdown=lambda: called.append(True),
    )
    assert called == [True]
    assert "Shutting down the server..." in output
    assert "Alice" not in output


def test_shutdown_cancelled_when_input_ends_at_confirmation(tmp_path):
    db_path = _setup(tmp_path)
    called = []
    output = []
    run_console(
        db_path,
        ask=_script(["shutdown"]),  # input closes at the confirmation prompt
        write=output.append,
        on_shutdown=lambda: called.append(True),
    )
    assert called == []
    assert "Shutdown cancelled." in output


def _script(lines):
    """An `ask` that returns the scripted lines, then reports end of input."""
    remaining = iter(lines)

    def ask(prompt):
        try:
            return next(remaining)
        except StopIteration:
            raise EOFError from None

    return ask


def test_exit_is_no_longer_a_command(tmp_path):
    db_path = _setup(tmp_path)
    output = _console(db_path, ["exit"])
    assert "Unknown command: exit. Type help for commands." in output
