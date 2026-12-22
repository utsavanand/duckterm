"""Read-only git facts for the PR review platform.

Every call runs against a session worktree or its main repository and never
changes a working tree, index or local branch. The only ref writes are the
remote-tracking refs and tags a bounded `fetch` brings in.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Collection
from pathlib import Path

from duckterm.helpers import paths
from duckterm.helpers.private_files import private_read, private_write


class ReviewGitError(RuntimeError):
    pass


# A repository's own config can name programs git will run: an fsmonitor,
# hooks, a signature verifier under log.showSignature, a diff textconv, and
# the command fetch runs to list an alternate object store's refs. Sessions
# report the folders read here and can write their .git/config, so none of
# them may run as the server.
_NO_REPO_PROGRAMS = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "log.showSignature=false",
    "-c",
    "gpg.program=false",
    "-c",
    "gpg.ssh.program=false",
    "-c",
    "gpg.x509.program=false",
    "-c",
    "core.alternateRefsCommand=true",
)
# Transports git may use, given as GIT_ALLOW_PROTOCOL, which overrides every
# protocol.allow and protocol.<name>.allow setting. A transport can be a
# program (ext::, a remote helper), so a call into a session's repository
# allows none, or only a local folder (the mirror). The mirror reaches the
# real remote over https or ssh; tests add http and file.
_REMOTE_PROTOCOLS = ("https", "ssh")
# user@host:path, git's ssh shorthand. The host can't start with "-", and
# "name::" is a remote helper, not a host.
_SCP_URL = re.compile(r"^(?:[^@/:\s]+@)?[A-Za-z0-9][A-Za-z0-9.-]*:(?!:)")
# Fetching from the mirror needs no credentials, and none may be offered if
# the repository's url.<x>.insteadOf points the mirror's path elsewhere.
_LOCAL_FOLDER = [("credential.helper", ""), ("core.askPass", ""), ("core.sshCommand", "false")]
_OWNER_SCOPES = ("system", "global", "unknown")
_mirrors_lock = threading.Lock()
_mirror_locks: dict[Path, threading.Lock] = {}


# Programs a repository can attach to files through attributes, which it also
# controls (.git/info/attributes). diff-files runs a clean filter on racy index
# entries, and merge-tree runs a merge driver, so the repository's own are
# blanked on every call. A blank merge driver fails, which reports a conflict.
_REPO_DRIVERS = re.compile(r"^(filter\..*\.(clean|smudge|process)|merge\..*\.driver)$")


def _git(
    path: str | Path,
    args: list[str],
    timeout: float,
    pairs: list[tuple[str, str]],
    protocols: tuple[str, ...] = (),
    scope: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git with the given config as GIT_CONFIG_* variables, so a key
    crafted to contain "=" can't be misparsed as it can with -c. `scope`
    pins the repository _scope checked (GIT_DIR and friends), so git can't
    find a different one under the same path."""
    env = _env() | (scope or {})
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for i, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    env["GIT_ALLOW_PROTOCOL"] = ":".join(protocols)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", *_NO_REPO_PROGRAMS, "-C", str(path), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise ReviewGitError(f"git {args[0]} timed out") from exc
    except OSError as exc:
        raise ReviewGitError(str(exc)) from exc


def _config_pairs(
    path: str | Path, timeout: float, pinned: dict[str, str]
) -> list[tuple[str, str]]:
    """Blanks for the repository's own filters and merge drivers, read with
    one `git config` call (which runs nothing). The owner's are kept."""
    result = _git(
        path,
        ["config", "--show-scope", "-z", "--get-regexp", _REPO_DRIVERS.pattern],
        timeout,
        [],
        scope=pinned,
    )
    # exit 1: nothing matched
    fields = result.stdout.split("\0") if result.returncode == 0 else []
    pairs: list[tuple[str, str]] = []
    for scope, entry in zip(fields[::2], fields[1::2], strict=False):
        key = entry.partition("\n")[0]
        if scope not in _OWNER_SCOPES:
            pairs.append((key, ""))
            if key.startswith("filter."):
                pairs.append((key.rsplit(".", 1)[0] + ".required", "false"))
    return pairs


def _env() -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not (k.startswith("GIT_") and k not in ("GIT_SSH", "GIT_SSH_COMMAND"))
    }
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


_SCOPE_SECONDS = 2.0
_scopes: dict[Path, tuple[float, dict[str, str]]] = {}


def scope(path: str | Path, timeout: float = 15) -> dict[str, str]:
    """The repository git would use at `path`, refused unless it is one
    DuckTerm launched a session in. Checking the path alone isn't enough: a
    .git file ("gitdir: /elsewhere") or a nested repository inside a launched
    folder leads git somewhere else (security on #591). The work tree must be
    a launched checkout itself, the common dir one the launcher recorded (or
    a launched checkout's own .git folder), and the git dir that or one of its
    worktrees/. The answer is the environment that pins git to the resolved
    directories, kept for _SCOPE_SECONDS per resolved path: a review page makes
    dozens of calls, and a pinned call can't follow a .git swapped meanwhile."""
    try:
        key = Path(path).resolve()
    except (OSError, RuntimeError) as exc:
        raise ReviewGitError(str(exc)) from exc
    now = time.monotonic()
    cached = _scopes.get(key)
    # A cached answer holds only while each pinned folder is still itself: a
    # .git folder swapped for a symlink resolves elsewhere and is checked again.
    if (
        cached
        and now - cached[0] < _SCOPE_SECONDS
        and all(Path(p).resolve() == Path(p) for p in cached[1].values())
    ):
        return cached[1]
    roots, commons = launched_scope()
    refused = ReviewGitError("Review runs git only in repositories DuckTerm launched sessions in")
    if not launched(key, roots):
        raise refused
    probe = _git(
        key,
        [
            "rev-parse",
            "--path-format=absolute",
            "--absolute-git-dir",
            "--git-common-dir",
            "--show-toplevel",
        ],
        timeout,
        [],
    )
    found = probe.stdout.splitlines() if probe.returncode == 0 else []
    if len(found) != 3:
        raise refused
    gitdir, common, top = (Path(p).resolve() for p in found)
    if not (
        top in roots
        and common in commons
        and (gitdir == common or gitdir.parent == common / "worktrees")
    ):
        raise refused
    pinned = {"GIT_DIR": str(gitdir), "GIT_COMMON_DIR": str(common), "GIT_WORK_TREE": str(top)}
    _scopes[key] = (now, pinned)
    return pinned


def run(
    path: str | Path,
    *args: str,
    timeout: float = 15,
    local_folder: bool = False,
    launched_only: bool = True,
) -> str:
    """git in a repository a session may control: only a launched one (see
    scope), none of its programs run and nothing leaves this machine.
    local_folder lets fetch and ls-remote read another repository on disk.
    launched_only=False is for the worktree manager alone, which creates a
    worktree in the repository the owner picked, before any launch record
    exists, and for the launcher's own read of a folder it is launching
    (launch_facts)."""
    pinned = scope(path, timeout) if launched_only else {}
    where = pinned.get("GIT_WORK_TREE", path)
    # Known race, kept (security LOW on #591): the repository's filters and
    # merge drivers are blanked from this read, and a clean or smudge filter
    # added before the command below starts would still run on racy index
    # entries (diff-files, status, apply). merge-tree is moved into a
    # repository DuckTerm owns (see conflicts); these commands read the work
    # tree and index, so they can't be. Only a launched repository is read
    # here, and the agent that could add the filter runs as the same user and
    # can already run the same program itself.
    pairs = _config_pairs(where, timeout, pinned) + (_LOCAL_FOLDER if local_folder else [])
    result = _git(
        where, list(args), timeout, pairs, ("file",) if local_folder else (), scope=pinned
    )
    if result.returncode:
        raise ReviewGitError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def launched_scope() -> tuple[set[Path], set[Path]]:
    """Where review may run git: the folders DuckTerm launched sessions in
    (written by the launcher alone), each one's checkout root and the main
    repository the launcher recorded; and the git common dirs git may use
    there. Hooks report a session's cwd and the folders its pushes ran in, so
    an agent can point them at a repository whose config names a program;
    review never runs git outside these (security, 2026-11). Never the home
    folder, nor a folder that contains it."""
    from duckterm.kits import api as kits_api

    home = Path.home().resolve()
    roots: set[Path] = set()
    commons: set[Path] = set()
    for record in kits_api.launch_records():
        # Stored resolved; resolving again would follow a symlink swapped in
        # since, so a record whose paths no longer resolve to themselves has
        # been tampered with and counts for nothing.
        recorded = [Path(record[k]) for k in ("folder", "repo", "common") if record.get(k)]
        if any(_moved(p) for p in recorded):
            continue
        own = {
            r
            for r in _roots_of(Path(record["folder"]), record.get("repo"))
            if not (r == home or home.is_relative_to(r))
        }
        roots |= own
        if record.get("common"):
            commons.add(Path(record["common"]))
        else:
            # A record from before the launcher recorded the common dir: its
            # own checkouts' .git folders. Never a symlink or a .git file, which
            # name a git dir the agent chose, and never another record's roots.
            commons |= {
                r / ".git" for r in own if (r / ".git").is_dir() and not (r / ".git").is_symlink()
            }
    return roots, commons


def _moved(path: Path) -> bool:
    try:
        return path.resolve() != path
    except (OSError, RuntimeError):
        return True


def launched_roots() -> list[Path]:
    return list(launched_scope()[0])


def _roots_of(folder: Path, repo: str | None = None) -> tuple[Path, ...]:
    """The launch folder, its checkout root and the main repository the
    launcher recorded. Nothing is read from a worktree's .git → gitdir →
    commondir: the agent writes both ends of that chain (security on #591).
    No git runs, so nothing a repository's config names can."""
    try:
        folder = folder.resolve()
        top = next((d for d in (folder, *folder.parents) if (d / ".git").exists()), None)
        main = Path(repo).resolve() if repo else None
    except (OSError, RuntimeError):
        return ()
    found = [folder, *([top] if top else []), *([main] if main else [])]
    return tuple(dict.fromkeys(found))


def launch_facts(folder: str | Path) -> tuple[str, str] | None:
    """(main repository working tree, git common dir) of a folder DuckTerm is
    launching a session in, read before the agent starts so later rewrites of
    its .git can't change them. None outside a git checkout, for a bare
    repository or a --separate-git-dir checkout, or where the main working
    tree can't be told."""
    try:
        out = run(
            folder,
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
            "--show-toplevel",
            launched_only=False,
        ).splitlines()
    except ReviewGitError:
        return None
    if len(out) != 2:
        return None
    common, top = Path(out[0]).resolve(), Path(out[1]).resolve()
    if not Path(folder).resolve().is_relative_to(top) or not _points_back(top, common):
        return None
    main = common.parent if common.name == ".git" else top
    if main != top and not _points_back(main, common):
        return None
    return str(main), str(common)


def _points_back(top: Path, common: Path) -> bool:
    """Whether checkout `top` is one of `common`'s own: a main checkout's .git
    is that directory; a linked worktree's .git file names
    common/worktrees/<name>, whose gitdir file names the .git file back; and a
    submodule's .git file names `common`, whose core.worktree names `top`. An
    agent can write a .git file naming any repository's git dir, or a copy
    with core.worktree set; neither has the back-pointer, which lives inside
    the other repository's git dir (security on #591 at f4995d62)."""
    dotgit = top / ".git"
    try:
        if dotgit.is_symlink():
            return False
        if dotgit.is_dir():
            return dotgit.resolve() == common
        named = dotgit.read_text().removeprefix("gitdir:").strip()
        gitdir = (top / named).resolve()
        if gitdir == common:
            # --separate-git-dir leaves no core.worktree, so nothing in the
            # git dir names its checkout: an agent's .git file naming the
            # owner's separate git dir looks the same, and spotlight and
            # worktree add then write into the owner's index and refs
            # (security on #591 at a8fb7006). Such checkouts aren't reviewed.
            named_tree = _config_worktree(common)
            return named_tree is not None and (common / named_tree).resolve() == top
        back = Path((gitdir / "gitdir").read_text().strip())
        return gitdir.parent == common / "worktrees" and (gitdir / back).resolve() == dotgit
    except (OSError, ValueError):
        return False


def _config_worktree(common: Path) -> str | None:
    """core.worktree from a git dir's config file, read as a file: no
    repository is opened, so nothing its config names runs."""
    result = subprocess.run(
        ["git", "config", "--file", str(common / "config"), "--get", "core.worktree"],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    )
    return None if result.returncode else result.stdout.strip()


def launched(path: str | Path, roots: Collection[Path] | None = None) -> bool:
    """Whether `path` is inside a launched repository. Decided from the path
    alone: no git runs in it first."""
    try:
        resolved = Path(path).resolve()
    except (OSError, RuntimeError):
        return False
    return any(
        resolved.is_relative_to(root) for root in (launched_roots() if roots is None else roots)
    )


def is_repo(path: str | Path) -> bool:
    try:
        return run(path, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except ReviewGitError:
        return False


def repo_root(path: str | Path, launched_only: bool = True) -> str:
    """The main repository of a worktree (or the repository itself)."""
    common = run(
        path,
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        launched_only=launched_only,
    ).strip()
    return str(Path(common).resolve().parent)


def current_branch(path: str | Path) -> str | None:
    return run(path, "branch", "--show-current").strip() or None


def default_branch(repo: str | Path) -> str:
    try:
        ref = run(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").strip()
        if ref.startswith("origin/"):
            return ref[len("origin/") :]
    except ReviewGitError:
        pass
    for name in ("main", "master"):
        if ref_exists(repo, f"refs/heads/{name}") or ref_exists(
            repo, f"refs/remotes/origin/{name}"
        ):
            return name
    return "main"


def ref_exists(repo: str | Path, ref: str) -> bool:
    try:
        run(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref)
        return True
    except ReviewGitError:
        return False


def resolve(repo: str | Path, ref: str, timeout: float = 15) -> str | None:
    try:
        return (
            run(
                repo,
                "rev-parse",
                "--verify",
                "--quiet",
                "--end-of-options",
                f"{ref}^{{commit}}",
                timeout=timeout,
            ).strip()
            or None
        )
    except ReviewGitError:
        return None


def base_ref(repo: str | Path, branch: str) -> str:
    """Prefer the remote-tracking ref for the base so a stale local `main`
    does not hide a conflict the remote already has."""
    remote = f"origin/{branch}"
    return remote if ref_exists(repo, f"refs/remotes/{remote}") else branch


_SLUG = re.compile(r"github\.com[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")


def github_slug(repo: str | Path) -> str | None:
    try:
        url = run(repo, "remote", "get-url", "origin").strip()
    except ReviewGitError:
        return None
    return slug_from_url(url)


def slug_from_url(url: str) -> str | None:
    match = _SLUG.search(url.strip())
    return f"{match[1]}/{match[2]}" if match else None


def ahead_behind(repo: str | Path, base: str, head: str) -> tuple[int, int]:
    out = run(
        repo, "rev-list", "--left-right", "--count", "--end-of-options", f"{base}...{head}"
    ).split()
    return int(out[1]), int(out[0])


def merge_base(repo: str | Path, base: str, head: str) -> str | None:
    try:
        return run(repo, "merge-base", "--end-of-options", base, head).strip() or None
    except ReviewGitError:
        return None


def conflicts(repo: str | Path, base: str, head: str) -> bool | None:
    """True when merging `head` into `base` would conflict, None when git
    cannot tell (missing ref, old git)."""
    ours, theirs = resolve(repo, base), resolve(repo, head)
    if ours is None or theirs is None:
        return None
    # The merge runs in a repository DuckTerm makes for it, reading the
    # session's objects through an alternate. The session's repository can
    # name a merge driver in its attributes and config; blanking the names
    # first left a window to add one before merge-tree ran it (security on
    # #591). The repository is new each time: a lasting one under the DuckTerm
    # home kept a config and info/attributes anyone writing there could give
    # a driver (security on #591 after merge).
    pairs = [("gc.auto", "0"), ("maintenance.auto", "false")]
    try:
        common = scope(repo, 30)["GIT_COMMON_DIR"]
        with tempfile.TemporaryDirectory(prefix="duckterm-merge-") as scratch:
            made = _git(scratch, ["init", "--quiet", "--bare", scratch], 15, pairs)
            if made.returncode:
                return None
            result = _git(
                scratch,
                ["merge-tree", "--write-tree", "--quiet", "--end-of-options", ours, theirs],
                30,
                pairs,
                scope={
                    "GIT_DIR": scratch,
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(Path(common) / "objects"),
                },
            )
    except (ReviewGitError, OSError):
        return None
    if result.returncode == 0:
        return False
    if result.returncode == 1:
        return True
    return None


def shortstat(repo: str | Path, base: str, head: str) -> dict[str, int] | None:
    try:
        out = run(
            repo,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--shortstat",
            "--end-of-options",
            f"{base}...{head}",
        )
    except ReviewGitError:
        return None
    files = additions = deletions = 0
    for part in out.strip().split(","):
        words = part.strip().split()
        if not words or not words[0].isdigit():
            continue
        value = int(words[0])
        if "file" in part:
            files = value
        elif "insertion" in part:
            additions = value
        elif "deletion" in part:
            deletions = value
    return {"files": files, "additions": additions, "deletions": deletions}


def commit_time(repo: str | Path, ref: str) -> int | None:
    try:
        return int(run(repo, "log", "-1", "--format=%ct", "--end-of-options", ref).strip())
    except (ReviewGitError, ValueError):
        return None


def tag_containing(repo: str | Path, sha: str) -> str | None:
    """The first release tag (creation order) that contains a commit."""
    try:
        out = run(repo, "tag", f"--contains={sha}", "--sort=creatordate", "--list", "v*")
    except ReviewGitError:
        return None
    tags = out.split()
    return tags[0] if tags else None


def _remote_url(url: str) -> bool:
    """A URL the mirror may fetch: an allowed scheme, or an absolute local
    path when tests allow file. Never one that starts like an option."""
    if url.startswith("-"):
        return False
    if "://" in url:
        scheme = url.split("://", 1)[0]
    elif _SCP_URL.match(url):
        scheme = "ssh"
    else:
        scheme = "file" if url.startswith("/") else ""
    return scheme in _REMOTE_PROTOCOLS


def _recorded_origin(root: str, seen: str) -> str:
    """The origin URL first seen for this clone. A session can change its
    origin later; the owner's credentials keep going to the first one."""
    record = paths.home() / "mirrors" / "repos.json"
    with _mirrors_lock:
        repos: dict[str, str] = json.loads(private_read(record) or "{}")
        if root not in repos and _remote_url(seen):
            repos[root] = seen
            private_write(record, json.dumps(repos, indent=2, sort_keys=True))
        return repos.get(root, "")


def _mirror(repo: str | Path, launched_only: bool = True) -> tuple[Path, str] | None:
    """A bare mirror DuckTerm owns, and the origin URL it fetches from.

    Only the mirror reaches the remote, with the owner's credentials, ssh
    command and URL rewrites. A session can write its own repository's config
    (a proxy, a rewrite, a helper, a new origin) but none of it is read on
    that call; the session's repository is then fetched from the mirror."""
    try:
        root = repo_root(repo, launched_only)
        # The raw setting: `remote get-url` would apply the repository's
        # url.<x>.insteadOf.
        seen = run(
            repo, "config", "--get", "remote.origin.url", launched_only=launched_only
        ).strip()
    except ReviewGitError:
        return None
    url = _recorded_origin(root, seen)
    if not _remote_url(url):
        return None
    tail = re.sub(r"[^A-Za-z0-9_.-]", "_", url.rstrip("/").rsplit("/", 1)[-1])[:40]
    name = f"{hashlib.sha256(url.encode()).hexdigest()[:16]}-{tail}"
    mirror = paths.home() / "mirrors" / f"{name}.git"
    if not (mirror / "HEAD").exists():
        mirror.parent.mkdir(parents=True, exist_ok=True)
        _owner_git(mirror.parent, ["init", "--quiet", "--bare", str(mirror)], 15)
    return mirror, url


def origin_unsupported(repo: str | Path) -> bool:
    """True when origin is set to a URL the mirror won't fetch, such as a
    local folder or file://, so the page can say why nothing is fetched."""
    try:
        root = repo_root(repo)
        seen = run(repo, "config", "--get", "remote.origin.url").strip()
    except ReviewGitError:
        return False
    return not _remote_url(_recorded_origin(root, seen))


def _owner_git(mirror: Path, args: list[str], timeout: float) -> str:
    pairs = [("gc.auto", "0"), ("maintenance.auto", "false")]
    with _mirrors_lock:
        lock = _mirror_locks.setdefault(mirror, threading.Lock())
    with lock:  # two fetches into one mirror would race for its ref locks
        result = _git(mirror, args, timeout, pairs, _REMOTE_PROTOCOLS)
    if result.returncode:
        raise ReviewGitError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def remote_heads(repo: str | Path) -> dict[str, str] | None:
    """Branch -> tip sha on origin, from one `ls-remote` round trip. None when
    the remote is unreachable."""
    mirror = _mirror(repo)
    if mirror is None:
        return None
    try:
        out = _owner_git(mirror[0], ["ls-remote", "--heads", "--end-of-options", mirror[1]], 20)
    except ReviewGitError:
        return None
    heads: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/") :]] = sha
    return heads


def fetch(
    repo: str | Path, refs: list[str], *, tags: bool = True, launched_only: bool = True
) -> str | None:
    """Bring the named remote branches ("*" for all) and the tags up to date,
    into the mirror and from there into the repository. Every named ref must
    exist on origin (see remote_heads). Bounded and non-fatal: returns the
    error text when the network is unavailable."""
    mirror = _mirror(repo, launched_only)
    if mirror is None:
        return "no origin"
    tag_args = ["--tags"] if tags else []
    try:
        _owner_git(
            mirror[0],
            [
                "fetch",
                "--quiet",
                "--no-recurse-submodules",
                *tag_args,
                "--end-of-options",
                mirror[1],
            ]
            + [f"+refs/heads/{ref}:refs/heads/{ref}" for ref in refs],
            25,
        )
        run(
            repo,
            "fetch",
            "--quiet",
            "--no-recurse-submodules",
            *tag_args,
            "--end-of-options",
            str(mirror[0]),
            *[f"+refs/heads/{ref}:refs/remotes/origin/{ref}" for ref in refs],
            timeout=25,
            local_folder=True,
            launched_only=launched_only,
        )
    except ReviewGitError as exc:
        return str(exc) or "fetch failed"
    return None
