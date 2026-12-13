"""Local rollback copies made before schema changes, independent of cloud backup."""

import contextlib
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from duckterm.persistence.backup import _database


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _owned(path: Path) -> dict[str, object] | None:
    """Only our verified copies participate in retention; other files stay put."""
    marker = path.with_suffix(".sqlite.json")
    if path.is_symlink() or marker.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(marker.read_text())
        if (
            not isinstance(data, dict)
            or data.get("kind") != "duckterm-pre-migration-v1"
            or type(data.get("created_ns")) is not int
            or data.get("sha256") != _digest(path)
        ):
            return None
        return data
    except (OSError, ValueError):
        return None


def _publish_json(path: Path, value: dict[str, object], *, replace: bool = False) -> None:
    fd, name = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(value, output)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        if replace:
            os.replace(temporary, path)  # Only an intent created under our lock.
        else:
            os.link(temporary, path)  # Never replace an existing user file.
    finally:
        temporary.unlink(missing_ok=True)


def _sync_directory(path: Path) -> None:
    # Windows does not expose directory handles through os.open. The database
    # and marker files are still flushed before publication on that platform.
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _lock(directory: Path) -> Iterator[None]:
    """Serialize publication and recovery; the OS releases this lock on a crash."""
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    lock_path = directory / ".migration.lock"
    if lock_path.is_symlink():
        raise RuntimeError("Migration lock must not be a symbolic link")
    fd = os.open(lock_path, flags, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise RuntimeError("Migration lock must be a regular file")
        if sys.platform == "win32":
            import msvcrt

            if os.fstat(stream.fileno()).st_size == 0:
                stream.write(b"0")
                stream.flush()
            deadline = time.monotonic() + 120
            while True:
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Another migration backup is still running") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX)
            yield


def _recover(target: Path, intent: Path, expected: dict[str, object]) -> None:
    """Only a durable intent permits recovery or removal of our staging file."""
    if not intent.exists() and not intent.is_symlink():
        return
    if intent.is_symlink():
        raise RuntimeError(f"Unverified migration intent preserved at {intent}")
    try:
        pending = json.loads(intent.read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Unverified migration intent preserved at {intent}") from exc
    if (
        not isinstance(pending, dict)
        or pending.get("kind") != "duckterm-migration-intent-v1"
        or pending.get("expected") != expected
        or not isinstance(pending.get("temporary"), str)
        or not re.fullmatch(r"\.migration-[0-9a-f]{32}\.sqlite", pending["temporary"])
        or pending.get("state") not in ("copying", "ready")
    ):
        raise RuntimeError(f"Unverified migration intent preserved at {intent}")
    temporary = target.parent / pending["temporary"]
    if temporary.is_symlink() or (temporary.exists() and not temporary.is_file()):
        raise RuntimeError(f"Unverified migration staging file preserved at {temporary}")
    marker = target.with_suffix(".sqlite.json")
    if pending["state"] == "copying":
        # The intent was synced before this randomly named staging file could
        # be created. No public copy is published until the state is ready.
        if target.exists() or target.is_symlink() or marker.exists() or marker.is_symlink():
            raise RuntimeError(f"Unverified migration backup preserved at {target}")
    else:
        metadata = pending.get("metadata")
        if (
            not isinstance(metadata, dict)
            or metadata.get("kind") != "duckterm-pre-migration-v1"
            or type(metadata.get("created_ns")) is not int
            or not isinstance(metadata.get("sha256"), str)
            or any(metadata.get(key) != value for key, value in expected.items())
        ):
            raise RuntimeError(f"Unverified migration intent preserved at {intent}")
        for candidate in (target, temporary):
            if candidate.is_symlink() or (
                candidate.exists()
                and (not candidate.is_file() or _digest(candidate) != metadata["sha256"])
            ):
                raise RuntimeError(f"Changed migration backup preserved at {candidate}")
        if not target.exists():
            if not temporary.exists():
                raise RuntimeError(f"Migration staging copy missing; intent preserved at {intent}")
            os.link(temporary, target)
        if marker.exists() or marker.is_symlink():
            if _owned(target) != metadata:
                raise RuntimeError(f"Changed migration metadata preserved at {marker}")
        else:
            _publish_json(marker, metadata)
        _sync_directory(target.parent)
    _remove_staging(temporary)
    intent.unlink()
    _sync_directory(target.parent)


def _remove_staging(temporary: Path) -> None:
    # SQLite can leave a rollback journal if the process dies during backup.
    # Only sidecars of this intent-owned, random staging name are eligible.
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(temporary) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and not sidecar.is_file()):
            raise RuntimeError(f"Unverified migration sidecar preserved at {sidecar}")
        sidecar.unlink(missing_ok=True)
    temporary.unlink(missing_ok=True)


def before_migration(path: Path, source_schema: int, target_schema: int, version: str) -> Path:
    """Fail before migration if a complete private rollback copy cannot be saved."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[ab]|rc)?[0-9]*", version):
        raise ValueError("Invalid version for migration backup")
    directory = path.parent / "backups"
    if directory.is_symlink():
        raise RuntimeError("Migration backup directory must not be a symbolic link")
    directory.mkdir(mode=0o700, exist_ok=True)
    with _lock(directory):
        return _before_migration(path, source_schema, target_schema, version, directory)


def _before_migration(
    path: Path, source_schema: int, target_schema: int, version: str, directory: Path
) -> Path:
    target = directory / f"pre-{version}.sqlite"
    marker = target.with_suffix(".sqlite.json")
    intent = directory / f".pre-{version}.pending.json"
    expected: dict[str, object] = {
        "database": path.name,
        "source_schema": source_schema,
        "target_schema": target_schema,
        "version": version,
    }
    _recover(target, intent, expected)
    if target.exists() or target.is_symlink() or marker.exists() or marker.is_symlink():
        prior = _owned(target)
        if prior and all(prior.get(key) == value for key, value in expected.items()):
            _sync_directory(directory)
            _retain_copies(directory, path.name, target)
            return target
        raise RuntimeError(
            f"Existing migration backup is unverified at {target}; move this copy and its "
            "metadata to a safe location before retrying. No source data was changed."
        )

    temporary = directory / f".migration-{uuid.uuid4().hex}.sqlite"
    pending: dict[str, object] = {
        "kind": "duckterm-migration-intent-v1",
        "expected": expected,
        "temporary": temporary.name,
        "state": "copying",
    }
    # Persist ownership before allocating the large file, so even a kill during
    # SQLite backup leaves a recoverable staging file, not an anonymous orphan.
    _publish_json(intent, pending)
    _sync_directory(directory)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        _database(path, temporary)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        metadata: dict[str, object] = {
            "kind": "duckterm-pre-migration-v1",
            **expected,
            "created_ns": time.time_ns(),
            "sha256": _digest(temporary),
        }
        pending.update(state="ready", metadata=metadata)
        _publish_json(intent, pending, replace=True)
        _sync_directory(directory)
    except Exception:
        _remove_staging(temporary)
        intent.unlink(missing_ok=True)
        raise
    # Same path for normal completion and restart after a killed process. It
    # verifies bytes before finishing either half of the file/metadata pair.
    _recover(target, intent, expected)

    _retain_copies(directory, path.name, target)
    return target


def _retain_copies(directory: Path, database: str, target: Path) -> None:
    # Keep two successfully published copies for this database. A missing,
    # modified or unmarked file is never deleted by this housekeeping.
    owned = []
    for candidate in directory.glob("pre-*.sqlite"):
        info = _owned(candidate)
        if info and info.get("database") == database:
            created = info["created_ns"]
            if isinstance(created, int):
                owned.append((created, candidate))
    for _, old in sorted(owned, reverse=True)[2:]:
        if old == target:
            continue
        try:
            old.unlink()
            old.with_suffix(".sqlite.json").unlink(missing_ok=True)
        except OSError:
            pass  # Retaining an extra rollback copy must not prevent startup.
