// Mirrors the backend's edition descriptions (src/duckterm/editions.py); tests
// state the features they rely on rather than assuming Full.
export const CORE_ONLY = ["folders", "workstreams", "harnesses", "terminal", "shell", "messages", "forks", "session_status",
  "inbox", "checkpoints", "summaries", "context", "handoff", "artifacts", "overview"];
export const CODE = [...CORE_ONLY, "explorer", "file_editing", "git_changes", "folder_chat", "connectors", "pr_review", "rule_suggestions"];
export const LITE = [...CODE];
export const FULL = [...CODE, "oracle", "remote_workspaces"];
// Development flags (editions.DEVELOPMENT): off in every edition until an
// instance's flags.json turns them on.
export const DEVELOPMENT = ["skill_kits", "home", "background_rule_suggestions", "autopilot", "oracle_messages", "fleet_monitor", "support", "ask_intents", "idle_stopping", "review_v2", "ducky_remote", "multiple_shells", "floating_agents", "paid_plans", "browser_pane", "standing_orders", "running_memory"];
