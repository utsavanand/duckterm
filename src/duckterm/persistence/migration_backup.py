"""Local rollback copies made before schema changes, independent of cloud backup."""

import hashlib
import json
import os
import re
import tempfile
import time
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


def _publish_json(path: Path, value: dict[str, object]) -> None:
    fd, name = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(value, output)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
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


def before_migration(path: Path, source_schema: int, target_schema: int, version: str) -> Path:
    """Fail before migration if a complete private rollback copy cannot be saved."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[ab]|rc)?[0-9]*", version):
        raise ValueError("Invalid version for migration backup")
    directory = path.parent / "backups"
    if directory.is_symlink():
        raise RuntimeError("Migration backup directory must not be a symbolic link")
    directory.mkdir(mode=0o700, exist_ok=True)
    target = directory / f"pre-{version}.sqlite"
    marker = target.with_suffix(".sqlite.json")
    if target.exists() or target.is_symlink() or marker.exists() or marker.is_symlink():
        prior = _owned(target)
        if prior and all(
            prior.get(key) == value
            for key, value in {
                "database": path.name,
                "source_schema": source_schema,
                "target_schema": target_schema,
                "version": version,
            }.items()
        ):
            _sync_directory(directory)
            return target
        raise RuntimeError(f"Existing migration backup is unverified; preserve it at {target}")

    fd, name = tempfile.mkstemp(prefix=".migration-", suffix=".sqlite", dir=directory)
    os.close(fd)
    temporary = Path(name)
    published = False
    try:
        # Existing bounded SQLite backup includes committed WAL data and checks
        # integrity. It does not instantiate HistoryStore or change source rows.
        _database(path, temporary)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        checksum = _digest(temporary)
        os.link(temporary, target)
        published = True
        _publish_json(
            marker,
            {
                "kind": "duckterm-pre-migration-v1",
                "database": path.name,
                "source_schema": source_schema,
                "target_schema": target_schema,
                "version": version,
                "created_ns": time.time_ns(),
                "sha256": checksum,
            },
        )
        _sync_directory(directory)
    except Exception:
        # If metadata publication failed, remove only the link we just created.
        # Otherwise the next startup could not distinguish it from a user file.
        if published and not marker.exists() and target.exists() and target.samefile(temporary):
            target.unlink()
        raise
    finally:
        temporary.unlink(missing_ok=True)

    # Keep two successfully published copies for this database. A missing,
    # modified or unmarked file is never deleted by this housekeeping.
    owned = []
    for candidate in directory.glob("pre-*.sqlite"):
        info = _owned(candidate)
        if info and info.get("database") == path.name:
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
    return target
