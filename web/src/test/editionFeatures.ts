// Mirrors the backend's edition descriptions (src/duckterm/editions.py); tests
// state the features they rely on rather than assuming Full.
export const CORE_ONLY = ["folders", "workstreams", "harnesses", "terminal", "shell", "messages", "forks", "session_status",
  "inbox", "checkpoints", "summaries", "context", "handoff", "artifacts", "overview"];
export const CODE = [...CORE_ONLY, "explorer", "file_editing", "git_changes", "folder_chat", "connectors", "pr_review", "rule_suggestions",
  "home", "multiple_shells", "floating_agents", "browser_pane", "ask_intents", "oracle_messages", "review_v2",
  "skill_kits", "background_rule_suggestions", "autopilot", "idle_stopping", "ducky_remote", "paid_plans"];
export const LITE = [...CODE];
export const FULL = [...CODE, "oracle", "remote_workspaces", "fleet_monitor", "support", "standing_orders"];
// Development flags (editions.DEVELOPMENT): off in every edition until an
// instance's flags.json turns them on. None since 0.4.247.
export const DEVELOPMENT: string[] = ["delegation"];
// Release switches (release_features.FLAGS): on unless feature-flags.json sets
// one false.
export const RELEASE_SWITCHES = ["cross_computer_collaboration", "skill_kits", "harness_management", "byok", "byoc", "backup", "send_report"];
