"""Runs the kit runner's steps inside an autopilot sandbox.

The runner (duckterm.kits.runner) works on host paths: the project, its
attempt directories, `git diff`, `codex -C`. So each run gets its own clone on
the host, and the sandbox mounts that clone at the same path. Three overlays
keep a step from reaching past its workspace:

- `<project>/.git` is read-only. The host runs git in this clone (diff,
  commit, push); a step that could write hooks or config there would run code
  on the host.
- `<project>/.duckterm/flows` is read-only: the installed flow, skill records
  and exec scripts whose hashes the runner checks.
- `<project>/.duckterm/runs` is replaced by a scratch copy without run.json,
  so a step can read earlier outputs but cannot write its own receipt. After
  each process, the current attempt's directory is copied back; symbolic
  links are never copied in either direction.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from duckterm import github_projects
from duckterm.autopilot.sandbox import Mount, Sandbox, harness_env
from duckterm.kits import adapters, runner
from duckterm.kits.runner import ProcessResult

RUNS = Path(runner.RUNS)
FLOWS = Path(runner.FLOWS)
# Hooks and fsmonitor come from config the sandbox cannot write (.git is
# read-only there); pinning them off as well costs nothing.
GIT = [
    "git",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "user.name=DuckTerm autopilot",
    "-c", "user.email=autopilot@duckterm.invalid",
    "-c", "commit.gpgsign=false",
]  # fmt: skip


@dataclass(frozen=True)
class RunDirs:
    root: Path

    @property
    def project(self) -> Path:
        return self.root / "repo"

    @property
    def scratch(self) -> Path:
        return self.root / "scratch"

    def mounts(self) -> tuple[Mount, ...]:
        p = self.project
        return (
            Mount(p, str(p)),
            Mount(p / ".git", str(p / ".git"), readonly=True),
            Mount(p / FLOWS, str(p / FLOWS), readonly=True),
            Mount(self.scratch, str(p / RUNS)),
        )


def prepare(source: str, ref: str, branch: str, root: Path) -> RunDirs:
    """Clone `ref` of `source` (a path or URL) into the run's directory and
    start the run branch there."""
    dirs = RunDirs(root)
    root.mkdir(parents=True, exist_ok=True)
    _git("clone", "-q", "--no-hardlinks", "--branch", ref, source, str(dirs.project))
    return _start_branch(dirs, branch)


def prepare_github(repo: str, ref: str, branch: str, root: Path) -> RunDirs:
    """Clone `repo` through DuckTerm's GitHub connection (its default branch
    when `ref` is empty) and start the run branch there."""
    dirs = RunDirs(root)
    root.mkdir(parents=True, exist_ok=True)
    github_projects.clone(repo, ref, dirs.project)
    return _start_branch(dirs, branch)


def _start_branch(dirs: RunDirs, branch: str) -> RunDirs:
    _git("-C", str(dirs.project), "checkout", "-q", "-b", branch)
    with (dirs.project / ".git" / "info" / "exclude").open("a") as f:
        f.write("\n.duckterm/\n")
    for d in (dirs.project / RUNS, dirs.project / FLOWS, dirs.scratch):
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def hide_install(dirs: RunDirs) -> list[str]:
    """Keep what installing the kit wrote out of the run's commits and diffs:
    new files go into .git/info/exclude, changed tracked files are marked
    skip-worktree. Returns the paths hidden. Call right after the install,
    before any step runs.

    Hidden files are still in the writable project, so a step could rewrite a
    later step's skill (the security review's, say) unseen. Their digests go
    to a file outside every mount, and each step first checks them
    (`install_changed`)."""
    out = _git("-C", str(dirs.project), "status", "--porcelain", "-z", "--untracked-files=all")
    new: list[str] = []
    changed: list[str] = []
    for entry in filter(None, out.split("\0")):
        status, path = entry[:2], entry[3:]
        (new if status == "??" else changed).append(path)
    if new:
        with (dirs.project / ".git" / "info" / "exclude").open("a") as f:
            f.write("".join(f"/{p}\n" for p in new))
    if changed:
        _git("-C", str(dirs.project), "update-index", "--skip-worktree", "--", *changed)
    digests = {p: _digest(dirs.project, p) for p in new + changed}
    (dirs.root / INSTALLED).write_text(json.dumps(digests, indent=2) + "\n")
    return new + changed


INSTALLED = "installed.json"
INSTALLED_CAP = 4_000_000


def install_changed(dirs: RunDirs) -> str | None:
    """The first installed kit file a step changed, removed or replaced with
    a link, or None."""
    try:
        digests = json.loads((dirs.root / INSTALLED).read_text())
    except FileNotFoundError:
        return None  # a run from before digests were kept
    for path, digest in digests.items():
        if _digest(dirs.project, path) != digest:
            return str(path)
    return None


def _digest(root: Path, rel: str) -> str | None:
    """sha256 of the regular file at rel under root, None for anything else.
    Every component is opened with O_NOFOLLOW from its parent's descriptor,
    so a link anywhere on the path is not followed: O_NOFOLLOW on the whole
    path covers only the last one, and a linked parent folder holding an
    identical copy read as unchanged (#637 review). A FIFO does not block."""
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts:
        return None
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                parent = fd
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
            leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        finally:
            os.close(fd)
    except OSError:
        return None
    # fdopen refuses a directory, so check the type on the bare descriptor
    if not stat.S_ISREG(os.fstat(leaf).st_mode):
        os.close(leaf)
        return None
    with os.fdopen(leaf, "rb") as f:
        return hashlib.sha256(f.read(INSTALLED_CAP)).hexdigest()


class AutopilotExecutor(runner.Executor):
    name = "autopilot"

    def __init__(self, box: Sandbox, dirs: RunDirs, token: str, branch: str) -> None:
        self.box = box
        self.dirs = dirs
        self.token = token
        self.branch = branch

    def run_process(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        stdin: str | None,
        timeout: float,
    ) -> ProcessResult:
        changed = install_changed(self.dirs)
        if changed:
            return ProcessResult(1, "", f"a step changed the installed kit file {changed}")
        _copy(self.dirs.project / RUNS, self.dirs.scratch, skip={"run.json", "run.lock"})
        # `timeout` inside the sandbox kills the step itself; killing only
        # the docker CLI here would leave it running.
        inner = ["timeout", "-k", "10", str(max(1, int(timeout))), *argv]
        try:
            proc = self.box.exec(
                inner,
                env={**env, **harness_env(self.token)},
                timeout=timeout + 30,
                stdin=stdin,
                workdir=str(cwd),
            )
        except subprocess.TimeoutExpired:
            return ProcessResult(124, "", "step_timeout")
        rel = env.get("SKILL_KIT_OUTPUT_DIR")
        if rel:
            out = Path(rel)
            _copy(self.dirs.scratch / out.relative_to(RUNS), self.dirs.project / out, skip=set())
        return ProcessResult(proc.returncode, proc.stdout, proc.stderr)

    def harness_ready(
        self, harness: str, project: Path, *, hooks: bool, limits: runner.Limits
    ) -> str | None:
        """The runner's pre-check, answered from inside the sandbox: the host's
        PATH and ~/.claude.json say nothing about where the step runs."""
        binary = adapters.ADAPTERS[harness].binary
        if self.box.exec(["sh", "-c", f'command -v "{binary}"']).returncode != 0:
            return f"{harness} is not installed in the sandbox image"
        if harness == "codex" and hooks and not limits.codex_trusted:
            return "this kit has hooks and Codex only runs project hooks the owner trusted"
        if harness == "claude-code" and hooks:
            proc = self.box.exec(["sh", "-c", "cat $HOME/.claude.json"])
            try:
                record = json.loads(proc.stdout)["projects"][str(project)]
            except (ValueError, KeyError, TypeError):
                record = {}
            if record.get("hasTrustDialogAccepted") is not True:
                return f"the sandbox has no Claude Code trust record for {project}"
        return None

    def unchanged_install(self) -> frozenset[str]:
        try:
            digests = json.loads((self.dirs.root / INSTALLED).read_text())
        except FileNotFoundError:
            return frozenset()
        return frozenset(p for p, d in digests.items() if _digest(self.dirs.project, p) == d)

    def after_step(self, run: runner.Run, attempt: dict[str, Any]) -> None:
        """Commit the attempt's changes to the run branch before the runner
        writes its receipt. Pushing joins here when the git proxy exists."""
        project = str(self.dirs.project)
        if not _git("-C", project, "status", "--porcelain").strip():
            return
        _git("-C", project, "add", "-A")
        message = f"{run.state['flow']}: {attempt['step']}, attempt {attempt['attempt']}"
        _git("-C", project, "commit", "-q", "-m", message)


def _git(*args: str) -> str:
    proc = subprocess.run([*GIT, *args], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def _copy(src: Path, dst: Path, *, skip: set[str]) -> None:
    """Copy regular files from src to dst. Symbolic links are skipped: a link
    a step made would otherwise be followed on the host."""
    if not src.is_dir() or src.is_symlink():
        return
    for folder, dirs, files in os.walk(src, followlinks=False):
        here = Path(folder)
        dirs[:] = [d for d in dirs if not (here / d).is_symlink()]
        target = dst / here.relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for name in files:
            path = here / name
            if name in skip or path.is_symlink() or not path.is_file():
                continue
            shutil.copyfile(path, target / name)
