"""Per-user file storage: listing, name checks, and receiving uploads."""

import hashlib
import os
import re
import socket
import threading
import time
from pathlib import Path

from server.auth import USERNAME_PATTERN
from shared.protocol import MAX_CHUNK_SIZE, receive_bytes, send_bytes

FILES_DIR_NAME = "files"  # Stored next to the user database: data/files/<username>/
PARTIAL_SUFFIX = ".part"  # Unfinished uploads; hidden from LIST
PARTIAL_MAX_AGE = 7 * 24 * 60 * 60  # Seconds an unfinished upload is kept
MAX_LIST_ENTRIES = 1000  # Keeps a LIST response well under the 1 MB message limit
MAX_FILENAME_LENGTH = 255
MAX_UPLOAD_SIZE = 100 * 1024 * 1024  # 100 MiB per file
USER_QUOTA_BYTES = 200 * 1024 * 1024  # Total stored bytes allowed per user
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

# Bytes promised to uploads still in progress, per user directory. Guarded by
# _quota_lock so two simultaneous uploads cannot both pass the same check.
_quota_lock = threading.Lock()
_reserved_bytes: dict[str, int] = {}


class QuotaExceeded(ValueError):
    """An upload would take the user over USER_QUOTA_BYTES."""


def user_files_dir(db_path, username: str, create: bool = False) -> Path:
    """Return one user's file directory. Rejects names that are not usernames."""
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Invalid username")

    directory = Path(db_path).parent / FILES_DIR_NAME / username
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory


def iter_regular_files(directory: Path):
    """Yield (name, size) for regular files, sorted by name.

    Symlinks, subdirectories and unfinished uploads are skipped.
    """
    for path in sorted(directory.iterdir()):
        if path.name.endswith(PARTIAL_SUFFIX) or path.is_symlink():
            continue
        if not path.is_file():
            continue
        yield path.name, path.stat().st_size


def list_files(directory: Path) -> dict:
    """List a user's files as a response dict, capped at MAX_LIST_ENTRIES."""
    files = []
    for name, size in iter_regular_files(directory):
        if len(files) >= MAX_LIST_ENTRIES:
            return {
                "status": "ERROR",
                "response": f"Too many files to list (limit {MAX_LIST_ENTRIES})",
            }
        files.append({"name": name, "size": size})

    return {"status": "OK", "files": files}


def _confined(directory: Path, filename: str) -> Path:
    """Path of `filename` directly inside `directory`, or ValueError if it escapes.

    Symlinks are resolved first, so a link that points outside the directory is
    refused as well.
    """
    base = directory.resolve()
    if (base / filename).resolve().parent != base:
        raise ValueError("Invalid file name")
    return base / filename


def user_path(directory: Path, name) -> Path:
    """Path of a user's file `name`, after checking the name and the location."""
    validate_filename(name)
    return _confined(directory, name)


def partial_path(directory: Path, name: str) -> Path:
    """Where an unfinished upload of `name` is kept."""
    validate_filename(name)
    return _confined(directory, name + PARTIAL_SUFFIX)


def partial_size(directory: Path, name: str) -> int:
    """Bytes already received for an unfinished upload of `name`, or 0."""
    path = partial_path(directory, name)
    if path.is_file() and not path.is_symlink():
        return path.stat().st_size
    return 0


def remove_stale_partials(directory: Path, max_age: float = PARTIAL_MAX_AGE) -> int:
    """Delete unfinished uploads not written to for `max_age` seconds.

    Returns how many were removed.
    """
    if not directory.is_dir():
        return 0
    cutoff = time.time() - max_age
    removed = 0
    for path in directory.iterdir():
        if not path.name.endswith(PARTIAL_SUFFIX) or path.is_symlink():
            continue
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def stored_bytes(directory: Path) -> int:
    """Bytes a user is using: finished files plus unfinished uploads."""
    total = 0
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file():
            continue
        total += path.stat().st_size
    return total


def _would_exceed_quota(directory: Path, name: str, size: int) -> bool:
    """True if storing `name` in full (`size` bytes) would pass USER_QUOTA_BYTES.

    Caller must hold _quota_lock. The finished file and any unfinished upload of
    `name` are replaced, so their bytes are not counted twice. Bytes reserved by
    other uploads in progress count as used.
    """
    path = user_path(directory, name)
    replaced = path.stat().st_size if path.is_file() and not path.is_symlink() else 0
    replaced += partial_size(directory, name)
    used = stored_bytes(directory) + _reserved_bytes.get(str(directory.resolve()), 0)
    return used - replaced + size > USER_QUOTA_BYTES


def check_quota(directory: Path, name: str, size: int) -> None:
    """Raise QuotaExceeded if the upload would not fit. Reserves nothing."""
    with _quota_lock:
        if _would_exceed_quota(directory, name, size):
            raise QuotaExceeded(f"Quota exceeded: limit is {USER_QUOTA_BYTES} bytes")


def reserve_quota(directory: Path, name: str, size: int) -> None:
    """Check the quota and, if it fits, hold `size` bytes until release_quota."""
    key = str(directory.resolve())
    with _quota_lock:
        if _would_exceed_quota(directory, name, size):
            raise QuotaExceeded(f"Quota exceeded: limit is {USER_QUOTA_BYTES} bytes")
        _reserved_bytes[key] = _reserved_bytes.get(key, 0) + size


def release_quota(directory: Path, size: int) -> None:
    """Give back bytes held by reserve_quota. Call once the upload is finished."""
    key = str(directory.resolve())
    with _quota_lock:
        remaining = _reserved_bytes.get(key, 0) - size
        if remaining > 0:
            _reserved_bytes[key] = remaining
        else:
            _reserved_bytes.pop(key, None)


def discard_upload_data(connection: socket.socket, size: int) -> None:
    """Read and throw away the data frames of an upload that was refused.

    Keeps the connection in step with the client, which sends the data after READY.
    """
    received = 0
    while received < size:
        chunk = receive_bytes(connection)
        if not chunk or received + len(chunk) > size:
            raise ValueError("Upload data does not match the declared size")
        received += len(chunk)


def delete_user_file(directory: Path, name) -> None:
    """Delete one of a user's regular files. Raises FileNotFoundError if absent."""
    find_user_file(directory, name).unlink()


def validate_filename(name) -> None:
    """Accept only a plain file name: no paths, no hidden or partial files."""
    if not isinstance(name, str):
        raise ValueError("File name must be a string")
    if not 1 <= len(name) <= MAX_FILENAME_LENGTH:
        raise ValueError(f"File name must be 1-{MAX_FILENAME_LENGTH} characters")
    if name.startswith(".") or name.endswith(PARTIAL_SUFFIX):
        raise ValueError("Invalid file name")
    if any(char in name for char in "/\\") or any(ord(char) < 32 for char in name):
        raise ValueError("Invalid file name")


def validate_upload_request(request: dict) -> tuple[str, int, str]:
    """Check an UPLOAD header and return its (name, size, sha256)."""
    name = request.get("name")
    size = request.get("size")
    digest = request.get("sha256")

    validate_filename(name)
    if not isinstance(size, int) or isinstance(size, bool):
        raise ValueError("File size must be an integer")
    if not 0 <= size <= MAX_UPLOAD_SIZE:
        raise ValueError(f"File size must be 0-{MAX_UPLOAD_SIZE} bytes")
    if not isinstance(digest, str) or not SHA256_PATTERN.fullmatch(digest):
        raise ValueError("sha256 must be 64 lowercase hex characters")

    return name, size, digest


def _hash_prefix(path: Path, length: int, digest) -> None:
    """Feed the first `length` bytes of a file into `digest`."""
    remaining = length
    with path.open("rb") as file:
        while remaining > 0:
            chunk = file.read(min(MAX_CHUNK_SIZE, remaining))
            if not chunk:
                raise ValueError("Unfinished upload changed")
            digest.update(chunk)
            remaining -= len(chunk)


def receive_upload(
    connection: socket.socket,
    directory: Path,
    name: str,
    size: int,
    expected_sha256: str,
    offset: int = 0,
) -> dict:
    """Receive the rest of an upload into `<name>.part`, verify, then rename.

    `offset` bytes are already in the partial file from an earlier attempt, so
    only the remaining bytes are received. A checksum mismatch discards the data
    and returns an error, and the connection stays usable. A protocol error
    removes the partial file and raises. A lost connection keeps the partial
    file, so the upload can resume later.
    """
    final_path = user_path(directory, name)
    part_path = partial_path(directory, name)
    digest = hashlib.sha256()
    received = offset

    try:
        if offset:
            _hash_prefix(part_path, offset, digest)
        with part_path.open("ab" if offset else "wb") as part:
            while received < size:
                chunk = receive_bytes(connection)
                if not chunk or received + len(chunk) > size:
                    raise ValueError("Upload data does not match the declared size")
                part.write(chunk)
                digest.update(chunk)
                received += len(chunk)
    except OSError:
        raise  # Connection problem: keep the partial file for a later resume
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise

    if digest.hexdigest() != expected_sha256:
        part_path.unlink(missing_ok=True)
        return {"status": "ERROR", "response": "Checksum mismatch; upload discarded"}

    try:
        os.replace(part_path, final_path)
    except OSError:
        part_path.unlink(missing_ok=True)
        raise

    return {
        "status": "OK",
        "response": f"Uploaded '{name}' ({size} bytes)",
        "sha256": digest.hexdigest(),
    }


def find_user_file(directory: Path, name) -> Path:
    """Return the path of a file to download. Only plain regular files qualify."""
    validate_filename(name)
    if (directory / name).is_symlink():
        raise FileNotFoundError(name)  # Symlinks are never served or deleted
    path = user_path(directory, name)
    if not path.is_file():
        raise FileNotFoundError(name)
    return path


def describe_file(path: Path) -> tuple[int, str]:
    """Return (size, sha256) of a file, read in chunks."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(MAX_CHUNK_SIZE), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def send_file_data(
    connection: socket.socket, path: Path, size: int, offset: int = 0
) -> None:
    """Send the bytes of a file from `offset` up to `size` as data frames."""
    sent = offset
    with path.open("rb") as file:
        file.seek(offset)
        while sent < size:
            chunk = file.read(min(MAX_CHUNK_SIZE, size - sent))
            if not chunk:
                raise ValueError("File changed during download")
            send_bytes(connection, chunk)
            sent += len(chunk)
