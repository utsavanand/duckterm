# TODO

- AGENTS.md refinement: moved retirement into the rule editor and optional metadata behind Details. Keep scope guidance under About scope; if global/session scopes become available, extend that control instead of adding another explanatory panel.
- **Project-level setup memory (parked until projects exist).** Owner,
  2026-11-29: a repo's own setup, deploy commands, ADRs and wikis are the repo
  author's job, and DuckTerm's AGENTS.md must not carry any one repo's deploy
  commands. Running memory keeps how *this agent* builds, tests and deploys.
  When the project entity lands, revisit whether per-project setup (deploy,
  test database, hosts) should live with the project and feed every agent in it.

- Appearance: removed the misleading live sample. Review colors in the actual terminal through folder defaults and session overrides; keep text sizes separate. Any future sample must exercise program-selected indexed and RGB colors.

- **Re-home approvals.** The right-panel approvals box is removed (2026-09-20)
  — as a sticky expandable card it overlapped the panel content, and the user's
  real workflow is answering in the session's terminal anyway. Ideas for a
  better home when it comes back:
  - a banner strip at the top of the SELECTED session's terminal pane (the
    approval belongs to the session you're looking at);
  - browser/desktop notification with Approve/Deny actions;
  - a dedicated "needs you" filter in the left panel instead of a box.
  Backend is untouched (registry, decide endpoints, zombie expiry, the
  Approve/Deny e2e via API) — this is a UI-placement question only.

- Header cleanup: voice installation help now lives in Settings → Voice; an empty pin strip stays hidden and pinning remains available in Messages.

- Workspace sidebar: secondary actions now live in the workspace More menu; keep future infrequent actions there rather than restoring an always-visible toolbar.

- Compact workspace sidebar: preview a quiet persistent terminal-theme indicator separately; Appearance remains available in the actions menu. Preserve the approved one-row layout.
