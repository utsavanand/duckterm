"""Only explicit reporting/assignment creates tasks; no governance is attached."""

import sqlite3

import pytest
from tests.runtime.test_session_api import call, enroll

from duckterm.core.folder_messages import FolderMessages
from duckterm.core.session_api import APIError
from duckterm.persistence.history import HistoryStore


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    h = HistoryStore(tmp_path / "tasks.sqlite")
    for key, folder in (("a", "work"), ("b", "work"), ("c", "other")):
        h.record(
            {"_id": key, "_ts": 1, "session_key": key, "event_type": "SessionStart", "test": True}
        )
        h.set_meta(key, name=key, group=folder)
    creds = {
        key: enroll(h, key, root) for key, root in (("a", "work"), ("b", "work"), ("c", "other"))
    }
    yield h, creds
    h.close()


def task(h, creds, method="POST", path="/tasks", body=None):
    return call(h, creds, method, path, body)[1]


def assignment(h, assign=True, key="one"):
    service = FolderMessages(h)
    recipients = service.recipients("work")
    return service.send(
        "work",
        {
            "identity": recipients["identity"],
            "target": {"kind": "session", "id": "b"},
            "recipients": ["b"],
            "text": "  Review layout\n",
            "request_key": key,
            "assign": assign,
        },
    )


def test_explicit_start_handoff_and_optional_completion(rig):
    h, creds = rig
    row = task(h, creds["a"], body={"title": "Review layout"})["task"]
    identity = row["id"]
    assert row["status"] == "in_progress"
    handed = task(h, creds["a"], path=f"/tasks/{identity}/handoff", body={"session": "b"})["task"]
    assert (
        handed["id"] == identity and handed["owner_session"] == "b" and handed["folder"] == "work"
    )
    for status in ("parked", "done", "in_progress"):
        result = task(h, creds["b"], "PATCH", f"/tasks/{identity}", {"status": status})["task"]
        assert result["status"] == status and result["note"] == ""
    task(h, creds["b"], "PATCH", "/self", {"activity": "Checking contrast"})
    assert (
        task(h, creds["a"], "GET", "/tasks?folder=work")["tasks"][0]["activity"]
        == "Checking contrast"
    )
    assert h._conn.execute("SELECT count(*) FROM session_questions").fetchone()[0] == 0


def test_scopes_and_ordinary_mail_never_create_tasks(rig):
    h, creds = rig
    assignment(h, False)
    assert h.folder_tasks.list_tasks() == []
    row = task(h, creds["a"], body={"title": "One task"})["task"]
    for method, path, body in (
        ("GET", "/tasks?folder=work", {}),
        ("PATCH", f"/tasks/{row['id']}", {"status": "done"}),
    ):
        with pytest.raises(APIError) as exc:
            task(h, creds["c"], method, path, body)
        assert exc.value.status == 403
    question = call(
        h,
        {**creds["a"], "idempotency-key": "peer"},
        "POST",
        "/questions",
        {"target_session_id": "b", "question": "@b do this"},
    )[1]
    call(h, creds["b"], "POST", f"/questions/{question['id']}/accept")
    assert len(h.folder_tasks.list_tasks()) == 1


def test_assignment_and_mail_share_one_transaction_and_retry(rig, monkeypatch):
    h, _ = rig
    first = assignment(h)
    assert assignment(h) == first
    rows = h.folder_tasks.list_tasks()
    assert len(rows) == 1 and rows[0]["title"] == "  Review layout\n"
    assert rows[0]["id"] == first["dispatch"]["recipients"][0]["message_id"]
    with pytest.raises(APIError):
        assignment(h, False)

    def fail(*args, **kwargs):
        raise OSError("task write failed")

    monkeypatch.setattr(h.folder_tasks, "start", fail)
    with pytest.raises(OSError):
        assignment(h, key="two")
    assert (
        h._conn.execute("SELECT count(*) FROM session_questions WHERE sender='owner'").fetchone()[0]
        == 1
    )
    assert len(h.folder_tasks.list_tasks()) == 1


def test_retry_after_chat_save_failure_keeps_one_assignment(rig, monkeypatch):
    h, _ = rig
    append = h.folder_chats.append

    def fail(*args, **kwargs):
        raise OSError("chat persistence failed")

    monkeypatch.setattr(h.folder_chats, "append", fail)
    with pytest.raises(OSError):
        assignment(h)
    monkeypatch.setattr(h.folder_chats, "append", append)
    assignment(h)
    assert len(h.folder_tasks.list_tasks()) == 1
    assert (
        h._conn.execute("SELECT count(*) FROM session_questions WHERE sender='owner'").fetchone()[0]
        == 1
    )


def test_archive_failure_prevents_drop(tmp_path, monkeypatch):
    from duckterm.core.folder_tasks import migrate

    conn = sqlite3.connect(tmp_path / "legacy.sqlite")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE session_work(id TEXT)")
    conn.execute("INSERT INTO session_work VALUES ('legacy')")
    conn.commit()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr("duckterm.core.folder_tasks.private_write", fail)
    with pytest.raises(OSError):
        migrate(conn, tmp_path)
    assert conn.execute("SELECT id FROM session_work").fetchone()[0] == "legacy"
    conn.close()


def test_oldest_active_first_and_folder_rename_preserves_identity(rig):
    h, creds = rig
    one = task(h, creds["a"], body={"title": "Old"})["task"]
    two = task(h, creds["b"], body={"title": "New"})["task"]
    h._conn.execute("UPDATE folder_tasks SET created_at=1 WHERE id=?", (one["id"],))
    h._conn.commit()
    assert [row["id"] for row in h.folder_tasks.list_tasks()] == [one["id"], two["id"]]
    task(h, creds["a"], "PATCH", f"/tasks/{one['id']}", {"status": "done"})
    assert h.folder_tasks.list_tasks()[0]["id"] == two["id"]
    h.move_folder("work", "renamed")
    assert h.folder_tasks.get(one["id"])["folder"] == "renamed"


def test_scoped_task_read_does_not_disclose_relocated_owner_activity(rig):
    h, creds = rig
    task(h, creds["b"], body={"title": "Public work"})
    h.set_meta("b", group="other", name="private name")
    h._conn.execute(
        "UPDATE session_api_members SET activity='private activity' WHERE session_key='b'"
    )
    h._conn.commit()
    row = task(h, creds["a"], "GET", "/tasks?folder=work")["tasks"][0]
    assert row["owner_name"] is None and row["activity"] is None


def test_default_list_follows_owned_open_tasks_after_folder_move(rig):
    h, creds = rig
    active = task(h, creds["a"], body={"title": "Active"})["task"]
    parked = task(h, creds["a"], body={"title": "Parked"})["task"]
    done = task(h, creds["a"], body={"title": "Done"})["task"]
    peer = task(h, creds["b"], body={"title": "Peer"})["task"]
    foreign = task(h, creds["c"], body={"title": "Other root"})["task"]
    task(h, creds["a"], "PATCH", f"/tasks/{parked['id']}", {"status": "parked"})
    task(h, creds["a"], "PATCH", f"/tasks/{done['id']}", {"status": "done"})
    # Historical tasks owned by the caller outside its current grant stay hidden.
    for folder in ("other", "work-unrelated"):
        h.folder_tasks.start(folder, "a", "Old grant")
    h.set_meta("a", group="work/subfolder")
    rows = task(h, creds["a"], "GET")["tasks"]
    assert [row["id"] for row in rows] == [active["id"], parked["id"]]
    assert all(row["owner_session"] == "a" for row in rows)
    assert all(row["folder"] == "work" for row in rows)
    assert all(row["owner_name"] == "a" for row in rows)
    # Explicit folder views still include peers and completed tasks.
    explicit = task(h, creds["a"], "GET", "/tasks?folder=work")["tasks"]
    assert {row["id"] for row in explicit} == {active["id"], parked["id"], done["id"], peer["id"]}
    assert foreign["id"] not in {row["id"] for row in rows + explicit}
    with pytest.raises(APIError) as exc:
        task(h, creds["a"], "GET", "/tasks?folder=other")
    assert exc.value.status == 403
    assert task(h, creds["a"], "GET", "/tasks?folder=work/subfolder")["tasks"] == []
    # The discovered historical row is still actionable through the same API.
    task(h, creds["a"], "PATCH", f"/tasks/{active['id']}", {"status": "done"})
    assert [row["id"] for row in task(h, creds["a"], "GET")["tasks"]] == [parked["id"]]


@pytest.mark.parametrize(
    "source_folder,target_folder",
    [("work/core", "work/release"), ("work/core", "work"), ("work", "work/release")],
)
def test_handoff_moves_task_and_preserves_history_and_discovery(rig, source_folder, target_folder):
    h, creds = rig
    h.set_meta("a", group=source_folder, name="main-dev")
    h.set_meta("b", group=target_folder, name="release-dev")
    row = task(h, creds["a"], body={"title": "Review release"})["task"]
    path = f"/tasks/{row['id']}"
    note = "Keep this evidence.\nDo not publish yet."
    task(h, creds["a"], "PATCH", path, {"status": "parked", "note": note})
    handed = task(h, creds["a"], path=path + "/handoff", body={"session": "b"})["task"]
    assert handed["owner_session"] == "b" and handed["folder"] == target_folder
    assert handed["note"] == note + f"\nHanded off from {source_folder} by main-dev."
    for key in ("id", "title", "created_at"):
        assert handed[key] == row[key]
    assert handed["status"] == "parked"
    assert task(h, creds["a"], "GET")["tasks"] == []
    assert [r["id"] for r in task(h, creds["b"], "GET")["tasks"]] == [row["id"]]
    assert row["id"] in h.folder_tasks.handoff_context("b")
    # Retrying an already completed handoff does not duplicate the trail.
    repeated = task(h, creds["a"], path=path + "/handoff", body={"session": "b"})["task"]
    assert repeated == handed
    returned = task(h, creds["b"], path=path + "/handoff", body={"session": "a"})["task"]
    assert returned["note"] == handed["note"] + f"\nHanded off from {target_folder} by release-dev."
    assert returned["folder"] == source_folder


def test_handoff_outside_shared_root_never_changes_task(rig):
    h, creds = rig
    h.set_meta("a", group="work/core")
    row = task(h, creds["a"], body={"title": "Private task"})["task"]
    for folder in ("other", "work-unrelated/release"):
        h.set_meta("c", group=folder)
        with pytest.raises(APIError) as exc:
            task(h, creds["a"], path=f"/tasks/{row['id']}/handoff", body={"session": "c"})
        assert exc.value.status == 404
        assert h.folder_tasks.get(row["id"]) == row
    with pytest.raises(APIError) as exc:
        task(h, creds["c"], path=f"/tasks/{row['id']}/handoff", body={"session": "b"})
    assert exc.value.status == 403
    assert h.folder_tasks.get(row["id"]) == row


def test_handoff_full_note_fails_atomically_without_losing_evidence(rig):
    h, creds = rig
    h.set_meta("a", group="work/core")
    h.set_meta("b", group="work/release")
    row = task(h, creds["a"], body={"title": "Keep the full note"})["task"]
    path = f"/tasks/{row['id']}"
    before = task(h, creds["a"], "PATCH", path, {"note": "é" * 8192})["task"]
    with pytest.raises(APIError) as exc:
        task(h, creds["a"], path=path + "/handoff", body={"session": "b"})
    assert exc.value.status == 413
    assert h.folder_tasks.get(row["id"]) == before
    # Same-folder handoff does not add text or reject an existing full note.
    h.set_meta("b", group="work/core")
    handed = task(h, creds["a"], path=path + "/handoff", body={"session": "b"})["task"]
    assert handed["owner_session"] == "b" and handed["note"] == before["note"]


@pytest.mark.parametrize("target_folder", ["work", "work/release"])
def test_signed_approval_task_cannot_be_reassigned(rig, target_folder):
    h, creds = rig
    h.set_meta("b", group=target_folder)
    with h._conn:
        row = h.folder_tasks.start("work", "a", "Merge approved head", identity="approval-test")
    with pytest.raises(APIError) as exc:
        task(h, creds["a"], path=f"/tasks/{row['id']}/handoff", body={"session": "b"})
    assert exc.value.status == 403
    assert h.folder_tasks.get(row["id"]) == row


@pytest.mark.parametrize("peer_folder", ["work/core", "work/release"])
@pytest.mark.parametrize("recipient", ["b", "c"])
def test_peer_cannot_take_or_redirect_another_owners_task(rig, peer_folder, recipient):
    h, creds = rig
    h.set_meta("a", group="work/core")
    h.set_meta("b", group=peer_folder)
    h.set_meta("c", group="work/qa")
    creds["c"] = enroll(h, "c", "work")
    row = task(h, creds["a"], body={"title": "Owner work"})["task"]
    assert row["id"] in {r["id"] for r in task(h, creds["b"], "GET", "/tasks?folder=work")["tasks"]}
    with pytest.raises(APIError) as exc:
        task(h, creds["b"], path=f"/tasks/{row['id']}/handoff", body={"session": recipient})
    assert exc.value.status == 403
    assert h.folder_tasks.get(row["id"]) == row
    assert row["id"] in h.folder_tasks.handoff_context("a")
    assert task(h, creds["b"], "GET")["tasks"] == []


@pytest.mark.parametrize("approval", [False, True])
@pytest.mark.parametrize("change", [{"status": "done"}, {"status": "parked"}, {"note": "Replaced"}])
def test_peer_cannot_update_task_even_when_visible(rig, approval, change):
    h, creds = rig
    with h._conn:
        row = h.folder_tasks.start(
            "work", "a", "Owner work", identity="approval-owner" if approval else None
        )
    with pytest.raises(APIError) as exc:
        task(h, creds["b"], "PATCH", f"/tasks/{row['id']}", change)
    assert exc.value.status == 403
    assert h.folder_tasks.get(row["id"]) == row
    # The actual recipient may still keep its own task status and notes current.
    updated = task(h, creds["a"], "PATCH", f"/tasks/{row['id']}", change)["task"]
    assert all(updated[key] == value for key, value in change.items())


def test_handoff_retry_is_read_only_after_recipient_moves(rig):
    h, creds = rig
    row = task(h, creds["a"], body={"title": "Deliver once"})["task"]
    path = f"/tasks/{row['id']}/handoff"
    handed = task(h, creds["a"], path=path, body={"session": "b"})["task"]
    h.set_meta("b", group="work/release")
    repeated = task(h, creds["a"], path=path, body={"session": "b"})["task"]
    assert repeated == handed
    assert h.folder_tasks.get(row["id"]) == handed
    # A former owner cannot take the task back or edit it after handoff.
    with pytest.raises(APIError) as exc:
        task(h, creds["a"], path=path, body={"session": "a"})
    assert exc.value.status == 403
    with pytest.raises(APIError) as exc:
        task(h, creds["a"], "PATCH", f"/tasks/{row['id']}", {"status": "done"})
    assert exc.value.status == 403
    assert h.folder_tasks.get(row["id"]) == handed
