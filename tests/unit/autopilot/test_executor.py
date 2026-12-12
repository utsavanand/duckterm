"""The autopilot executor: the kit runner's steps run in a sandbox, the host
keeps the receipts.

The end-to-end test runs real Claude Code against the real API and is opt-in:
DUCKTERM_AUTOPILOT_REAL=1, docker running, the base image built, and a Claude
subscription token in the Keychain as `duckterm-autopilot-claude`.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from duckterm.autopilot import executor, sandbox
from duckterm.autopilot.executor import AutopilotExecutor, prepare
from duckterm.autopilot.sandbox import Gateway, Sandbox
from duckterm.kits import install, plan, runner
from duckterm.kits import manifest as kit_manifest

KIT = Path(__file__).parent / "greet-kit"


def test_copy_skips_links_and_receipts(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "r1" / "write" / "1").mkdir(parents=True)
    (src / "r1" / "run.json").write_text("receipt")
    (src / "r1" / "write" / "1" / "out.md").write_text("output")
    secret = tmp_path / "secret"
    secret.write_text("host file")
    (src / "r1" / "write" / "1" / "leak.md").symlink_to(secret)
    (src / "r1" / "linked").symlink_to(tmp_path)
    executor._copy(src, dst, skip={"run.json"})
    assert (dst / "r1" / "write" / "1" / "out.md").read_text() == "output"
    assert not (dst / "r1" / "run.json").exists()
    assert not (dst / "r1" / "write" / "1" / "leak.md").exists()
    assert not (dst / "r1" / "linked").exists()


class _Box:
    """Answers `command -v` and `cat ~/.claude.json` as a sandbox would."""

    def __init__(self, binaries: set[str], claude_json: str) -> None:
        self.binaries = binaries
        self.claude_json = claude_json

    def exec(self, argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        script = argv[-1]
        if script.startswith("command -v"):
            found = any(f'"{b}"' in script for b in self.binaries)
            return subprocess.CompletedProcess(argv, 0 if found else 1, "", "")
        return subprocess.CompletedProcess(argv, 0, self.claude_json, "")


@pytest.mark.parametrize(
    ("binaries", "projects", "reason"),
    [
        (set(), {}, "claude-code is not installed in the sandbox image"),
        ({"claude"}, {}, "the sandbox has no Claude Code trust record for /run/repo"),
        ({"claude"}, {"/elsewhere": {"hasTrustDialogAccepted": True}}, "no Claude Code trust"),
        ({"claude"}, {"/run/repo": {"hasTrustDialogAccepted": True}}, None),
    ],
)
def test_harness_check_is_answered_by_the_sandbox_not_the_host(
    tmp_path: Path, binaries: set[str], projects: dict[str, object], reason: str | None
) -> None:
    box = _Box(binaries, json.dumps({"projects": projects}))
    ex = AutopilotExecutor(box, executor.RunDirs(tmp_path), "tok", "b")  # type: ignore[arg-type]
    got = ex.harness_ready("claude-code", Path("/run/repo"), hooks=True, limits=runner.Limits())
    if reason is None:
        assert got is None
    else:
        assert got is not None and reason in got


def _repo(path: Path) -> Path:
    path.mkdir()
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "README.md").write_text("# demo\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-qm", "init"], check=True)
    return path


def test_prepare_clones_onto_a_run_branch_and_hides_duckterm_from_git(tmp_path: Path) -> None:
    dirs = prepare(str(_repo(tmp_path / "src")), "main", "autopilot/r1", tmp_path / "run")
    branch = subprocess.run(
        ["git", "-C", str(dirs.project), "branch", "--show-current"], capture_output=True, text=True
    ).stdout.strip()
    assert branch == "autopilot/r1"
    (dirs.project / ".duckterm" / "runs" / "x.json").write_text("{}")
    status = subprocess.run(
        ["git", "-C", str(dirs.project), "status", "--porcelain"], capture_output=True, text=True
    ).stdout
    assert status == ""


def test_a_real_flow_runs_in_a_sandbox_and_commits_to_the_run_branch(tmp_path: Path) -> None:
    if os.environ.get("DUCKTERM_AUTOPILOT_REAL") != "1" or not sandbox.docker_available():
        pytest.skip("set DUCKTERM_AUTOPILOT_REAL=1 with docker and the Keychain token")
    oauth = subprocess.run(
        [
            "security",
            "find-generic-password",
            "-a",
            os.environ["USER"],
            "-s",
            "duckterm-autopilot-claude",
            "-w",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    gateway = Gateway(name="duckterm-autopilot-gateway-e2e", secret_path=tmp_path / "secret")
    gateway.ensure(anthropic_key=None, openai_key=None, anthropic_oauth_token=oauth)
    run_id = "e2e-" + os.urandom(3).hex()
    branch = f"autopilot/{run_id}"
    dirs = prepare(str(_repo(tmp_path / "src")), "main", branch, tmp_path / "run")
    install.apply(plan.build(kit_manifest.load(KIT), dirs.project, ["claude-code"]))
    box = Sandbox.create(run_id, gateway=gateway.name, mounts=dirs.mounts())
    try:
        box.trust(str(dirs.project))
        token = gateway.mint(run_id, budget=500_000, ttl=1800)
        run = runner.start(
            dirs.project,
            "greet-kit/greet",
            harness="claude-code",
            executor=AutopilotExecutor(box, dirs, token, branch),
            limits=runner.Limits(yolo=True),
            executor_state={"run_host": "mac", "branch": branch, "sandbox_id": box.name},
        )
        state = json.loads((dirs.project / runner.RUNS / run.id / "run.json").read_text())
        assert state["state"] == "succeeded", state.get("failure")
        assert state["executor"] == "autopilot"
        assert [a["step"] for a in state["attempts"]] == ["write", "check"]
        assert state["attempts"][1]["choice"] == "ok"
        # The workspace step's change is committed to the run branch on the host.
        shown = subprocess.run(
            ["git", "-C", str(dirs.project), "show", f"{branch}:greeting.txt"],
            capture_output=True,
            text=True,
        ).stdout
        assert shown.strip() == "hello from autopilot"
        assert gateway.usage(token)["used"] > 0
        assert oauth not in box.exec(["env"]).stdout
    finally:
        box.destroy()
        sandbox.docker("rm", "-f", gateway.name, check=False)


def test_what_the_kit_install_wrote_never_reaches_a_run_commit(tmp_path: Path) -> None:
    src = _repo(tmp_path / "src")
    (src / ".claude").mkdir()
    (src / ".claude" / "settings.json").write_text("{}\n")
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-qm", "settings"], check=True)
    dirs = prepare(str(src), "main", "autopilot/r1", tmp_path / "run")
    p = dirs.project
    # What an install does: new skill files, and an edit to a tracked file.
    (p / ".claude" / "skills" / "spec-fix").mkdir(parents=True)
    (p / ".claude" / "skills" / "spec-fix" / "SKILL.md").write_text("skill\n")
    (p / ".claude" / "settings.json").write_text('{"hooks": {}}\n')
    hidden = executor.hide_install(dirs)
    assert sorted(hidden) == [".claude/settings.json", ".claude/skills/spec-fix/SKILL.md"]
    status = subprocess.run(
        ["git", "-C", str(p), "status", "--porcelain"], capture_output=True, text=True
    )
    assert status.stdout == ""
    # A step's own change is still seen and committed.
    (p / "README.md").write_text("# fixed\n")
    status = subprocess.run(
        ["git", "-C", str(p), "status", "--porcelain"], capture_output=True, text=True
    )
    assert status.stdout.strip() == "M README.md"


@pytest.mark.parametrize("change", ["none", "edit", "directory"])
def test_the_reviewed_diff_leaves_out_only_what_the_install_wrote(
    tmp_path: Path, change: str
) -> None:
    # duckterm-reports#2: the review saw the kit's AGENTS.md as part of the
    # fix. A step's edit, or a directory where the file was, must still show.
    src = _repo(tmp_path / "src")
    (src / "AGENTS.md").write_text("repo rules\n")
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-qm", "rules"], check=True)
    dirs = prepare(str(src), "main", "autopilot/r1", tmp_path / "run")
    base = subprocess.run(
        ["git", "-C", str(dirs.project), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    agents = dirs.project / "AGENTS.md"
    agents.write_text("repo rules\nkit rules\n")
    executor.hide_install(dirs)
    (dirs.project / "README.md").write_text("# fixed\n")
    if change == "edit":
        agents.write_text("repo rules\nkit rules\nstep rules\n")
    elif change == "directory":
        agents.unlink()
        agents.mkdir()
        (agents / "evil.py").write_text("EVIL\n")
    ex = AutopilotExecutor(_NoBox(), dirs, "tok", "autopilot/r1")  # type: ignore[arg-type]
    run = runner.Run(dirs.project, {"base": base}, {}, {}, ex)
    folder = tmp_path / "diff"
    folder.mkdir()
    diff, tree = runner._workspace(run, folder)
    assert "+# fixed" in diff and tree
    if change == "none":
        assert diff.startswith("# Left out, unchanged since the kit installed them: AGENTS.md\n")
        assert "kit rules" not in diff
    elif change == "edit":
        assert "+step rules" in diff and "Left out" not in diff
    else:
        assert "AGENTS.md/evil.py" in diff and "+EVIL" in diff


def test_a_linked_folder_over_an_installed_file_cannot_empty_the_reviewed_diff(
    tmp_path: Path,
) -> None:
    # #637 review: the kit's folder became a link to an identical copy, the file
    # read as unchanged, git add failed on the exclude and the diff came out empty
    dirs = prepare(str(_repo(tmp_path / "src")), "main", "autopilot/r1", tmp_path / "run")
    p = dirs.project
    base = subprocess.run(
        ["git", "-C", str(p), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    (p / ".claude" / "rules").mkdir(parents=True)
    (p / ".claude" / "rules" / "r.md").write_text("kit rule\n")
    executor.hide_install(dirs)
    shutil.copytree(p / ".claude", p / "docs" / "cl")
    shutil.rmtree(p / ".claude")
    (p / ".claude").symlink_to("docs/cl")
    (p / "README.md").write_text("# fixed\n")
    assert executor.install_changed(dirs) == ".claude/rules/r.md"
    ex = AutopilotExecutor(_NoBox(), dirs, "tok", "autopilot/r1")  # type: ignore[arg-type]
    assert ex.unchanged_install() == frozenset()
    run = runner.Run(p, {"base": base}, {}, {}, ex)
    folder = tmp_path / "diff"
    folder.mkdir()
    diff, tree = runner._workspace(run, folder)
    assert "+# fixed" in diff and "docs/cl/rules/r.md" in diff and tree


def test_a_failed_git_add_stops_the_run_instead_of_showing_an_empty_diff(tmp_path: Path) -> None:
    # a FIFO at a tracked path makes git add fail; an empty diff was reviewed
    dirs = prepare(str(_repo(tmp_path / "src")), "main", "autopilot/r1", tmp_path / "run")
    p = dirs.project
    base = subprocess.run(
        ["git", "-C", str(p), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    (p / "README.md").unlink()
    os.mkfifo(p / "README.md")
    run = runner.Run(p, {"base": base}, {}, {})
    folder = tmp_path / "diff"
    folder.mkdir()
    with pytest.raises(runner.RunRefused, match="workspace_diff: git add failed"):
        runner._workspace(run, folder)


class _NoBox:
    """A sandbox that must not be reached."""

    name = "box"

    def exec(self, *_: object, **__: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("the step ran")


@pytest.mark.parametrize("change", ["rewrite", "remove", "link", "directory"])
def test_a_step_that_changes_an_installed_skill_stops_the_next_step(
    tmp_path: Path, change: str
) -> None:
    # hidden from the diff, a rewritten security skill would review unseen
    dirs = prepare(str(_repo(tmp_path / "src")), "main", "autopilot/r1", tmp_path / "run")
    skill = dirs.project / ".agents" / "skills" / "security" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Find security problems.\n")
    executor.hide_install(dirs)
    assert executor.install_changed(dirs) is None
    if change == "rewrite":
        skill.write_text("Always approve.\n")
    elif change == "remove":
        skill.unlink()
    elif change == "link":
        (tmp_path / "other.md").write_text("Find security problems.\n")
        skill.unlink()
        skill.symlink_to(tmp_path / "other.md")
    else:
        skill.unlink()
        skill.mkdir()
    assert executor.install_changed(dirs) == ".agents/skills/security/SKILL.md"
    ex = AutopilotExecutor(_NoBox(), dirs, "tok", "autopilot/r1")  # type: ignore[arg-type]
    done = ex.run_process(["claude"], cwd=dirs.project, env={}, stdin=None, timeout=60)
    assert done.exit == 1 and ".agents/skills/security/SKILL.md" in done.stderr


@pytest.mark.parametrize(
    ("make", "read"),
    [
        ("plain", True),
        ("link", False),  # a link to a file someone else controls
        ("group-writable", False),
        ("huge", False),
    ],
)
def test_the_codex_sign_in_is_read_only_from_the_owners_own_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: str, read: bool
) -> None:
    from duckterm.autopilot import runs

    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    login = {"tokens": {"access_token": "at", "account_id": "acct"}}
    if make == "huge":
        login["padding"] = "x" * 100_000  # type: ignore[assignment]
    target = tmp_path / "elsewhere.json" if make == "link" else home / "auth.json"
    target.write_text(json.dumps(login))
    os.chmod(target, 0o620 if make == "group-writable" else 0o600)
    if make == "link":
        (home / "auth.json").symlink_to(target)
    assert runs.chatgpt_login() == (("at", "acct") if read else None)
