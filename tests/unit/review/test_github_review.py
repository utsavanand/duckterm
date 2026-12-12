import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from duckterm.review import chat, github, workspace

NOTE = {"path": "src/a.py", "from": 3, "to": 5, "text": "cap this", "side": "RIGHT"}
ONE_LINE = {"path": "src/b.py", "from": 9, "to": 9, "text": "typo", "side": "LEFT"}


def github_answers(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[dict[str, Any]]:
    """Fake GitHub: each request gets the next answer (a dict, or an HTTP status
    with a message); returns the JSON bodies that were posted."""
    posted: list[dict[str, Any]] = []
    queue = list(answers)

    class Opener:
        def open(self, request: Any, timeout: float) -> Any:
            posted.append(json.loads(request.data))
            answer = queue.pop(0)
            if isinstance(answer, tuple):
                status, message = answer
                body = io.BytesIO(json.dumps({"message": message}).encode())
                raise urllib.error.HTTPError(request.full_url, status, message, {}, body)  # type: ignore[arg-type]
            return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(github.urllib.request, "build_opener", lambda redirect: Opener())
    return posted


def test_line_notes_post_as_comments_on_their_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = github_answers(monkeypatch, {"id": 1, "html_url": "u", "state": "CHANGES_REQUESTED"})
    result = github.post_review("o/r", 9, "REQUEST_CHANGES", "See notes", "t", [NOTE, ONE_LINE])
    assert posted == [
        {
            "event": "REQUEST_CHANGES",
            "body": "See notes",
            "comments": [
                {"path": "src/a.py", "line": 5, "side": "RIGHT", "body": "cap this"}
                | {"start_line": 3, "start_side": "RIGHT"},
                {"path": "src/b.py", "line": 9, "side": "LEFT", "body": "typo"},
            ],
        }
    ]
    assert result["comments"] == 2 and result["folded"] == 0


def test_a_note_outside_the_diff_folds_the_notes_into_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = github_answers(
        monkeypatch,
        (422, "Line could not be resolved"),
        {"id": 2, "html_url": "u", "state": "CHANGES_REQUESTED"},
    )
    result = github.post_review("o/r", 9, "REQUEST_CHANGES", "See notes", "t", [NOTE])
    assert "comments" not in posted[1]
    assert posted[1]["body"] == "See notes\n\n**src/a.py:3-5**\ncap this"
    assert result["comments"] == 0 and result["folded"] == 1


def test_githubs_refusal_on_your_own_pr_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = (422, "Can not request changes on your own pull request")
    github_answers(monkeypatch, own, own)
    with pytest.raises(github.GitHubError, match="your own pull request"):
        github.post_review("o/r", 9, "REQUEST_CHANGES", "See notes", "t", [NOTE])
    github_answers(monkeypatch, own)
    with pytest.raises(github.GitHubError, match="your own pull request"):
        github.post_review("o/r", 9, "REQUEST_CHANGES", "See notes", "t")


@pytest.mark.parametrize(
    "notes",
    [
        "x",
        [{"path": "a", "from": 5, "to": 3, "text": "t"}],
        [{"path": "a", "from": 1, "to": 1, "text": " "}],
        [{"path": "a", "from": True, "to": 1, "text": "t"}],
        [{"path": "a", "from": 1, "to": 1, "text": "t", "side": "UP"}],
    ],
)
def test_malformed_notes_are_refused(notes: Any) -> None:
    with pytest.raises(ValueError):
        github.review_notes(notes)


def test_sent_fix_requests_are_kept_for_their_head(tmp_path: Path) -> None:
    def at(head: str) -> workspace.Target:
        return workspace.Target(
            repo=str(tmp_path), ref="9", slug="o/r", branch="b", pr=None, base="main",
            base_ref="main", head_ref="b", head_sha=head, base_sha="0",
        )  # fmt: skip

    target = at("1111")
    chat.record_sent(target, "release", to="inbox", text="rebase it", row="merge", session="s1")
    chat.record_sent(target, "blast", to="github", text="add tests", row="blast", url="u")
    assert [(r["row"], r["to"]) for r in chat.sent(target)] == [
        ("merge", "inbox"),
        ("blast", "github"),
    ]
    # Recording a send keeps the chat transcript, and a new head starts empty.
    chat._append(target, {"q": "q", "a": "a", "citations": [], "at": 1})
    assert len(chat.sent(target)) == 2 and len(chat.transcript(target)) == 1
    assert chat.sent(at("2222")) == []
