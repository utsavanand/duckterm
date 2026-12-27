"""Starting autopilot runs and listing them.

Each run lives under <home>/autopilot/runs/<run-id>/: `autopilot.json` says
what started it, `repo/` is the host clone the sandbox mounts, and the kit
runner's own receipt is `repo/.duckterm/runs/<runner-id>/run.json`. The list
reads those files; there is no table (spec §7.3).
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from duckterm import github_projects
from duckterm.autopilot import (
    catalog,
    delivery,
    executor,
    github_ci,
    github_push,
    github_watch,
    issue_status,
    sandbox,
    store,
)
from duckterm.autopilot.executor import AutopilotExecutor, RunDirs, prepare_github
from duckterm.autopilot.sandbox import Gateway, Sandbox
from duckterm.kits import install, plan, runner
from duckterm.kits import manifest as kit_manifest

KEYCHAIN_SERVICE = "duckterm-autopilot-claude"
HARNESS = "claude-code"
ACTIVE = frozenset({"starting", "running"})
TOKEN_TTL = 6 * 3600
LIMITS = runner.Limits(yolo=True)
# What a gate shows the owner is a step's output; this much of it is plenty.
SHOWN_CHARS = 20000
# The CI step lists each check; a repository with more than this has the rest
# on its pull request.
CI_CHECKS_KEPT = 100
# Model calls shown on a run's page: the latest this many.
CALLS_SHOWN = 500


def runs_root() -> Path:
    return store.root() / "runs"


def subscription_token() -> str | None:
    proc = subprocess.run(
        [
            "security",
            "find-generic-password",
            "-a",
            os.environ.get("USER", ""),
            "-s",
            KEYCHAIN_SERVICE,
            "-w",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


AUTH_CAP = 64_000


def chatgpt_login() -> tuple[str, str] | None:
    """Codex's ChatGPT sign-in on this Mac (access token, account id), which
    the gateway uses for Codex steps. Codex refreshes it whenever it runs
    here; None when Codex is not signed in with ChatGPT."""
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    # only the owner's own regular file: not a link to something else, not one
    # another user could have written
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            return None
        raw = f.read(AUTH_CAP + 1)
    if len(raw) > AUTH_CAP:
        return None
    try:
        tokens = json.loads(raw).get("tokens") or {}
    except (ValueError, AttributeError):
        return None
    token, account = tokens.get("access_token"), tokens.get("account_id")
    return (str(token), str(account)) if token and account else None


def readiness() -> list[str]:
    """What stops a run from starting on this Mac, in words for the app."""
    problems = []
    if not sandbox.docker_available():
        problems.append("Docker is not running")
    elif sandbox.docker("image", "inspect", sandbox.IMAGE, check=False).returncode != 0:
        problems.append(f"The sandbox image {sandbox.IMAGE} is not built")
    if subscription_token() is None:
        problems.append("No Claude subscription token in the Keychain")
    return problems


def start(autopilot: dict[str, Any], trigger: str, item: dict[str, Any]) -> str:
    """Record a run and start it on a thread. Returns the run id at once."""
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    meta = {
        "id": run_id,
        "autopilot": autopilot["id"],
        "autopilot_name": autopilot["name"],
        "workspace": autopilot.get("workspace") or "",
        "flow": autopilot["flow"],
        "repo": autopilot["repo"],
        "issue_repo": store.issue_repo(autopilot),
        "budget_m": autopilot["budget_m"],
        "approvals": autopilot.get("approvals") or {},
        "test_command": autopilot.get("test_command") or "",
        "trigger": trigger,
        "item": {k: item.get(k) for k in ("number", "title", "url", "started_by", "sha")},
        # the branch the run starts from and its pull request goes into; the
        # repository's default branch when empty
        "base": str(item.get("branch") or "") if trigger == "github-ci" else "",
        "branch": f"autopilot/{run_id}",
        "state": "starting",
        "started_at": int(time.time() * 1000),
    }
    _write_meta(runs_root() / run_id, meta)
    threading.Thread(
        target=_execute, args=(meta, item), name=f"autopilot-{run_id}", daemon=True
    ).start()
    return run_id


MAX_KIT_BYTES = 16 * 1024 * 1024


def _reviewed_copy(flow: catalog.Flow, root: Path) -> Path:
    """The kit folder a run installs from. An added kit's folder can change
    between the digest check and the install, so the run copies it into its
    own folder and checks the copy, which nothing else writes."""
    if flow.source != "added":
        return flow.kit_path
    copy = root / "kit"
    shutil.rmtree(copy, ignore_errors=True)
    try:
        _copy_hashed(flow.kit_path, copy)
        if not catalog.reviewed_at(flow.kit, copy):
            raise RuntimeError(catalog.changed(flow))
    except BaseException:
        shutil.rmtree(copy, ignore_errors=True)
        raise
    return copy


def _copy_hashed(src: Path, dst: Path) -> None:
    """What plan.kit_digest hashes and nothing else: regular files, each read
    without following a link, outside the folders it leaves out, at most
    MAX_KIT_BYTES in all. A link or a FIFO swapped in mid-copy is skipped, as
    the digest skips it."""
    total = 0
    for folder, dirs, files in os.walk(src):  # doesn't descend into linked folders
        dirs[:] = [d for d in dirs if not kit_manifest.undigested(d)]
        for name in files:
            if kit_manifest.undigested(name):
                continue
            path = Path(folder, name)
            try:
                data = catalog.read_small(path, MAX_KIT_BYTES - total)
            except catalog.TooLarge:
                raise RuntimeError(
                    f"the {src.name} MetaHarness is larger than {MAX_KIT_BYTES >> 20} MB"
                ) from None
            except OSError:  # a link (ELOOP) or not a regular file
                continue
            total += len(data)
            target = dst / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(path.lstat().st_mode & 0o755)


def _at_failed_commit(project: Path, meta: dict[str, Any], item: dict[str, Any]) -> None:
    """Start a CI fix from the commit whose CI failed, not from wherever the
    branch has moved since, so the fix is for the failure it was given."""
    sha = str(item.get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("the failed commit is missing from the run")
    try:
        _git_out(project, "merge-base", "--is-ancestor", sha, "HEAD")
    except subprocess.CalledProcessError:
        raise RuntimeError(f"{sha[:7]} is no longer on {meta.get('base')}") from None
    _git_out(project, "reset", "-q", "--hard", sha)


def _execute(meta: dict[str, Any], item: dict[str, Any]) -> None:
    root = runs_root() / meta["id"]
    _announce(root, "started")
    try:
        problems = readiness()
        if problems:
            raise RuntimeError("; ".join(problems))
        flow = catalog.find(meta["flow"])
        if not flow.reviewed:
            raise RuntimeError(catalog.changed(flow))
        dirs = prepare_github(meta["repo"], meta.get("base") or "", meta["branch"], root)
        if meta["trigger"] == "github-ci":
            _at_failed_commit(dirs.project, meta, item)
        _update(root, base_sha=_git_out(dirs.project, "rev-parse", "HEAD"))
        kit_root = _reviewed_copy(flow, root)
        try:
            kit = kit_manifest.load(kit_root)
            # Codex reviews what Claude Code builds, so the kit goes in for both.
            install.apply(plan.build(kit, dirs.project, [HARNESS, "codex"]))
        finally:
            if kit_root != flow.kit_path:
                shutil.rmtree(kit_root, ignore_errors=True)
        executor.hide_install(dirs)
        inputs = (
            {flow.triggers[meta["trigger"]]: json.dumps(item)}
            if flow.triggers.get(meta["trigger"])
            else {}
        )
        if "settings" in flow.inputs:
            approvals = meta.get("approvals") or {}
            inputs["settings"] = json.dumps(
                {
                    "spec_on_visible": bool(approvals.get("spec_on_visible")),
                    "test_command": meta.get("test_command") or "",
                }
            )
        _in_sandbox(
            root,
            dirs,
            lambda ex: runner.start(
                dirs.project,
                flow.id,
                harness=HARNESS,
                inputs=inputs,
                executor=ex,
                limits=LIMITS,
                executor_state={
                    "run_host": "mac",
                    "branch": meta["branch"],
                    "sandbox_id": ex.box.name,
                },
            ),
        )
        _deliver(root)
    except Exception as exc:  # noqa: BLE001 — any failure ends the run with its reason
        _update(root, state="failed", error=str(exc)[:500])
    _settle(root)


def answer(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Answer the gate a run waits at, then carry the run on from it in a new
    sandbox. The sandbox it asked from was removed when it stopped to wait."""
    root = runs_root() / run_id
    if "/" in run_id or not (root / "autopilot.json").is_file():
        raise KeyError(run_id)
    step, choice = str(body.get("step") or ""), str(body.get("answer") or "")
    note = str(body.get("note") or "").strip()[:4000] or None
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        gate = meta.get("merge_gate") or pending_gate(root)
        if meta["state"] != "waiting_gate" or gate is None:
            raise ValueError("This run is not waiting for an answer")
        if step != gate["step"] or choice not in gate["choices"]:
            raise ValueError(
                f"The run waits at {gate['step']} for one of: {', '.join(gate['choices'])}"
            )
        # A merge is bound to the head it was asked about, through Touch ID;
        # any other gate to the file it shows. Compared even when nothing is
        # shown, so emptying or deleting the spec while the run waits cannot
        # keep an earlier approval.
        if step != "merge-gate":
            if body.get("shown_sha256") != gate["shown_sha256"]:
                raise ValueError("What this gate shows changed since you read it; read it again")
            if gate["too_large"] and choice == "approve":
                raise ValueError("The spec is too large to review here, so it can't be approved")
            if gate["changed"]:
                raise ValueError(
                    "The spec was rewritten after the run asked, so it can't be answered; "
                    "cancel the run or rerun it from the spec"
                )
        # Only the owner reaches this API today; `by` is where a person's
        # name goes once runs are shared (people-and-projects spec).
        meta.setdefault("answers", []).append(
            {
                "step": step,
                "answer": choice,
                "note": note,
                "by": "owner",
                "at": int(time.time() * 1000),
            }
        )
        if step != "merge-gate":
            try:
                limit = int(store.get(meta["autopilot"])["max_runs"])
            except KeyError:  # the autopilot was removed; this run still finishes
                limit = 1
            if active(meta["autopilot"]) >= limit:
                raise ValueError(
                    f"{limit} of this autopilot's runs are running; answer when one finishes"
                )
        if step == "merge-gate":
            if choice == "approve":
                raise ValueError("Approving a merge needs Touch ID in the DuckTerm app")
            # the pull request stays open for the owner to finish by hand
            meta.update(
                state="ended",
                stage=None,
                outcome="Merge rejected; the pull request stays open",
                ended_at=int(time.time() * 1000),
            )
        else:
            meta["state"] = "running"
        _write_meta(root, meta)
    if step == "merge-gate":
        store.turn_off_auto_merge(meta["autopilot"])
        _settle(root)
        return {"ok": True}
    threading.Thread(
        target=_continue, args=(meta, step, choice, note), name=f"autopilot-{run_id}", daemon=True
    ).start()
    return {"ok": True}


def _continue(meta: dict[str, Any], step: str, choice: str, note: str | None) -> None:
    root = runs_root() / meta["id"]
    dirs = RunDirs(root)
    rejected = choice == "reject"
    try:
        run = _in_sandbox(
            root,
            dirs,
            lambda ex: runner.resume(
                dirs.project,
                meta["runner_run"],
                gate=(step, choice),
                note=note,
                executor=ex,
                limits=LIMITS,
            ),
            publish=not rejected,
        )
        if rejected and run.state["state"] == "succeeded":
            _update(root, state="rejected")
        else:
            _deliver(root)
    except Exception as exc:  # noqa: BLE001 — any failure ends the run with its reason
        _update(root, state="failed", error=str(exc)[:500])
    _settle(root)


def _in_sandbox(
    root: Path,
    dirs: RunDirs,
    drive: Callable[[AutopilotExecutor], runner.Run],
    *,
    publish: bool = True,
    main: bool = True,
) -> runner.Run:
    """Give the run a sandbox and a model token for as long as `drive` takes:
    to the end, a failure or a gate. Tokens a run used before a gate count
    against its budget after it. A run that succeeds is published unless the
    owner rejected it: rejecting routes the flow to its end, which the runner
    records as success. `main` is False for a flow run on the side (fixing
    CI), which leaves the run's state and receipt to its caller."""
    meta = json.loads((root / "autopilot.json").read_text())
    used = float(meta.get("tokens") or 0)  # the gateway weighs tokens, so a float
    left = int(meta["budget_m"] * 1_000_000 - used)
    if left <= 0:
        raise RuntimeError("the run has used its token budget")
    gateway = Gateway(secret_path=store.root() / "gateway-secret")
    box: Sandbox | None = None
    token = None
    try:
        gateway.ensure(
            anthropic_key=None,
            openai_key=None,
            anthropic_oauth_token=subscription_token(),
            chatgpt=chatgpt_login(),
        )
        box = Sandbox.create(meta["id"], gateway=gateway.name, mounts=dirs.mounts())
        _sandbox_started(root, box)
        box.trust(str(dirs.project))
        token = gateway.mint(meta["id"], budget=left, ttl=TOKEN_TTL)
        _update(root, state="running", sandbox=box.name)
        run = drive(AutopilotExecutor(box, dirs, token, meta["branch"]))
        if not main:
            return run
        triaged = _triage(run.state)
        if publish and not triaged and run.state["state"] == "succeeded":
            # not done until the pull request is open
            _update(root, state="running", stage="publishing", runner_run=run.id)
        else:
            _update(root, state=run.state["state"], runner_run=run.id)
        if triaged:
            # the issue cannot be fixed as written: nothing was built to publish
            _update(root, state=triaged[0], outcome=triaged[1])
        elif publish and run.state["state"] == "succeeded":
            _publish(root, meta, dirs.project, meta["base_sha"], run.state)
            if not json.loads((root / "autopilot.json").read_text()).get("pr"):
                _update(root, state="succeeded", stage=None)
        return run
    finally:
        if token:
            info = gateway.usage(token)
            spent = info.get("used")
            used += spent if isinstance(spent, int | float) else 0
            gateway.revoke(token)
            _update(root, tokens=used)
            _save_calls(root, info.get("calls"))
        if box:
            box.destroy()
            _sandbox_ended(root)


def _sandbox_started(root: Path, box: Sandbox) -> None:
    """A run gets a new sandbox each time it starts or resumes after a gate;
    its Sandbox tab lists them."""
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        entry = {"name": box.name, "runtime": box.runtime, "started_at": _now()}
        meta["sandboxes"] = [*(meta.get("sandboxes") or []), entry][-50:]
        _write_meta(root, meta)


def _sandbox_ended(root: Path) -> None:
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        boxes = meta.get("sandboxes") or []
        if boxes and not boxes[-1].get("ended_at"):
            boxes[-1]["ended_at"] = _now()
            _write_meta(root, meta)


def _save_calls(root: Path, calls: object) -> None:
    """The model calls a sandbox's run token made, from the model proxy."""
    if not isinstance(calls, list) or not calls:
        return
    with (root / "calls.jsonl").open("a") as f:
        for call in calls:
            if isinstance(call, dict):
                f.write(json.dumps(call) + "\n")


def _calls(root: Path) -> tuple[list[dict[str, Any]], int]:
    """The latest CALLS_SHOWN model calls and how many there were."""
    try:
        lines = (root / "calls.jsonl").read_text().splitlines()
    except OSError:
        return [], 0
    out = []
    for line in lines[-CALLS_SHOWN:]:
        try:
            call = json.loads(line)
        except ValueError:
            continue
        if isinstance(call, dict):
            out.append(call)
    return out, len(lines)


# What triage chose when it ended the run: an issue's needs_info or decline,
# a CI failure's flaky or outside (not a fault a change can fix).
TRIAGE_ENDS = {
    "needs_info": "needs_info",
    "decline": "declined",
    "flaky": "declined",
    "outside": "declined",
}


def _triage(state: dict[str, Any]) -> tuple[str, str] | None:
    """(state, why) when a finished run stopped at triage, else None."""
    if state.get("state") != "succeeded":
        return None
    triage = [a for a in state.get("attempts") or [] if a.get("step") == "triage"]
    choice = triage[-1].get("choice") if triage else None
    if choice in TRIAGE_ENDS:
        reason = str(triage[-1].get("reason") or "")
        if choice in ("flaky", "outside"):
            reason = f"{'Flaky' if choice == 'flaky' else 'Not in the code'}: {reason}"
        return TRIAGE_ENDS[choice], reason
    return None


def _settle(root: Path) -> None:
    """A run waiting at a gate has not ended; anything else has. Either way
    the issue hears where the run stands."""
    meta = json.loads((root / "autopilot.json").read_text())
    if meta.get("stage") == "handoff":  # ends when the server delivers it
        return
    if meta["state"] == "waiting_gate":
        gate = meta.get("merge_gate") or pending_gate(root) or {}
        _announce(root, str(gate.get("step") or "spec-gate"), str(gate.get("why") or ""))
        return
    if not meta.get("ended_at"):
        _update(root, ended_at=int(time.time() * 1000))
    # a cancel that lands mid-step keeps the step's outcome, which can be
    # model text: a cancelled run says only why the server cancelled it
    detail = str(
        (meta.get("cancel_reason") if meta["state"] == "cancelled" else meta.get("outcome")) or ""
    )
    if meta["state"] == "needs_info":
        questions = _newest_output(
            root / "repo", _receipt(root) or {}, "questions", SPEC_CAP, step="triage"
        )
        detail = questions.decode(errors="replace") if questions else detail
    if meta["state"] in ("failed", "needs_info", "declined", "rejected", "ended", "cancelled"):
        _announce(root, meta["state"], detail)


def _announce(root: Path, kind: str, detail: str = "") -> None:
    """Post a status comment on the run's issue, once per kind. A failure to
    comment is recorded and never fails the run."""
    meta = json.loads((root / "autopilot.json").read_text())
    number = (meta.get("item") or {}).get("number")
    posted = meta.get("comments") or {}
    if meta.get("trigger") != "github-issue" or not number or kind in posted:
        return
    body = issue_status.message(meta, kind, detail)
    if body is None:
        return
    try:
        token, _ = github_projects.local_token()
        cid = github_push.comment(meta.get("issue_repo") or meta["repo"], int(number), body, token)
    except Exception as exc:  # noqa: BLE001 — a status comment must not end the run
        _update(root, comment_error=str(exc)[:200])
        return
    activity = [*(meta.get("activity") or []), {"kind": kind, "at": _now(), "text": body}]
    _update(root, comments={**posted, kind: cid}, activity=activity)


def _publish(
    root: Path, meta: dict[str, Any], project: Path, base_sha: str, state: dict[str, Any]
) -> None:
    """Push the run branch and open a pull request for it. A run that
    changed nothing opens nothing. A failure here is recorded on the run and
    ends it; the branch stays on this Mac either way."""
    if _git_out(project, "rev-list", "--count", f"{base_sha}..HEAD") == "0":
        _update(root, pr_skipped="the run changed no files")
        return
    try:
        token, _ = github_projects.local_token()
        check_workflows(project, meta, base_sha, token)
        github_push.push(project, meta["repo"], meta["branch"], token, base_sha)
        _update(root, pushed=True)
        pr = github_push.open_pull_request(
            meta["repo"],
            meta["branch"],
            pr_title(meta, meta["item"]),
            pr_body(meta, meta["item"], project, state),
            token,
            base=meta.get("base") or None,
        )
        _update(root, pr=pr)
        _announce(root, "pr")
    except github_push.PushRefused as exc:
        _update(root, pushed=False, pr_skipped=str(exc))
    except Exception as exc:  # noqa: BLE001 — record why publishing failed, then end the run
        _update(root, pr_error=str(exc)[:300])
        raise RuntimeError(f"could not open the pull request: {exc}") from exc


def check_workflows(project: Path, meta: dict[str, Any], base_sha: str, token: str) -> None:
    """Refuse the push when a workflow in the run's own clone would run with a
    secret or a writing token for its branch or pull request (see
    github_ci.privileged_workflows). Setup and the triggers check through
    GitHub; this covers every push, a rerun's and a CI fix's among them, at
    the commit the branch grew from and at the base branch's head now, whose
    workflows the pull request runs with. The run's own changes are checked
    first: one that touches a workflow is refused as such."""
    github_push.check_changes(project, base_sha)
    listed = _git_out(project, "ls-tree", base_sha, ".github/workflows/")
    files: dict[str, str | None] = {}
    for folder in (".github", ".github/workflows"):
        entry = _git_out(project, "ls-tree", base_sha, folder)
        if entry and entry.split()[1] != "tree":  # a symlink or a file in its place
            files[github_ci.UNREADABLE] = None
    for entry in listed.splitlines():
        mode, path = entry.split(" ", 1)[0], entry.split("\t", 1)[1]
        name = path.rsplit("/", 1)[-1]
        if not name.lower().endswith((".yml", ".yaml")):
            continue
        try:
            # a symlink's blob is its target's path, not the workflow
            files[name] = (
                None if mode == "120000" else _git_out(project, "show", f"{base_sha}:{path}")
            )
        except (subprocess.CalledProcessError, UnicodeDecodeError):
            files[name] = None  # refused by name, like any workflow it can't read
    get = github_watch.api(token)
    base = meta.get("base") or str(
        (get(f"/repos/{meta['repo']}") or {}).get("default_branch") or ""
    )
    found = github_ci.privileged_workflows(files, github_ci.default_write(get, meta["repo"]))
    if base:
        current = github_ci.secret_workflows(get, meta["repo"], base)
        found += [name for name in current if name not in found]
    if found or not base:
        raise github_push.PushRefused(
            f"not pushed: {', '.join(found) or 'the workflows'} in {meta['repo']} would run with "
            "secrets or a token that can write for this branch or its pull request"
        )


def cancel(run_id: str, reason: str = "") -> dict[str, Any]:
    """Stop a run: its sandbox is removed, which ends the step running in it,
    and a CI wait stops at its next look. The branch and any pull request stay.
    A merge already under way is not stopped."""
    root = runs_root() / run_id
    if "/" in run_id or not (root / "autopilot.json").is_file():
        raise KeyError(run_id)
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        if meta["state"] not in (*ACTIVE, "waiting_gate"):
            raise ValueError("This run has already ended")
        if meta.get("stage") == "merging":
            raise ValueError("The pull request is being merged; it cannot be cancelled now")
        meta.update(
            state="cancelled", stage=None, cancel_reason=reason, ended_at=int(time.time() * 1000)
        )
        _write_meta(root, meta)
    Sandbox(run_id, "runc").destroy()
    _settle(root)
    return {"ok": True}


def cancel_unlabelled(autopilot_id: str, labelled: set[int]) -> None:
    """Removing the label cancels that issue's run (issue-flow spec §1), for
    runs the label started; a run started by hand is not the label's."""
    for meta in list_runs():
        if (
            meta["autopilot"] == autopilot_id
            and meta["state"] in (*ACTIVE, "waiting_gate")
            and meta.get("stage") != "merging"
            and meta["item"].get("started_by")
            and meta["item"].get("number") not in labelled
        ):
            with contextlib.suppress(ValueError):  # it ended while we looked
                cancel(meta["id"], "the label was removed")


def rerun(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Run a run that ended (or waits at a gate) again from one of its flow's
    steps, in a new sandbox on its branch as it stands. Steps before it keep
    their outputs."""
    root = runs_root() / run_id
    if "/" in run_id or not (root / "autopilot.json").is_file():
        raise KeyError(run_id)
    step = str(body.get("step") or "")
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        if meta["state"] in ACTIVE or meta["state"] == "merged":
            raise ValueError("Only a run that ended or waits for you can run again")
        if not meta.get("runner_run"):
            raise ValueError("This run never started its flow; start a new run instead")
        if step not in _rerun_steps(root):
            raise ValueError(f"The run never reached {step!r}")
        for field in ("error", "outcome", "stage", "merge_gate", "ended_at", "cancel_reason"):
            meta.pop(field, None)
        # the issue hears again how this attempt ends
        meta["comments"] = {
            k: v for k, v in (meta.get("comments") or {}).items() if k in ("started", "pr")
        }
        meta.update(state="running", rerun_from=step)
        _write_meta(root, meta)
    threading.Thread(
        target=_rerun, args=(root, meta, step), name=f"autopilot-{run_id}", daemon=True
    ).start()
    return {"ok": True}


def _rerun_steps(root: Path) -> list[str]:
    """Steps of the run's own flow that it reached, in order; steps of a flow
    run on the side (fixing CI) are not the run's to rerun."""
    found = sorted((root / "repo" / runner.RUNS).glob("*/run.json"))
    main = _one_receipt(root, found[0]) if found else None
    return list(dict.fromkeys(str(a.get("step")) for a in (main or {}).get("attempts") or []))


def _rerun(root: Path, meta: dict[str, Any], step: str) -> None:
    dirs = RunDirs(root)
    try:
        _in_sandbox(
            root,
            dirs,
            lambda ex: runner.rerun(
                dirs.project, meta["runner_run"], step, executor=ex, limits=LIMITS
            ),
        )
        _deliver(root)
    except Exception as exc:  # noqa: BLE001 — any failure ends the run with its reason
        _update(root, state="failed", error=str(exc)[:500])
    _settle(root)


TRANSCRIPT_CAP = 4_000_000
EVENTS = 400
EVENT_CHARS = 2000


def transcript(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """What one step attempt did, from its harness's event stream: messages,
    tool calls and their results, in order. Text is the model's and the
    tools', so the app shows it as plain text."""
    root = runs_root() / run_id
    if "/" in run_id or not (root / "autopilot.json").is_file():
        raise KeyError(run_id)
    step, attempt = str(body.get("step") or ""), body.get("attempt")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", step) or not isinstance(attempt, int):
        raise ValueError("Name a step and an attempt number")
    found = sorted((root / "repo" / runner.RUNS).glob(f"*/{step}/{attempt}/{runner.TRANSCRIPT}"))
    raw = _read_capped(root, str(found[-1].relative_to(root)), TRANSCRIPT_CAP) if found else None
    if raw is None:
        return {"events": [], "kept": False}
    events: list[dict[str, Any]] = []
    for line in raw.decode(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.extend(_events(event))
    return {"events": events[-EVENTS:], "kept": True, "cut": len(events) > EVENTS}


def _events(e: dict[str, Any]) -> list[dict[str, Any]]:
    """One harness event as transcript lines: Claude Code's stream-json, or
    Codex's exec --json."""
    out: list[dict[str, Any]] = []

    def add(kind: str, text: Any, name: str = "", error: bool = False) -> None:
        out.append(
            {"kind": kind, "name": name, "text": str(text or "")[:EVENT_CHARS], "error": error}
        )

    if e.get("type") in ("assistant", "user"):
        for part in (e.get("message") or {}).get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                add("message", part.get("text"))
            elif part.get("type") == "tool_use":
                args = part.get("input") or {}
                shown = next(
                    (args[k] for k in ("command", "file_path", "pattern", "path") if args.get(k)),
                    json.dumps(args)[:300],
                )
                add("tool", shown, str(part.get("name") or ""))
            elif part.get("type") == "tool_result":
                content = part.get("content")
                if isinstance(content, list):
                    content = " ".join(
                        str(c.get("text") or "") for c in content if isinstance(c, dict)
                    )
                add("result", content, error=bool(part.get("is_error")))
    elif e.get("type") == "item.completed":
        item = e.get("item") or {}
        if item.get("type") == "agent_message":
            add("message", item.get("text"))
        elif item.get("type") == "command_execution":
            add("tool", item.get("command"), "shell", error=bool(item.get("exit_code")))
            add("result", item.get("aggregated_output"), error=bool(item.get("exit_code")))
        elif item.get("type") == "error":
            add("message", item.get("message"), error=True)
        elif item.get("type") == "file_change":
            paths = ", ".join(str(c.get("path")) for c in item.get("changes") or [])
            add("tool", paths, "edit")
    return out


def _cancelled(root: Path) -> bool:
    return bool(json.loads((root / "autopilot.json").read_text())["state"] == "cancelled")


def _deliver(root: Path) -> None:
    """Carry a run whose pull request is open on to its merge: wait for CI,
    fix a failure (at most delivery.FIX_CI_MAX times), then merge or wait for
    the owner's approval as the merge policy says. Also picks a CI wait up
    again after a restart. Raises on anything that ends the run."""
    meta = json.loads((root / "autopilot.json").read_text())
    pr = meta.get("pr")
    if not pr or meta["state"] not in ("succeeded", "running"):
        return
    project = root / "repo"
    token, _ = github_projects.local_token()
    fixes = int(meta.get("ci_fixes") or 0)
    while True:
        head = _git_out(project, "rev-parse", "HEAD")
        _update(root, state="running", stage="ci", ci_head=head, ci_checks=[])
        result, log = delivery.wait_ci(
            meta["repo"],
            head,
            token,
            stop=lambda: _cancelled(root),
            seen=lambda found: _update(root, ci_checks=found[:CI_CHECKS_KEPT]),
        )
        if result == "stopped":
            return
        _update(root, ci=result)
        if result in ("pass", "none"):
            break
        if result == "timeout":
            raise RuntimeError("CI did not finish within 60 minutes; the pull request stays open")
        if fixes >= delivery.FIX_CI_MAX:
            raise RuntimeError(f"CI still failed after {fixes} fixes; the pull request stays open")
        fixes += 1
        _update(root, stage="fixing-ci", ci_fixes=fixes)
        _fix_ci(root, meta, log)
        if _git_out(project, "rev-parse", "HEAD") == head:
            raise RuntimeError("fixing CI changed nothing; the pull request stays open")
        check_workflows(project, meta, meta["base_sha"], token)
        github_push.push(project, meta["repo"], meta["branch"], token, meta["base_sha"])
    receipt = _receipt(root) or {}
    changed = (changes(project, meta["base_sha"]) or {}).get("files")
    if changed is None:
        raise RuntimeError(
            "could not read the change to decide the merge; the pull request stays open"
        )
    files = [str(f["path"]) for f in changed]
    try:
        entry = store.get(meta["autopilot"])
    except KeyError:
        entry = {}
    if entry.get("repo") != meta["repo"]:
        # the autopilot now points at another repository: its rules and
        # auto-merge were set for that one, so this merge asks
        entry = {}
    hits = delivery.path_hits(files, store.paths(entry) if entry else [])
    spec_class = classification(project, receipt, step="spec")
    diff_class = classification(project, receipt, step="security")
    if meta["trigger"] == "github-ci":
        # A CI fix has no spec to weigh it by, so the owner merges every one;
        # what would keep it from being low risk is listed too, for the owner
        # to read before approving.
        reasons = [
            "you merge every CI fix",
            *delivery.not_low_risk(
                changed,
                result,
                result == "pass" and github_push.all_success(meta["repo"], head, token),
                fixes,
                diff_class,
                diff_class,
                str(meta.get("test_command") or ""),
            ),
        ]
        mode = "off"
    else:
        reasons = delivery.merge_policy(
            spec_class,
            diff_class,
            hits,
            any(g.get("step") == "spec-gate" for g in receipt.get("gates") or []),
        )
        # Merging without a person needs low risk too, read here from the
        # final diff and CI.
        reasons += delivery.not_low_risk(
            changed,
            result,
            result == "pass" and github_push.all_success(meta["repo"], head, token),
            fixes,
            spec_class,
            diff_class,
            str(meta.get("test_command") or ""),
        )
        reasons = list(dict.fromkeys(reasons))
        mode = str(entry.get("auto_merge") or "off")
    _update(root, path_hits=hits, merge_reasons=reasons)
    merge_by = str(entry.get("merge_by") or "autopilot")
    if merge_by == "owner":
        _update(root, state="succeeded", stage=None, outcome="open for you to merge on GitHub")
        _announce(root, "ready")
        return
    if merge_by == "agent":
        agent = entry.get("merge_agent") or {}
        handoff = {"key": agent.get("key"), "name": agent.get("name")}
        if not reasons:
            _update(root, stage="handoff", handoff={**handoff, "asked_at": _now()})
            return
        # A change that is not low risk waits for the owner's Touch ID before
        # any agent may merge it, as every merge does (owner, 2026-11-28).
        gate = delivery.merge_gate(reasons, "off", head, pr)
        assert gate is not None  # reasons make a gate
        gate["question"] = (
            f"Hand pull request #{pr['number']} to {handoff['name'] or 'the agent'} to merge?"
        )
        gate["handoff"] = handoff
        _update(root, state="waiting_gate", stage="merge-gate", merge_gate=gate)
        return
    gate = delivery.merge_gate(reasons, mode, head, pr)
    if gate:
        _update(root, state="waiting_gate", stage="merge-gate", merge_gate=gate)
        return
    _merge(root, head)


def _fix_ci(root: Path, meta: dict[str, Any], log: str) -> None:
    dirs = RunDirs(root)
    settings = json.dumps({"test_command": meta.get("test_command") or ""})
    run = _in_sandbox(
        root,
        dirs,
        lambda ex: runner.start(
            dirs.project,
            "autopilot/fix-ci",
            harness=HARNESS,
            inputs={"log": log or "CI failed with no log", "settings": settings},
            executor=ex,
            limits=LIMITS,
            executor_state={"run_host": "mac", "branch": meta["branch"], "sandbox_id": ex.box.name},
        ),
        main=False,
    )
    if run.state["state"] != "succeeded":
        why = (run.state.get("failure") or {}).get("reason") or run.state["state"]
        raise RuntimeError(f"fixing CI failed: {why}")


def _merge(root: Path, approved: str) -> None:
    """Merge the pull request only at the commit CI passed on and the owner
    approved, and only if it is still the pull request's head: a push after
    either stops the merge (issue-flow spec §5)."""
    meta = json.loads((root / "autopilot.json").read_text())
    if meta["state"] == "cancelled":
        return
    pr = meta["pr"]
    token, _ = github_projects.local_token()
    _update(root, state="running", stage="merging")
    pull = github_push.pull(meta["repo"], int(pr["number"]), token)
    if _ended_on_github(root, pull, "running"):
        return
    current = str(pull["head"]["sha"])
    if not meta.get("ci_head") == approved == current:
        raise RuntimeError(
            "the pull request moved after CI or approval; nothing was merged, it stays open"
        )
    try:
        merged = github_push.merge(
            meta["repo"], int(pr["number"]), approved, pr_title(meta, meta["item"]), token
        )
    except github_push.MergeRefused as exc:
        raise RuntimeError(f"GitHub would not merge: {exc}") from None
    _update(root, state="merged", stage=None, merged_sha=merged)
    _announce(root, "merged")


def waiting_merges() -> list[Path]:
    """Runs waiting for the owner's approval to merge their pull request."""
    out = []
    for meta_path in runs_root().glob("*/autopilot.json") if runs_root().is_dir() else []:
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            continue  # one unreadable run must not stop the watch every tick
        if meta.get("state") == "waiting_gate" and meta.get("merge_gate") and meta.get("pr"):
            out.append(meta_path.parent)
    return out


def close_merged_elsewhere(roots: list[Path], token: str) -> None:
    """End each run whose pull request was merged or closed on GitHub while
    it waited for approval. Otherwise the owner is asked to approve a merge
    that already happened: duckterm-reports#3's run asked for four days."""
    for root in roots:
        meta = json.loads((root / "autopilot.json").read_text())
        try:
            pull = github_push.pull(meta["repo"], int(meta["pr"]["number"]), token)
        except Exception:  # noqa: BLE001 — GitHub unreachable: the next tick looks again
            continue
        _ended_on_github(root, pull, "waiting_gate")


def _ended_on_github(root: Path, pull: dict[str, Any], expected: str) -> bool:
    """Record a pull request merged or closed on GitHub without the run, if
    the run is still in the `expected` state; True when it ended the run."""
    if pull.get("merged"):
        fields = {
            "state": "merged",
            "stage": None,
            "merged_sha": str(pull.get("merge_commit_sha") or ""),
            "outcome": "merged on GitHub, outside this run",
        }
        kind = "merged-elsewhere"
    elif pull.get("state") == "closed":
        fields = {
            "state": "cancelled",
            "stage": None,
            "cancel_reason": "the pull request was closed on GitHub",
        }
        kind = ""
    else:
        return False
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        if meta["state"] != expected:  # approved, cancelled or ended while we looked
            return False
        meta.pop("merge_gate", None)
        _apply(meta, fields)
        _write_meta(root, meta)
    if kind:
        _announce(root, kind)
    _settle(root)
    return True


def merge_challenge(run_id: str) -> dict[str, Any]:
    """A Touch ID challenge for the merge the run waits for: the Mac app signs
    it with the Secure Enclave key, so a session holding the install token
    still cannot approve a merge."""
    from duckterm.review import approvals

    root, meta, gate = _waiting_merge(run_id)
    if not approvals.key_status()["enrolled"]:
        raise ValueError("No Touch ID key is bound; open the DuckTerm app on this Mac")
    payload = approvals.challenge(
        {
            "repo": str(root / "repo"),
            "github": meta["repo"],
            "pr": str(meta["pr"]["number"]),
            "head": gate["head"],
            "folder": _approval_folder(gate),
            "release": run_id,
        }
    )
    return {"payload": payload}


def _approval_folder(gate: dict[str, Any]) -> str:
    """What the Touch ID prompt says the approval is for (ApprovalSigner.swift):
    a merge, or a hand-off naming the agent that gets the pull request."""
    if not gate.get("handoff"):
        return "autopilot"
    name = str(gate["handoff"].get("name") or "")
    return "autopilot-handoff:" + (name if re.fullmatch(r"[A-Za-z0-9 ._-]{1,40}", name) else "")


def merge_approve(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Merge on a Touch ID signature over this run's challenge."""
    from duckterm.review import approvals

    try:
        payload = str(body.get("payload") or "")
        fields = approvals.take_challenge(payload)
        signed = approvals.verify(payload, body.get("signature"))
    except approvals.ApprovalError as exc:
        raise ValueError(str(exc)) from None
    with _META_LOCK:
        root, meta, gate = _waiting_merge(run_id)
        if (
            fields["release"],
            fields["head"],
            fields["folder"],
            fields["github"],
            fields["pr"],
        ) != (
            run_id,
            gate["head"],
            _approval_folder(gate),
            meta["repo"],
            str(meta["pr"]["number"]),
        ):
            raise ValueError("That approval was for a different merge; approve again")
        if not signed:
            raise ValueError("The signature does not match this Mac's Touch ID key")
        meta.pop("merge_gate", None)  # one approval, one merge
        meta.setdefault("answers", []).append(
            {
                "step": "merge-gate",
                "answer": "approve",
                "by": "owner",
                "touch_id": True,
                "at": int(time.time() * 1000),
            }
        )
        if gate.get("handoff"):
            # approved for the merging agent: the server delivers it next
            _apply(
                meta,
                {
                    "state": "running",
                    "stage": "handoff",
                    "handoff": {**gate["handoff"], "asked_at": _now()},
                },
            )
            _write_meta(root, meta)
            return {"ok": True}
        _apply(meta, {"state": "running", "stage": "merging"})
        _write_meta(root, meta)
    threading.Thread(
        target=_merge_approved, args=(root, gate), name=f"autopilot-{run_id}", daemon=True
    ).start()
    return {"ok": True}


def auto_merge_challenge(autopilot_id: str) -> dict[str, Any]:
    """A Touch ID challenge for turning auto-merge on, bound to the autopilot
    and to its repositories and path rules as they are now."""
    from duckterm.review import approvals

    entry = store.get(autopilot_id)
    if not approvals.key_status()["enrolled"]:
        raise ValueError("No Touch ID key is bound; open the DuckTerm app on this Mac")
    payload = approvals.challenge(
        {
            "repo": store.issue_repo(entry),
            "github": entry["repo"],
            "pr": "auto-merge",
            "head": _setup_digest(entry),
            "folder": "autopilot",
            "release": autopilot_id,
        }
    )
    return {"payload": payload}


def auto_merge_approve(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Turn auto-merge on, on a Touch ID signature over this autopilot's
    challenge. A request with the install token alone never can."""
    from duckterm.review import approvals

    try:
        payload = str(body.get("payload") or "")
        fields = approvals.take_challenge(payload)
        signed = approvals.verify(payload, body.get("signature"))
    except approvals.ApprovalError as exc:
        raise ValueError(str(exc)) from None
    if (fields["release"], fields["pr"], fields["folder"]) != (
        autopilot_id,
        "auto-merge",
        "autopilot",
    ):
        raise ValueError("That approval was for another setup; approve again")
    if not signed:
        raise ValueError("The signature does not match this Mac's Touch ID key")

    def refuse(entry: dict[str, Any]) -> str | None:
        if (fields["github"], fields["head"]) != (entry["repo"], _setup_digest(entry)):
            return "That approval was for another setup; approve again"
        return None

    return store.turn_on_auto_merge(autopilot_id, refuse)


def _setup_digest(entry: dict[str, Any]) -> str:
    setup = [entry["repo"], store.issue_repo(entry), store.paths(entry)]
    return hashlib.sha256(json.dumps(setup, sort_keys=True).encode()).hexdigest()


def _merge_approved(root: Path, gate: dict[str, Any]) -> None:
    meta = json.loads((root / "autopilot.json").read_text())
    try:
        _merge(root, gate["head"])
    except Exception as exc:  # noqa: BLE001 — any failure ends the run with its reason
        _update(root, state="failed", error=str(exc)[:500])
        store.turn_off_auto_merge(meta["autopilot"])
    _settle(root)


def _waiting_merge(run_id: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    root = runs_root() / run_id
    if "/" in run_id or not (root / "autopilot.json").is_file():
        raise KeyError(run_id)
    meta = json.loads((root / "autopilot.json").read_text())
    gate = meta.get("merge_gate")
    if meta["state"] != "waiting_gate" or not gate:
        raise ValueError("This run is not waiting for a merge approval")
    return root, meta, gate


def issue_ref(meta: dict[str, Any], item: dict[str, Any]) -> str:
    """`#7`, or `owner/reports#7` when the issue is in another repository
    than the pull request; GitHub links and closes that form across repos."""
    other = meta.get("issue_repo")
    prefix = other if other and other != meta.get("repo") else ""
    return f"{prefix}#{item['number']}"


def pr_title(meta: dict[str, Any], item: dict[str, Any]) -> str:
    if meta.get("trigger") == "github-ci":
        return f"Fix CI on {meta.get('base') or 'the default branch'} ({str(item.get('sha'))[:7]})"
    number, title = item.get("number"), str(item.get("title") or "").strip()
    head = f"Fix {issue_ref(meta, item)}: " if number else ""
    return (head + title)[:120] or "Autopilot change"


def pr_body(
    meta: dict[str, Any], item: dict[str, Any], project: Path, state: dict[str, Any]
) -> str:
    """The spec the run wrote, a closing reference to the issue or the failed
    commit, and where it came from. A CI fix's diagnosis stays out: the body
    is public, and the diagnosis is model text that the CI log can steer."""
    parts = []
    if meta.get("trigger") == "github-ci":
        parts.append(f"CI failed on {meta.get('base')} at {item.get('url')}.")
        merges = "It waits for CI, then the owner decides whether to merge it."
    else:
        spec = spec_text(project, state)
        parts = [spec[:20000].strip()] if spec else []
        if item.get("number"):
            parts.append(f"Closes {issue_ref(meta, item)}.")
        merges = (
            "It waits for CI, then merges only with the owner's approval unless "
            "auto-merge is on."
        )
    parts.append(f"Opened by DuckTerm autopilot ({meta['flow']}, run {meta['id']}). {merges}")
    return "\n\n".join(parts)


def spec_text(project: Path, state: dict[str, Any]) -> str | None:
    """The newest spec the run wrote; for a CI fix, triage's diagnosis."""
    data = _newest_output(project, state, "spec", SPEC_CAP)
    if data is None:
        data = _newest_output(project, state, "cause", SPEC_CAP)
    return None if data is None else data.decode(errors="replace")


def classification(
    project: Path, state: dict[str, Any], step: str | None = None
) -> dict[str, Any] | None:
    """The newest classification a step wrote (the spec's, or the security
    review's of the diff; any step's when `step` is None), keeping only the
    fields the policy reads."""
    data = _newest_output(project, state, "classification", CLASS_CAP, step)
    try:
        found = json.loads(data) if data is not None else None
    except ValueError:
        return None
    if not isinstance(found, dict):
        return None
    return {k: found[k] for k in CLASS_FIELDS if k in found}


def _output_path(state: dict[str, Any], name: str) -> str | None:
    """Where in the clone the newest output `name` was written, as the
    receipt says; only a relative path inside the clone."""
    found = None
    for attempt in state.get("attempts") or []:
        out = (attempt.get("outputs") or {}).get(name)
        if isinstance(out, dict) and out.get("path"):
            found = str(out["path"])
    if not found or Path(found).is_absolute() or ".." in Path(found).parts:
        return None
    return found


def _newest_output(
    project: Path, state: dict[str, Any], name: str, cap: int, step: str | None = None
) -> bytes | None:
    """The newest file a step (any, or `step`) wrote as output `name`. The
    path comes from the run's receipt, which the sandbox could write, so a
    link or a path outside the clone is not read."""
    found = None
    for attempt in state.get("attempts") or []:
        if step is not None and attempt.get("step") != step:
            continue
        out = (attempt.get("outputs") or {}).get(name)
        if isinstance(out, dict) and out.get("path"):
            found = str(out["path"])
    if not found or Path(found).is_absolute() or ".." in Path(found).parts:
        return None
    return _read_capped(project, found, cap)


CLASS_CAP = 20_000
CLASS_FIELDS = ("surfaces", "user_visible", "regression", "security", "ai", "data", "size")
SPEC_CAP = 1_000_000
RECEIPT_CAP = 1_000_000
DIFF_CAP = 400_000


def _read_capped(root: Path, rel: str, cap: int) -> bytes | None:
    """At most cap bytes of root/rel, a file the sandbox may have written, or
    None. Each folder is opened relative to the last with O_NOFOLLOW, so a link
    anywhere on the path, even one swapped in by a live sandbox, is refused;
    and only a regular file is read, since a FIFO would block the reading
    thread for good."""
    parts = Path(rel).parts
    if not parts:
        return None
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        os.close(fd)
        fd = child
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as f:
            fd = -1
            return f.read(cap)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def changes(project: Path, base: str) -> dict[str, Any] | None:
    """The run's change against the commit it started from: each file's line
    counts and the patch, cut at DIFF_CAP bytes."""
    try:
        # -z: without it git quotes a path with non-ASCII, a quote, a tab or a
        # backslash ("migrations/0042_\303\251.py"), and the risk checks miss it
        numstat, _ = _git_capped(project, DIFF_CAP, "--numstat", "-z", base)
        # --raw -z is ":<old mode> <new mode> <old> <new> <status>\0<path>\0"
        raw = _git_capped(project, DIFF_CAP, "--raw", "-z", base)[0].split("\0")
        submodules = {
            path
            for head, path in zip(raw[::2], raw[1::2], strict=False)
            if "160000" in head.lstrip(":").split()[:2]
        }
        files = []
        for line in filter(None, numstat.split("\0")):
            added, removed, path = line.split("\t", 2)
            binary = added == "-"
            files.append(
                {
                    "path": path,
                    "added": 0 if binary else int(added),
                    "removed": 0 if binary else int(removed),
                    "binary": binary,
                    "submodule": path in submodules,
                }
            )
        patch, cut = _git_capped(project, DIFF_CAP, "--no-color", base)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return {"files": files, "patch": patch, "cut": cut}


def _git_capped(project: Path, cap: int, *args: str) -> tuple[str, bool]:
    """`git diff <args> HEAD`, read up to cap bytes and then stopped, and
    whether it was cut. The clone's config is the sandbox's, so no external
    diff driver, textconv or fsmonitor runs."""
    argv = ["git", "-c", "core.fsmonitor=false", "-C", str(project), "diff", "--no-renames"]
    argv += ["--no-ext-diff", "--no-textconv", *args[:-1], "--end-of-options", args[-1], "HEAD"]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        timer = threading.Timer(60, proc.kill)
        timer.start()
        try:
            out = proc.stdout.read(cap + 1)
        finally:
            timer.cancel()
        if len(out) > cap:
            proc.kill()
            return out[:cap].decode(errors="replace"), True
        if proc.wait(timeout=60):
            raise subprocess.CalledProcessError(proc.returncode, argv)
    return out.decode(errors="replace").strip(), False


def _git_out(project: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(project), *args], capture_output=True, text=True, timeout=60, check=True
    )
    return proc.stdout.strip()


def recover() -> None:
    """At server start: a run waiting for CI waits again, since nothing of it
    lived in the last server but the wait; any other run whose thread died
    with the last server is over."""
    for meta in list_runs():
        if meta["state"] in ACTIVE and meta.get("stage") == "ci":
            threading.Thread(
                target=_resume_ci, args=(runs_root() / meta["id"],), daemon=True
            ).start()
        elif meta["state"] in ACTIVE and meta.get("stage") == "handoff":
            continue  # still in the outbox; the next tick delivers it
        elif meta["state"] in ACTIVE:
            _update(runs_root() / meta["id"], state="interrupted", error="DuckTerm restarted")
            Sandbox(meta["id"], "runc").destroy()


def _resume_ci(root: Path) -> None:
    try:
        _deliver(root)
    except Exception as exc:  # noqa: BLE001 — any failure ends the run with its reason
        _update(root, state="failed", error=str(exc)[:500])
    _settle(root)


def list_runs() -> list[dict[str, Any]]:
    out = []
    base = runs_root()
    merge_by = {e["id"]: str(e.get("merge_by") or "autopilot") for e in store.load()}
    for meta_path in base.glob("*/autopilot.json") if base.is_dir() else []:
        meta = json.loads(meta_path.read_text())
        receipt = _receipt(meta_path.parent)
        if receipt:
            meta["steps"] = [
                {
                    "step": a["step"],
                    "attempt": a["attempt"],
                    "exit": a.get("exit"),
                    "choice": a.get("choice"),
                }
                for a in receipt.get("attempts") or []
            ]
            meta["current"] = (receipt.get("current") or {}).get("step")
            if meta["state"] == "running" and receipt.get("state") != "running":
                meta["runner_state"] = receipt.get("state")
            if receipt.get("failure"):
                meta["failure"] = receipt["failure"]
            if meta["state"] == "waiting_gate":
                meta["gate"] = meta.get("merge_gate") or pending_gate(meta_path.parent, receipt)
            meta["classification"] = classification(meta_path.parent / "repo", receipt)
            meta["spec_class"] = classification(meta_path.parent / "repo", receipt, step="spec")
            meta["diff_class"] = classification(meta_path.parent / "repo", receipt, step="security")
        meta["plan"] = planned_steps(meta, merge_by.get(meta["autopilot"], "autopilot"))
        out.append(meta)
    return sorted(out, key=lambda m: m["started_at"], reverse=True)


# What the server does after a flow: open the pull request, wait for CI, then
# whatever the autopilot's merge_by says.
DELIVERY = {
    "autopilot": ("pr", "ci", "merge-gate", "merging"),
    "owner": ("pr", "ci"),
    "agent": ("pr", "ci", "handoff"),
}
_FLOW_STEPS: dict[str, list[str]] = {}


def planned_steps(meta: dict[str, Any], merge_by: str) -> list[str]:
    """Every step a run is set to take, in order: the flow's own steps, then
    the server's delivery stages for `merge_by` (its autopilot's setting as
    it is now), for progress bars that show what is left."""
    flow_id = str(meta.get("flow") or "")
    if flow_id not in _FLOW_STEPS:
        try:
            flow = catalog.find(flow_id)
            kit = kit_manifest.load(flow.kit_path)
            for component in kit.by_kind("automation"):
                data = json.loads((kit.root / str(component.path)).read_text())
                if str(data.get("name") or component.name) == flow.name:
                    steps = data.get("steps") or []
                    _FLOW_STEPS[flow_id] = [str(s["id"]) for s in steps if "id" in s]
            _FLOW_STEPS[flow_id]  # noqa: B018 — KeyError when no component matched
        except (KeyError, OSError, ValueError):
            return []
    return [*_FLOW_STEPS[flow_id], *DELIVERY.get(merge_by, DELIVERY["autopilot"])]


def handoffs() -> list[dict[str, Any]]:
    """Pull requests waiting to be handed to their merging agent, for the
    server to deliver on its own thread (session inboxes live in its
    database)."""
    return [
        {
            "run_id": m["id"],
            "key": str((m.get("handoff") or {}).get("key") or ""),
            "workspace": str(m.get("workspace") or ""),
            "text": handoff_text(m),
        }
        for m in list_runs()
        if m["state"] in ACTIVE and m.get("stage") == "handoff"
    ]


def handoff_text(meta: dict[str, Any]) -> str:
    pr = meta.get("pr") or {}
    item = meta.get("item") or {}
    reasons = meta.get("merge_reasons") or []
    lines = [
        f"Autopilot run {meta['id']} opened pull request {meta['repo']}#{pr.get('number')} "
        f"({pr.get('url')}) for {item.get('url') or 'its trigger'}, and CI passed on "
        f"{str(meta.get('ci_head') or '')[:12]}.",
        "Please review and merge it as you would any pull request handed to you.",
    ]
    if reasons:
        lines.append(
            "The owner approved handing it to you with Touch ID. It is not low risk: "
            + "; ".join(str(r) for r in reasons)
            + "."
        )
    return "\n\n".join(lines)


def handed(run_id: str, message_id: str | None, error: str = "") -> None:
    """The server delivered the hand-off (or could not): the run ends."""
    root = runs_root() / run_id
    meta = json.loads((root / "autopilot.json").read_text())
    if meta.get("stage") != "handoff":
        return
    name = (meta.get("handoff") or {}).get("name") or "the agent"
    if message_id:
        _update(
            root,
            state="succeeded",
            stage=None,
            outcome=f"handed to {name}",
            handoff={**meta["handoff"], "message_id": message_id, "sent_at": _now()},
        )
        _announce(root, "handed")
    else:
        _update(
            root, state="failed", stage=None, error=f"could not hand it to {name}: {error}"[:500]
        )
    _settle(root)


def _now() -> int:
    return int(time.time() * 1000)


def get(run_id: str) -> dict[str, Any]:
    for meta in list_runs():
        if meta["id"] == run_id:
            return meta
    raise KeyError(run_id)


def detail(run_id: str) -> dict[str, Any]:
    """One run for its detail view: every attempt with its timing and the
    line it ended on, the issue it started from, the spec it wrote and the
    change on its branch."""
    meta = get(run_id)
    root = runs_root() / run_id
    receipt = _receipt(root) or {}
    project = root / "repo"
    meta["attempts"] = [
        {
            key: a.get(key)
            for key in (
                "step",
                "attempt",
                "kind",
                "status",
                "exit",
                "choice",
                "reason",
                "started_at",
                "finished_at",
                "harness",
            )
        }
        for a in receipt.get("attempts") or []
    ]
    meta["gates"] = receipt.get("gates") or []
    meta["rerun_steps"] = _rerun_steps(root)
    meta["loops"] = receipt.get("loops") or {}
    try:
        issue = json.loads(next(iter((receipt.get("inputs") or {}).values()), "") or "{}")
    except (TypeError, ValueError):
        issue = {}
    issue = issue if isinstance(issue, dict) else {}
    meta["issue_body"] = str(issue.get("body") or "")
    meta["ci_log"] = str(issue.get("log") or "")
    meta["spec"] = spec_text(project, receipt) if receipt else None
    meta["spec_path"] = _output_path(receipt, "spec") if receipt else None
    base = meta.get("base_sha") or _merge_base(project)
    meta["changes"] = changes(project, base) if base else None
    meta["calls"], meta["calls_total"] = _calls(root)
    limits = sandbox.Limits()
    meta["sandbox_spec"] = {
        "image": sandbox.IMAGE,
        "cpus": limits.cpus,
        "memory": limits.memory,
        "pids": limits.pids,
    }
    meta["clone_path"] = str(project) if project.is_dir() else None
    return meta


def _merge_base(project: Path) -> str | None:
    """Runs from before base_sha was recorded: the branch point from the
    default branch."""
    try:
        return _git_out(project, "merge-base", "HEAD", "origin/HEAD") or None
    except (OSError, subprocess.SubprocessError):
        return None


def active(autopilot_id: str) -> int:
    return sum(1 for m in list_runs() if m["autopilot"] == autopilot_id and m["state"] in ACTIVE)


def summary() -> dict[str, Any]:
    """The Home tile's contract (spec §7.3). "Today" is the local day."""
    midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)) * 1000
    runs = list_runs()
    today = [m for m in runs if m["started_at"] >= midnight]
    return {
        "available": True,
        "active": sum(1 for m in runs if m["state"] in ACTIVE),
        "waiting_gate": sum(1 for m in runs if m["state"] == "waiting_gate"),
        "done_today": sum(1 for m in today if m["state"] in ("succeeded", "merged")),
        "merged_today": sum(
            1 for m in runs if m["state"] == "merged" and (m.get("ended_at") or 0) >= midnight
        ),
        "failed_today": sum(1 for m in today if m["state"] == "failed"),
        "tokens_today": int(sum(float(m.get("tokens") or 0) for m in today)),
    }


def pending_gate(root: Path, receipt: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The gate the run waits at: its question, the answers it takes, the
    text of what it shows (a step's output file) and why the policy step
    before it asked, when one did."""
    receipt = receipt if receipt is not None else _receipt(root)
    pending = [g for g in (receipt or {}).get("gates") or [] if g.get("response") is None]
    if not pending:
        return None
    g = pending[-1]
    data = b""
    path = g["show"].get("path") if isinstance(g.get("show"), dict) else None
    if path and not Path(str(path)).is_absolute() and ".." not in Path(str(path)).parts:
        data = _read_capped(root / "repo", str(path), SPEC_CAP + 1) or b""
    shown = data.decode(errors="replace")[:SHOWN_CHARS]
    # the flow names a gate's policy step after it: spec-gate ← spec-policy
    asked_by = g["step"].removesuffix("-gate") + "-policy"
    policy = [a for a in (receipt or {}).get("attempts") or [] if a.get("step") == asked_by]
    return {
        "step": g["step"],
        "question": g.get("question") or "",
        "choices": g["choices"],
        "shown": shown,
        # an answer echoes this, so one given to an earlier spec cannot
        # approve a rewritten one. It covers the whole file the Spec tab
        # reads, not only the part shown here.
        "shown_sha256": hashlib.sha256(data).hexdigest(),
        "too_large": len(data) > SPEC_CAP,
        # rewritten since the run asked: the runner would refuse any answer
        "changed": len(data) <= SPEC_CAP
        and hashlib.sha256(data).hexdigest() != g.get("shown_sha256"),
        "why": str(policy[-1].get("reason") or "") if policy else "",
        "asked_at": int(g.get("asked_at") or 0) * 1000,
    }


def _receipt(root: Path) -> dict[str, Any] | None:
    """The run's receipt: its flow's, with the attempts of any flow run on the
    side after it (fixing CI) added in order, and the newest one's current
    step."""
    found = sorted((root / "repo" / runner.RUNS).glob("*/run.json"))
    receipts = [r for r in (_one_receipt(root, f) for f in found) if r is not None]
    if not receipts:
        return None
    # Runner ids end in a random suffix, so two started in the same second
    # sort by chance: the flow's own run comes first, the rest by start.
    try:
        flow_run = json.loads((root / "autopilot.json").read_text()).get("runner_run")
    except (OSError, ValueError):
        flow_run = None
    receipts.sort(key=lambda r: (r.get("run_id") != flow_run, int(r.get("started_at") or 0)))
    main, *later = receipts
    for extra in later:
        main["attempts"] = [*(main.get("attempts") or []), *(extra.get("attempts") or [])]
        main["current"] = extra.get("current")
    return main


def _one_receipt(root: Path, path: Path) -> dict[str, Any] | None:
    raw = _read_capped(root, str(path.relative_to(root)), RECEIPT_CAP + 1)
    if raw is None or len(raw) > RECEIPT_CAP:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


_META_LOCK = threading.Lock()


def _write_meta(root: Path, meta: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "autopilot.json.tmp"
    tmp.write_text(json.dumps(meta, indent=2) + "\n")
    tmp.replace(root / "autopilot.json")


def _update(root: Path, **fields: Any) -> None:
    with _META_LOCK:
        meta = json.loads((root / "autopilot.json").read_text())
        if meta.get("state") == "cancelled":
            # a thread still finishing a cancelled run must not revive it
            fields.pop("state", None)
            fields.pop("stage", None)
        _apply(meta, fields)
        _write_meta(root, meta)


def _apply(meta: dict[str, Any], fields: dict[str, Any]) -> None:
    """Update meta, keeping when each delivery stage began and when the pull
    request opened and merged, for the run's step list."""
    now = _now()
    events = list(meta.get("stages") or [])
    if fields.get("stage") and fields["stage"] != meta.get("stage"):
        events.append({"stage": fields["stage"], "at": now})
    if fields.get("pr") and not meta.get("pr"):
        events.append({"stage": "pr", "at": now})
    if fields.get("state") == "merged" and meta.get("state") != "merged":
        events.append({"stage": "merged", "at": now})
    meta.update(fields)
    if events:
        meta["stages"] = events
