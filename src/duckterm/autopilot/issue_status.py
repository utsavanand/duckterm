"""What a run says on the issue it works on: that it started, that it waits
for an approval, that it opened or merged a pull request, and how it ended.

Posted by the DuckTerm server (issue-flow spec §1), never by a flow step, as
the owner, on an issue repository that may be public. So comments carry no
error text (it can name paths on this Mac) and no gate reasons (they name
changed files, path rules and the code repository), and they name the pull
request only when the issues live in the code repository. Model-written text goes
out only where it is the point, triage's questions and its reason for
declining, and only when the issues live in the code repository itself, so
it can't carry private code into a separate, more public one. Even then it
sits in a code block, where links, images and @mentions don't render.
Approvals are never taken from comments, and these say so where they ask.
"""

import re
from typing import Any

QUESTIONS_CHARS = 3000
REASON_CHARS = 500
FOOTER = "\n\n<sub>DuckTerm autopilot · run `{id}`</sub>"


def message(meta: dict[str, Any], kind: str, detail: str = "") -> str | None:
    """The comment for `kind`, or None when this kind says nothing."""
    pr = meta.get("pr") or {}
    own = (meta.get("issue_repo") or meta.get("repo")) == meta.get("repo")
    ref = (
        f"pull request {meta.get('repo')}#{pr.get('number')}" if pr and own else "the pull request"
    )
    texts = {
        "started": (
            "Autopilot started working on this issue: it writes a spec, builds and tests "
            "the fix, and opens a pull request."
        ),
        "spec-gate": (
            "The fix spec needs the owner's approval before any code is written. "
            "Approvals are given in DuckTerm, not in comments."
        ),
        "merge-gate": (
            f"{ref[0].upper()}{ref[1:]} "
            + ("passed CI and " if meta.get("ci") == "pass" else "")
            + "waits for the owner's approval to merge. "
            "Approvals are given in DuckTerm, not in comments."
        ),
        "pr": f"Opened {ref}.",
        "merged": f"Merged {ref}.",
        "merged-elsewhere": f"{ref[0].upper()}{ref[1:]} was merged on GitHub.",
        "ready": f"{ref[0].upper()}{ref[1:]} passed CI and is ready for the owner to merge.",
        "handed": f"{ref[0].upper()}{ref[1:]} passed CI and was handed over for merging.",
        "needs_info": (
            "This issue needs more information before a fix can be written"
            + (":\n\n" + _quoted(detail, QUESTIONS_CHARS) if own and detail.strip() else ".")
            + "\n\nA maintainer can label the issue again once it is answered."
        ),
        "declined": "Autopilot will not work on this issue"
        + (":\n\n" + _quoted(detail, REASON_CHARS) if own and detail.strip() else "."),
        "failed": "The run ended without a fix. The owner can see why in DuckTerm.",
        "rejected": "The owner rejected the spec, so the run ended without a fix.",
        "ended": f"The owner did not merge {ref}; it stays open.",
        "cancelled": "The run was cancelled" + (f" ({detail})" if detail else "") + ".",
    }
    text = texts.get(kind)
    return text + FOOTER.format(id=meta.get("id")) if text else None


def _quoted(text: str, cap: int) -> str:
    """text, cut to cap, in a fenced code block it can't close."""
    text = text[:cap].strip()
    fence = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"
