import sqlite3
from pathlib import Path

import pytest

from duckterm import __version__
from duckterm.persistence import history, migration_backup


def source(path, version=11):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE saved_work (value TEXT)")
    conn.execute("INSERT INTO saved_work VALUES ('keep this decision')")
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    return conn


def test_migration_snapshot_includes_wal_and_keeps_original_schema(tmp_path):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    assert Path(str(path) + "-wal").stat().st_size > 0
    store = history.HistoryStore(path)
    backup = tmp_path / "backups" / f"pre-{__version__}.sqlite"
    with sqlite3.connect(backup) as saved:
        assert saved.execute("PRAGMA user_version").fetchone()[0] == 11
        assert saved.execute("SELECT value FROM saved_work").fetchone()[0] == "keep this decision"
        assert saved.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not saved.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone()
    assert backup.stat().st_mode & 0o777 == 0o600
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == history._SCHEMA_VERSION
    assert store._conn.execute("SELECT value FROM saved_work").fetchone()[0] == "keep this decision"
    store._conn.close()
    conn.close()


def test_backup_failure_stops_before_migration(tmp_path, monkeypatch):
    path = tmp_path / "db.sqlite"
    conn = source(path)

    def fail(*args):
        raise OSError("fixture disk full")

    monkeypatch.setattr(migration_backup, "_database", fail)
    with pytest.raises(OSError, match="disk full"):
        history.HistoryStore(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone()
    assert list((tmp_path / "backups").iterdir()) == []
    conn.close()


def test_metadata_failure_can_retry_without_losing_existing_copies(tmp_path, monkeypatch):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    prior = migration_backup.before_migration(path, 11, 12, "0.4.1")
    original = prior.read_bytes()
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("fixture metadata disk full")

        patch.setattr(migration_backup, "_publish_json", fail)
        with pytest.raises(OSError, match="metadata disk full"):
            migration_backup.before_migration(path, 11, 12, "0.4.2")
    assert prior.read_bytes() == original
    assert not (prior.parent / "pre-0.4.2.sqlite").exists()
    assert migration_backup.before_migration(path, 11, 12, "0.4.2").is_file()
    conn.close()


@pytest.mark.parametrize("version", [history._SCHEMA_VERSION, 999])
def test_current_or_newer_schema_never_creates_a_backup(tmp_path, version):
    path = tmp_path / "db.sqlite"
    conn = source(path, version)
    if version > history._SCHEMA_VERSION:
        with pytest.raises(history.SchemaTooNewError):
            history.HistoryStore(path)
    else:
        store = history.HistoryStore(path)
        store._conn.close()
    assert not (tmp_path / "backups").exists()
    conn.close()


def test_empty_new_database_needs_no_rollback_copy(tmp_path):
    store = history.HistoryStore(tmp_path / "db.sqlite")
    assert not (tmp_path / "backups").exists()
    store._conn.close()


def test_unversioned_existing_database_gets_a_copy(tmp_path):
    path = tmp_path / "db.sqlite"
    conn = source(path, 0)
    store = history.HistoryStore(path)
    assert (tmp_path / "backups" / f"pre-{__version__}.sqlite").is_file()
    store._conn.close()
    conn.close()


def test_retry_keeps_first_snapshot_and_retention_only_removes_owned_copies(tmp_path):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    first = migration_backup.before_migration(path, 11, 12, "0.4.1")
    original = first.read_bytes()
    conn.execute("INSERT INTO saved_work VALUES ('new activity')")
    conn.commit()
    assert migration_backup.before_migration(path, 11, 12, "0.4.1") == first
    assert first.read_bytes() == original
    unrelated = first.parent / "pre-personal.sqlite"
    unrelated.write_bytes(b"personal backup")
    legacy = tmp_path / "db.sqlite.before-saved-state-v12"
    legacy.write_bytes(b"older rollback")
    second = migration_backup.before_migration(path, 11, 12, "0.4.2")
    third = migration_backup.before_migration(path, 11, 12, "0.4.3")
    assert not first.exists()
    assert not first.with_suffix(".sqlite.json").exists()
    assert second.is_file() and third.is_file()
    assert unrelated.read_bytes() == b"personal backup"
    assert legacy.read_bytes() == b"older rollback"
    conn.close()


@pytest.mark.parametrize("symlink", [False, True])
def test_existing_unowned_file_is_never_replaced(tmp_path, symlink):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    directory = tmp_path / "backups"
    directory.mkdir()
    target = directory / "pre-0.4.1.sqlite"
    personal = tmp_path / "personal"
    personal.write_bytes(b"do not change")
    if symlink:
        target.symlink_to(personal)
    else:
        target.write_bytes(personal.read_bytes())
    with pytest.raises(RuntimeError, match="unverified"):
        migration_backup.before_migration(path, 11, 12, "0.4.1")
    assert target.read_bytes() == personal.read_bytes() == b"do not change"
    conn.close()


def test_changed_old_backup_is_preserved_during_retention(tmp_path):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    first = migration_backup.before_migration(path, 11, 12, "0.4.1")
    first.write_bytes(b"user replaced this file")
    for version in ("0.4.2", "0.4.3", "0.4.4"):
        migration_backup.before_migration(path, 11, 12, version)
    assert first.read_bytes() == b"user replaced this file"
    conn.close()


def test_backup_directory_symlink_does_not_write_elsewhere(tmp_path):
    path = tmp_path / "db.sqlite"
    conn = source(path)
    other = tmp_path / "personal-backups"
    other.mkdir()
    (tmp_path / "backups").symlink_to(other, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symbolic link"):
        migration_backup.before_migration(path, 11, 12, "0.4.1")
    assert list(other.iterdir()) == []
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
    conn.close()


def test_directory_sync_is_not_attempted_on_windows(tmp_path, monkeypatch):
    def fail(*args):
        raise AssertionError("Windows cannot open directories for fsync")

    with monkeypatch.context() as patch:
        patch.setattr(migration_backup.os, "name", "nt")
        patch.setattr(migration_backup.os, "open", fail)
        migration_backup._sync_directory(tmp_path)
