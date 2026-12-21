"""The Mac's push notifier: which events push, to which phones, and how often."""

import asyncio
import json
import secrets

import pytest

from duckterm.core import events
from duckterm.editions import LITE
from duckterm.mobile import account, push, sealed
from duckterm.mobile.bridge import Bridge
from duckterm.mobile.grants import Grants
from duckterm.mobile.push import PLAINTEXT_BYTES, QUIET_SECONDS, Notifier
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

ALLOWED, WAITING = "a" * 32, "b" * 32
PUSH_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
# 2026-11-29 20:00 UTC, the Mac's clock sealed into each push.
WALL = 1795982400.0


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    history = HistoryStore(tmp_path / "state.sqlite", edition=LITE)
    server = Server(history=history, edition=LITE)
    history.record(
        {
            "_id": "push",
            "_ts": 1,
            "event_type": "SessionStart",
            "session_key": "agent",
            "test": True,
        }
    )
    # The row stays test:true on disk; the notifier sees it as an ordinary agent.
    session = history.session
    history.session = lambda key: (
        {**session(key), "test": False} if key == "agent" else session(key)
    )
    history.set_meta("agent", name="main-qa-2")
    grants = Grants(tmp_path)
    tokens = {}
    for phone_id in (ALLOWED, WAITING):
        claims = {
            "phone_id": phone_id,
            "phone_name": "Utsav's iPhone",
            "login": "octo",
            "nonce": secrets.token_hex(16),
            "expires_at": 2**40,
        }
        tokens[phone_id] = secrets.token_urlsafe(32)
        device = grants.claim_account(tokens[phone_id], claims, "1234")
        if phone_id == ALLOWED:
            grants.approve(
                device["id"], capabilities=["status:read", "conversation:read", "session:send"]
            )
    # A phone paired by invitation has no account to push through.
    invite = grants.invite()["invite"]
    grants.approve(grants.claim(invite, secrets.token_urlsafe(32), "QR iPhone")["id"])
    server.phone_tokens = tokens
    yield server, tmp_path
    history.purge_test_sessions()
    history.close()


def run_notifier(server, directory, published, now):
    sent = []

    def send(_directory, phones, kind, messages):
        sent.append((phones, kind))
        server.sealed_messages.append(messages)
        if kind == "finished":
            raise account.AccountError("Can't reach the sign-in service")

    server.sealed_messages = []
    notifier = Notifier(
        server, directory, send=send, clock=lambda: now[0], wall=lambda: WALL, window=0.01
    )

    # Wait for each event to be handled, not a fixed time: delivery makes two thread
    # hops, which a loaded CI runner can stretch past any sleep.
    drained = asyncio.Event()
    kind = notifier.kind

    def watched(event):
        if event.get("event_type") == "test-drained":
            drained.set()
        return kind(event)

    notifier.kind = watched

    async def run():
        task = asyncio.create_task(notifier.run())
        await asyncio.sleep(0)
        for event, advance in published:
            now[0] += advance
            drained.clear()
            server.bus.publish(event)
            server.bus.publish({"event_type": "test-drained"})
            await asyncio.wait_for(drained.wait(), 5)
            if notifier.flushing is not None:
                await notifier.flushing
        task.cancel()

    asyncio.run(run())
    return sent


def test_only_allowed_account_phones_hear_about_waiting_and_finished_agents(app):
    server, directory = app
    agent = {"session_key": "agent"}
    sent = run_notifier(
        server,
        directory,
        [
            ({"event_type": events.NOTIFICATION, **agent}, 0),
            # Inside the quiet window: a second request for the owner adds nothing.
            ({"event_type": events.PERMISSION_REQUEST, **agent}, 1),
            ({"event_type": events.PRE_TOOL_USE, **agent}, QUIET_SECONDS),
            ({"event_type": events.STOP, **agent}, 0),
            # But an agent that needs the owner right after another finished still pushes,
            # and a service that can't be reached never stops the notifier.
            ({"event_type": events.NOTIFICATION, **agent}, 1),
            ({"event_type": events.STOP, "session_key": "agent", "test": True}, QUIET_SECONDS),
        ],
        [1000.0],
    )
    assert sent == [([ALLOWED], "attention"), ([ALLOWED], "finished"), ([ALLOWED], "attention")]


def opened(messages):
    message = messages[ALLOWED]
    return json.loads(sealed.unseal(sealed.decode_key(PUSH_KEY), message["sealed"])), message


def give_key(server, directory, phone=ALLOWED, key=PUSH_KEY, notify=None):
    (directory / "ducky-bridge.json").write_text("{}")
    headers = {"authorization": "Ducky " + server.phone_tokens[phone]}
    body = json.dumps({"key": key, **({"notify": notify} if notify else {})}).encode()
    return asyncio.run(Bridge(server, directory).dispatch("POST", "/v2/push-key", headers, body))


def test_the_push_names_the_agent_and_why_sealed_for_the_phone_alone(app):
    server, directory = app
    assert give_key(server, directory)[0] == 200
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": "Start the Kaho run now?"}
    )
    agent = {"session_key": "agent"}
    run_notifier(
        server,
        directory,
        [
            (
                {"event_type": events.NOTIFICATION, "notification_type": "owner_question", **agent},
                0,
            ),
            (
                {
                    "event_type": events.PERMISSION_REQUEST,
                    "tool_name": "Bash",
                    "tool_input": {"command": "git push origin main"},
                    **agent,
                },
                QUIET_SECONDS,
            ),
            ({"event_type": events.STOP, **agent}, QUIET_SECONDS),
        ],
        [1000.0],
    )
    asked, approval, finished = (opened(m) for m in server.sealed_messages)
    assert asked[0] == {
        "kind": "attention",
        "session": "agent",
        "name": "main-qa-2",
        "title": "Question · main-qa-2",
        "reason": "Start the Kaho run now?",
        "reply": True,
        "level": "active",
        "at": int(WALL),
    }
    assert (approval[0]["title"], approval[0]["reason"]) == (
        "Approve · main-qa-2",
        "Run git push",
    )
    assert approval[0]["reply"] is False and approval[0]["level"] == "time-sensitive"
    assert (finished[0]["title"], finished[0]["reason"], finished[0]["level"]) == (
        "Finished · main-qa-2",
        "Ended its turn",
        "passive",
    )
    # One opaque tag per agent groups and replaces its pushes; it isn't the session key.
    assert (
        asked[1]["thread"]
        == finished[1]["thread"]
        == sealed.thread(sealed.decode_key(PUSH_KEY), "agent", "2026-11-29")
    )
    assert "Kaho" not in asked[1]["sealed"] and set(server.sealed_messages[0]) == {ALLOWED}


def test_a_phone_without_reading_or_sending_access_gets_less(app):
    server, directory = app
    give_key(server, directory)
    with Grants(directory).locked(write=True) as state:
        for device in state["devices"].values():
            if device.get("account", {}).get("phone_id") == ALLOWED:
                device["capabilities"] = ["status:read"]
    server.relay.add({"session_key": "agent", "kind": "question", "question": "Secret plan?"})
    run_notifier(
        server, directory, [({"event_type": events.NOTIFICATION, "session_key": "agent"}, 0)], [1.0]
    )
    content, _ = opened(server.sealed_messages[0])
    assert content["reason"] == "Needs you" and content["reply"] is False


def test_a_long_question_and_name_fit_the_sealed_limit_in_bytes(app):
    server, directory = app
    give_key(server, directory)
    server.history.set_meta("agent", name="エージェント" * 40)
    server.relay.add({"session_key": "agent", "kind": "question", "question": "確認" * 400})
    run_notifier(
        server, directory, [({"event_type": events.NOTIFICATION, "session_key": "agent"}, 0)], [1.0]
    )
    plaintext = sealed.unseal(
        sealed.decode_key(PUSH_KEY), server.sealed_messages[0][ALLOWED]["sealed"]
    )
    content = json.loads(plaintext)
    assert len(plaintext) <= PLAINTEXT_BYTES and b"\\u" not in plaintext
    assert content["reason"].startswith("確認") and content["reason"].endswith("…")
    assert len(content["name"]) == 80


def test_idle_notices_stay_quiet_and_each_agent_that_needs_you_pushes(app):
    server, directory = app
    server.history.record(
        {
            "_id": "other",
            "_ts": 2,
            "event_type": "SessionStart",
            "session_key": "other",
            "test": True,
        }
    )
    session = server.history.session
    server.history.session = lambda key: (
        {**session(key), "test": False} if key == "other" else session(key)
    )
    sent = run_notifier(
        server,
        directory,
        [
            (
                {
                    "event_type": events.NOTIFICATION,
                    "notification_type": "idle_prompt",
                    "session_key": "agent",
                },
                0,
            ),
            ({"event_type": events.NOTIFICATION, "session_key": "agent"}, 1),
            ({"event_type": events.NOTIFICATION, "session_key": "other"}, 1),
            ({"event_type": events.NOTIFICATION, "session_key": "agent"}, 1),
        ],
        [1000.0],
    )
    assert sent == [([ALLOWED], "attention"), ([ALLOWED], "attention")]
    # No key yet: the relay's fixed words, nothing sealed.
    assert server.sealed_messages == [{}, {}]


def test_only_an_allowed_account_phone_can_hand_over_a_valid_push_key(app):
    server, directory = app
    assert give_key(server, directory, key="not-a-key")[0] == 400
    assert give_key(server, directory, phone=WAITING)[0] == 403
    assert give_key(server, directory)[0] == 200
    targets = Grants(directory).push_targets()
    assert [(t["phone_id"], t["push_key"]) for t in targets] == [(ALLOWED, PUSH_KEY)]
    # Revoking the phone forgets its key with it.
    grants = Grants(directory)
    with grants.locked() as state:
        identifier = next(
            key
            for key, value in state["devices"].items()
            if value.get("account", {}).get("phone_id") == ALLOWED
        )
    grants.revoke(identifier)
    assert Grants(directory).push_targets() == []
    assert PUSH_KEY not in (directory / "ducky-grants.json").read_text()


@pytest.mark.parametrize(
    ("refusal", "retried"),
    [
        # A service from before sealed pushes refuses the extra field: the fixed words still go.
        ("invalid_request", True),
        # A current service refusing a bad message must not quietly drop to the fixed words.
        ("invalid_messages", False),
    ],
)
def test_only_a_service_that_predates_sealed_pushes_gets_the_fixed_words(
    tmp_path, refusal, retried
):
    from duckterm.helpers.private_files import private_write

    private_write(
        tmp_path / account.ACCOUNT_FILE,
        json.dumps({"session_token": "s", "cloud_url": "https://relay.example"}),
    )
    bodies = []

    def call(_method, _url, body, _headers):
        bodies.append(body)
        if "messages" in body:
            raise account.AccountError(f"Sign-in service refused the request ({refusal})")
        return {"sent": 1}

    message = {"sealed": "x" * 66, "thread": "0" * 16}
    if retried:
        account.notify(tmp_path, [ALLOWED], "attention", {ALLOWED: message}, call=call)
    else:
        with pytest.raises(account.AccountError):
            account.notify(tmp_path, [ALLOWED], "attention", {ALLOWED: message}, call=call)
    assert [set(body) for body in bodies] == [{"phones", "kind", "messages"}] + (
        [{"phones", "kind"}] if retried else []
    )


def test_a_long_reason_is_cut_by_bytes_to_fill_the_limit():
    # A CJK character is three bytes: cutting by bytes keeps the reason near the limit
    # instead of losing two thirds of it.
    content = {"kind": "attention", "session": "agent", "name": "a", "reason": "確認" * 600}
    plaintext = push._plaintext({**content, "reply": True, "at": 1})
    assert PLAINTEXT_BYTES - 8 <= len(plaintext) <= PLAINTEXT_BYTES
    assert json.loads(plaintext)["reason"].endswith("…")


def test_a_lone_surrogate_is_replaced_and_a_failed_push_stops_nothing(app):
    server, directory = app
    give_key(server, directory)
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": json.loads('"rm \\ud800"')}
    )
    calls = []

    def send(_directory, phones, kind, messages):
        calls.append(messages)
        if len(calls) == 1:
            raise RuntimeError("relay answered nonsense")

    ticks = iter(range(1000, 2000, QUIET_SECONDS))
    notifier = Notifier(
        server, directory, send=send, clock=lambda: next(ticks), wall=lambda: WALL, window=0.01
    )

    async def run():
        task = asyncio.create_task(notifier.run())
        await asyncio.sleep(0)
        for event in (
            {"event_type": events.NOTIFICATION, "session_key": "agent"},
            {"event_type": events.STOP, "session_key": "agent"},
        ):
            server.bus.publish(event)
            await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(run())
    asked, finished = (opened(m)[0] for m in calls)
    assert asked["reason"] == "rm ?"
    assert finished["reason"] == "Ended its turn"


def add_agent(server, key, name):
    server.history.record(
        {"_id": key, "_ts": 2, "event_type": "SessionStart", "session_key": key, "test": True}
    )
    session = server.history.session
    server.history.session = lambda k: {**session(k), "test": False} if k == key else session(k)
    server.history.set_meta(key, name=name)


def test_agents_finishing_together_make_one_quiet_push_and_one_that_needs_you_is_left_out(app):
    server, directory = app
    give_key(server, directory)
    add_agent(server, "rd", "release-dev")
    add_agent(server, "ap", "autopilot")
    sent = []
    server.sealed_messages = []

    def send(_directory, phones, kind, messages):
        sent.append(kind)
        server.sealed_messages.append(messages)

    notifier = Notifier(server, directory, send=send, wall=lambda: WALL, window=0.1)

    async def run():
        task = asyncio.create_task(notifier.run())
        await asyncio.sleep(0)
        for event in (
            {"event_type": events.STOP, "session_key": "rd"},
            {"event_type": events.STOP, "session_key": "agent"},
            {"event_type": events.STOP, "session_key": "ap"},
            # main-qa-2 asks something before the window closes: it is not "finished".
            {"event_type": events.NOTIFICATION, "session_key": "agent"},
        ):
            server.bus.publish(event)
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(run())
    assert sent == ["attention", "finished"]
    finished = opened(server.sealed_messages[1])[0]
    assert finished["title"] == "2 agents finished"
    assert finished["reason"] == "release-dev, autopilot"
    assert finished["level"] == "passive" and finished["reply"] is False


@pytest.mark.parametrize(
    ("options", "choices"),
    [
        (["Full journey", "Chat only"], ["Full journey", "Chat only"]),
        # More than a notification shows, or one too long for a button: answered in Ducky.
        (["a", "b", "c", "d"], None),
        (["Yes", "x" * 41], None),
        ([], None),
        # Anything a one-tap reply shouldn't send: a harness command the send refuses,
        # a second line, a bidi override that reorders the label.
        (["Yes", "/clear"], None),
        (["!rm -rf ~", "No"], None),
        (["#tag", "No"], None),
        (["Yes\nno", "No"], None),
        (["Yes", "\u202eon"], None),
        # Whitespace before a command still reaches the harness as a command.
        ([" /clear", "No"], None),
        (["\u00a0/clear", "No"], None),
        (["\u3000!rm -rf ~", "No"], None),
        # Blank-looking, or a lone surrogate that would fail the whole push.
        (["   ", "No"], None),
        (["\u3164", "No"], None),
        (["Yes\ud800", "No"], None),
        (["\u0301\u0301", "No"], None),
        (["\u2800", "No"], None),
        # A choice that quotes a token would put it on the lock screen.
        (["ghp_" + "a" * 36, "No"], None),
    ],
)
def test_a_question_with_a_few_short_choices_offers_them_as_answers(app, options, choices):
    server, directory = app
    give_key(server, directory)
    server.relay.add(
        {
            "session_key": "agent",
            "kind": "question",
            "question": "Run the full journey on build 13?",
            "options": options,
        }
    )
    run_notifier(
        server, directory, [({"event_type": events.NOTIFICATION, "session_key": "agent"}, 0)], [1.0]
    )
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2"
    assert content.get("choices") == choices
    assert content["reply"] is True


def test_a_menu_question_opens_the_agent_without_buttons_or_reply(app):
    """A menu is answered in the agent's terminal; a pasted reply is refused there."""
    server, directory = app
    give_key(server, directory)
    server.relay.add(
        {
            "session_key": "agent",
            "kind": "choice",
            "questions": [{"question": "Which tests?", "options": ["Full journey", "Chat only"]}],
        }
    )
    run_notifier(
        server, directory, [({"event_type": events.NOTIFICATION, "session_key": "agent"}, 0)], [1.0]
    )
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2"
    assert "choices" not in content and content["reply"] is False


def test_claudes_ask_user_question_is_a_question_not_an_approval(app):
    server, directory = app
    give_key(server, directory)
    event = {
        "event_type": events.PERMISSION_REQUEST,
        "session_key": "agent",
        "tool_name": "AskUserQuestion",
        "tool_input": {
            "questions": [
                {
                    "question": "Run the full journey on build 13? It takes an hour.",
                    "options": [{"label": "Full journey"}, {"label": "Chat only"}],
                }
            ]
        },
    }
    run_notifier(server, directory, [(event, 0)], [1.0])
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2"
    assert content["reason"] == "Run the full journey on build 13?"
    assert content["level"] == "active" and content["reply"] is False
    assert "choices" not in content


def test_claudes_permission_prompt_for_a_question_is_not_an_approval(app):
    server, directory = app
    give_key(server, directory)
    event = {
        "event_type": events.NOTIFICATION,
        "session_key": "agent",
        "notification_type": "permission_prompt",
        "message": "Claude needs your permission to use AskUserQuestion",
    }
    run_notifier(server, directory, [(event, 0)], [1.0])
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2"
    assert content["level"] == "active" and content["reply"] is False


def test_a_batch_emptied_by_attention_sends_nothing_more(app, capsys):
    server, directory = app
    give_key(server, directory)
    sent = []

    def send(_directory, phones, kind, messages):
        sent.append(kind)

    notifier = Notifier(server, directory, send=send, wall=lambda: WALL, window=0.05)

    async def run():
        task = asyncio.create_task(notifier.run())
        await asyncio.sleep(0)
        for event in (
            {"event_type": events.STOP, "session_key": "agent"},
            {"event_type": events.NOTIFICATION, "session_key": "agent"},
        ):
            server.bus.publish(event)
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(run())
    assert sent == ["attention"]
    assert "Ducky push failed" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("tool", "tool_input", "reason"),
    [
        (
            "Bash",
            {"command": "python3 - <<'PY'\nfrom pathlib import Path\np=Path('RETRO.md')\nPY"},
            "Run a 4-line Python script on RETRO.md",
        ),
        ("Bash", {"command": "git push origin main"}, "Run git push"),
        ("Bash", {"command": "cd ios && swift test --filter Tiles"}, "Run swift test"),
        (
            "Bash",
            {"command": "pytest tests/runtime/test_ducky_push.py -x"},
            "Run pytest on test_ducky_push.py",
        ),
        ("Edit", {"file_path": "/repo/ios/App/HomeView.swift"}, "Edit HomeView.swift"),
        ("Write", {"file_path": "/repo/NOTES.md", "content": "x" * 900}, "Write NOTES.md"),
        ("WebFetch", {"url": "https://example.com/a"}, "Use WebFetch: https://example.com/a"),
        # A command's arguments never reach the lock screen: not a token, not a private path.
        ("Bash", {"command": "cat /Users/owner/.ssh/id_rsa"}, "Run cat"),
        (
            "Bash",
            {"command": "openssl enc -aes-256-cbc -k hunter2 -in a.txt"},
            "Run openssl enc on a.txt",
        ),
        ("Bash", {"command": 'curl -H "Bearer abc123def" https://x.io'}, "Run curl"),
        ("Bash", {"command": "API_TOKEN=s3cr3tvalue make deploy"}, "Run make deploy"),
        ("Bash", {"command": "sshpass -p hunter2 ssh host"}, "Run sshpass"),
        # A multi-line command names its program, never the token set before it.
        (
            "Bash",
            {"command": "GITHUB_TOKEN=ghp_abcdefghijklmnop1234 ./deploy.sh\necho done"},
            "Run a 2-line deploy.sh command on deploy.sh",
        ),
    ],
)
def test_an_approval_says_what_it_allows_in_one_short_line(app, tool, tool_input, reason):
    server, directory = app
    give_key(server, directory)
    event = {
        "event_type": events.PERMISSION_REQUEST,
        "session_key": "agent",
        "tool_name": tool,
        "tool_input": tool_input,
    }
    run_notifier(server, directory, [(event, 0)], [1.0])
    content = opened(server.sealed_messages[0])[0]
    assert content["reason"] == reason and len(content["reason"]) <= push.REASON_CHARS


# What a tool's other text still shows is cleared of credentials first.
@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        (
            "curl -H 'Authorization: Bearer sk-live-abcdef1234567890' https://x.io",
            "curl -H 'Authorization: <redacted>' https://x.io",
        ),
        ("API_TOKEN=s3cr3tvalue make deploy", "API_TOKEN=<redacted> make deploy"),
        ("aws s3 ls AKIAIOSFODNN7EXAMPLE", "aws s3 ls <redacted>"),
        (
            "aws configure set aws_secret_access_key wJalrXUtnFEMI",
            "aws configure set aws_secret_access_key <redacted>",
        ),
        ("mysql -u root -pHunter22 db", "mysql -u root -p<redacted> db"),
        ("curl -u bob:hunter2 https://x.io", "curl -u bob:<redacted> https://x.io"),
        ("sshpass -p hunter2 ssh host", "sshpass -p <redacted> ssh host"),
        ("tool --pass hunter2", "tool --pass <redacted>"),
        ("curl -H 'X-Api-Key: abc123' x.io", "curl -H 'X-Api-Key: <redacted>' x.io"),
        ("curl -H 'Cookie: sid=abc' x.io", "curl -H 'Cookie: <redacted>' x.io"),
        (
            "npm config set //r.npmjs.org/:_authToken npm_abcdefghijklmnop12",
            "npm config set //r.npmjs.org/:_authToken <redacted>",
        ),
        ("git clone glpat-abcdefghijklmnop1234", "git clone <redacted>"),
        ("http x.io Authorization:'Bearer abc123'", "http x.io Authorization:'<redacted>'"),
        ("curl x.io/v1?key=abc123&q=1", "curl x.io/v1?key=<redacted>&q=1"),
        ("DB_PASS=hunter2 ./run", "DB_PASS=<redacted> ./run"),
        ("redis-cli -a hunter2 ping", "redis-cli -a <redacted> ping"),
        ("docker login -u bob -p hunter2 r.io", "docker login -u bob -p <redacted> r.io"),
        ("gcloud x AIzaSyA1234567890abcdefghijklmnop", "gcloud x <redacted>"),
        ("curl -u :hunter2 x.io", "curl -u :<redacted> x.io"),
        ("htpasswd -b .htpasswd bob hunter2", "htpasswd -b .htpasswd <redacted> <redacted>"),
        ("curl -H 'X: eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl' x.io", "curl -H 'X: <redacted>' x.io"),
        ('curl -H "Bearer abc123def" x.io', 'curl -H "Bearer <redacted>" x.io'),
        (
            "openssl enc -aes-256-cbc -k hunter2 -in a.txt",
            "openssl enc -aes-256-cbc -k <redacted> -in a.txt",
        ),
        # Words that only look like secrets stay.
        ("gh auth token --hostname x.io", "gh auth token --hostname x.io"),
    ],
)
def test_the_lock_screen_hides_credentials(text, hidden):
    assert push._hidden(text) == hidden


def test_a_long_question_keeps_its_first_sentence_without_examples():
    asked = (
        "Give the merge word for PR #631 in release-dev's terminal "
        '(e.g. "merge 631 on pass") so it can be merged. Then I will tidy up.'
    )
    assert push._sentence(asked) == (
        "Give the merge word for PR #631 in release-dev's terminal so it can be merged."
    )
    assert push._title("Approve", "a-very-long-agent-name") == "Approve · a-very-long-agent-n…"


NOTIFY = {"gating": "on", "actionable": "on", "informational": "quiet"}


@pytest.mark.parametrize(
    "notify",
    [
        # Gating can be quiet but never off: an agent would wait with no sign.
        {**NOTIFY, "gating": "off"},
        {**NOTIFY, "informational": "loud"},
        {"gating": "on", "actionable": "on"},
        {**NOTIFY, "extra": "on"},
    ],
)
def test_a_phone_cant_save_settings_outside_on_quiet_off(app, notify):
    server, directory = app
    assert give_key(server, directory, notify=notify)[0] == 400


def test_a_phone_that_sends_only_its_key_keeps_its_saved_settings(app):
    server, directory = app
    quiet = {**NOTIFY, "actionable": "quiet"}
    assert give_key(server, directory, notify=quiet)[0] == 200
    assert give_key(server, directory)[0] == 200
    assert Grants(directory).push_targets()[0]["notify"] == quiet


ASKED = {"event_type": events.NOTIFICATION, "session_key": "agent"}
APPROVE = {"event_type": events.PERMISSION_REQUEST, "session_key": "agent", "tool_name": "Edit"}
FINISHED = {"event_type": events.STOP, "session_key": "agent"}


@pytest.mark.parametrize(
    ("notify", "event", "level"),
    [
        # The defaults are what build 15 does.
        (None, APPROVE, "time-sensitive"),
        (None, ASKED, "active"),
        (None, FINISHED, "passive"),
        ({**NOTIFY, "gating": "quiet"}, APPROVE, "passive"),
        ({**NOTIFY, "actionable": "quiet"}, ASKED, "passive"),
        ({**NOTIFY, "informational": "on"}, FINISHED, "active"),
        ({**NOTIFY, "actionable": "off"}, ASKED, None),
        ({**NOTIFY, "informational": "off"}, FINISHED, None),
    ],
)
def test_each_kind_arrives_as_the_phone_set_it(app, notify, event, level):
    server, directory = app
    give_key(server, directory, notify=notify)
    server.relay.add({"session_key": "agent", "kind": "question", "question": "Ship it?"})
    sent = run_notifier(server, directory, [(event, 0)], [1.0])
    if level is None:
        # Off: not sent at all, not even the relay's fixed words.
        assert sent == []
    else:
        content = opened(server.sealed_messages[0])[0]
        assert content["level"] == level and "tier" not in content


def test_a_question_the_agent_is_stopped_on_is_gating(app):
    server, directory = app
    give_key(server, directory, notify={**NOTIFY, "actionable": "off"})
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": "Which DB?", "urgency": "blocked"}
    )
    run_notifier(server, directory, [(ASKED, 0)], [1.0])
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2"


def test_a_kind_set_off_never_holds_back_a_gating_push(app):
    server, directory = app
    give_key(server, directory, notify={**NOTIFY, "actionable": "off"})
    # Dropped as the phone asked, then the same agent stops for an approval.
    sent = run_notifier(server, directory, [(ASKED, 0), (APPROVE, 5)], [1.0])
    assert [kind for _, kind in sent] == ["attention"]
    assert opened(server.sealed_messages[0])[0]["title"] == "Approve · main-qa-2"


def test_each_phone_keeps_its_own_quiet_window(app):
    server, directory = app
    grants = Grants(directory)
    with grants.locked() as state:
        second = next(
            id
            for id, device in state["devices"].items()
            if device.get("account", {}).get("phone_id") == WAITING
        )
    grants.approve(second, capabilities=["status:read", "conversation:read", "session:send"])
    give_key(server, directory, notify={**NOTIFY, "actionable": "off"})
    give_key(server, directory, phone=WAITING)
    # Only the second phone hears the question; the first still gets the approval after it.
    sent = run_notifier(server, directory, [(ASKED, 0), (APPROVE, 5)], [1.0])
    assert sent == [([WAITING], "attention"), ([ALLOWED], "attention")]


def test_a_form_the_agent_waits_on_is_gating(app):
    server, directory = app
    give_key(server, directory, notify={**NOTIFY, "actionable": "off"})
    form = {**ASKED, "notification_type": "elicitation_dialog", "message": "Pick a region."}
    run_notifier(server, directory, [(form, 0)], [1.0])
    content = opened(server.sealed_messages[0])[0]
    assert content["title"] == "Question · main-qa-2" and content["reply"] is False


@pytest.mark.parametrize("notify", [{"gating": "off"}, "off", {**NOTIFY, "gating": "off"}])
def test_settings_edited_into_the_grants_file_fall_back_to_the_defaults(app, notify):
    server, directory = app
    give_key(server, directory)
    grants = Grants(directory)
    state = json.loads(grants.path.read_text())
    for device in state["devices"].values():
        if device.get("push_key"):
            device["notify"] = notify
    grants.path.write_text(json.dumps(state))
    sent = run_notifier(server, directory, [(APPROVE, 0)], [1.0])
    assert [kind for _, kind in sent] == ["attention"]
    assert opened(server.sealed_messages[0])[0]["level"] == "time-sensitive"


def test_a_question_hides_a_credential_it_quotes(app):
    server, directory = app
    give_key(server, directory)
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": "Use DB_PASS=hunter2 here?"}
    )
    run_notifier(server, directory, [(ASKED, 0)], [1.0])
    assert opened(server.sealed_messages[0])[0]["reason"] == "Use DB_PASS=<redacted> here?"
