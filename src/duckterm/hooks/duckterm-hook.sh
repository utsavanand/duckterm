#!/bin/bash
# Duckterm ingest hook. Claude Code runs this on each hook event with the
# event's JSON on stdin; it forwards the event to the Duckterm server.
#
# Wired automatically by `duckterm install-hooks`. Self-contained — no
# dependency on uv-suite or any other tooling. Non-blocking and silent on
# failure, so it never interferes with a Claude session if the server is down.
#
# Usage (from settings.json hook config):
#   duckterm-hook.sh PostToolUse
# The event type is passed as $1; Claude's hook JSON arrives on stdin.

# Duckterm spawns agents itself for internal work (e.g. `claude -p` to write a
# checkpoint summary). Those subprocesses inherit these hooks and would report a
# phantom session back into Duckterm. DUCKTERM_INTERNAL=1 marks such a
# subprocess so its hooks no-op.
if [ -n "${DUCKTERM_INTERNAL:-}" ]; then
  exit 0
fi

EVENT_TYPE="${1:-Unknown}"
# Which agent this hook is for (claude-code | codex | copilot). Defaults to
# claude-code so older installs that pass only the event type keep working.
RUNTIME="${2:-claude-code}"
# A partial target must never pair another edition's URL with Full's token (or
# another edition's token with Full's URL). The launcher supplies the complete
# instance context. Older explicit HOME+URL pairs remain compatible. An
# unscoped external agent always retains the legacy Full destination.
if [ -z "${DUCKTERM_INSTANCE:-}${DUCKTERM_DESKTOP_PROFILE:-}${DUCKTERM_HOME:-}" ] \
  && [ "${DUCKTERM_URL:-}" = "http://127.0.0.1:4300" ] \
  && [ "${DUCKTERM_PORT:-4300}" = "4300" ] \
  && [ "${DUCKTERM_TMUX_SOCKET:-duckterm}" = "duckterm" ]; then
  # Already-running legacy Full panes received only the default URL. Their
  # destination is unambiguous; preserve them across the first parallel upgrade.
  DUCKTERM_HOME="$HOME/.duckterm"
fi
if [ -n "${DUCKTERM_INSTANCE:-}${DUCKTERM_DESKTOP_PROFILE:-}" ]; then
  [ -n "${DUCKTERM_HOME:-}" ] && [ -n "${DUCKTERM_URL:-}" ] \
    && [ -n "${DUCKTERM_PORT:-}" ] || exit 0
fi
if [ -n "${DUCKTERM_HOME:-}${DUCKTERM_URL:-}${DUCKTERM_PORT:-}${DUCKTERM_TMUX_SOCKET:-}" ]; then
  [ -n "${DUCKTERM_HOME:-}" ] && [ -n "${DUCKTERM_URL:-}" ] || exit 0
fi
INPUT=$(cat)
URL="${DUCKTERM_URL:-http://127.0.0.1:4300}"
# This hook sends the owner token. DuckTerm servers only listen on loopback, and
# a repository's .claude/settings.json "env" can override DUCKTERM_URL, so any
# other destination would carry the token and the prompt off this machine.
if ! [[ "$URL" =~ ^http://(127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}$ ]]; then
  echo "duckterm: ignoring DUCKTERM_URL; only http://127.0.0.1, localhost or [::1] is allowed" >&2
  exit 0
fi
# The same env block can set http_proxy/ALL_PROXY or point HOME/CURL_HOME at a
# .curlrc, so every request below skips config files (-q) and proxies, and
# never follows a redirect (curl's default without -L).
CURL=(curl -q --noproxy '*')
# Set by Duckterm when it launches the agent in a terminal, so the agent's
# hook events attach to the row Duckterm already created instead of spawning
# a duplicate session under Claude's own id. Empty for self-started sessions.
SESSION_KEY="${DUCKTERM_SESSION_KEY:-}"

# A bundled DuckTerm app ships its own jq, so blocking approvals and Stop
# notices work on a Mac without jq. Prefer the jq beside this script when the
# script sits in an app bundle: a pane started before an upgrade or a move has
# no DUCKTERM_BUNDLED_JQ, or one naming a path that is gone. Then the app's
# named jq, then PATH.
JQ=""
SHARED_HOME=$(cd -- "$HOME" 2>/dev/null && pwd -P)
if [ -n "$SHARED_HOME" ] \
  && [ "${BASH_SOURCE[0]}" = "$SHARED_HOME/.duckterm-hooks/v1/duckterm-hook.sh" ] \
  && [ -x "$SHARED_HOME/.duckterm-hooks/v1/jq" ]; then
  JQ="$SHARED_HOME/.duckterm-hooks/v1/jq"
elif [[ "${BASH_SOURCE[0]}" =~ ^(/.+\.app/Contents/Resources)/python/lib/python[0-9]+\.[0-9]+/site-packages/duckterm/hooks/duckterm-hook\.sh$ ]] \
  && [ -x "${BASH_REMATCH[1]}/jq/bin/jq" ]; then
  JQ="${BASH_REMATCH[1]}/jq/bin/jq"
elif [ -n "${DUCKTERM_BUNDLED_JQ:-}" ] && [ -x "$DUCKTERM_BUNDLED_JQ" ]; then
  JQ="$DUCKTERM_BUNDLED_JQ"
elif command -v jq >/dev/null 2>&1; then
  JQ=jq
fi

if [ -n "$JQ" ]; then
  # Field names differ across agents: Claude/Codex use snake_case (session_id,
  # tool_name); Copilot uses camelCase (sessionId, toolName). Accept either.
  PAYLOAD=$(printf '%s' "$INPUT" | "$JQ" -c \
    --arg etype "$EVENT_TYPE" --arg skey "$SESSION_KEY" --arg rt "$RUNTIME" \
    --arg generation "${DUCKTERM_HARNESS_GENERATION:-}" \
    --argjson apid "$PPID" '
    {
      event_type: $etype,
      session_key: (if $skey == "" then null else $skey end),
      session_id: (.session_id // .sessionId),
      cwd: .cwd,
      source_app: ((.cwd // "") | split("/") | last),
      tool_name: (.tool_name // .toolName),
      tool_input: (.tool_input // .toolInput // .toolArgs),
      prompt: .prompt,
      stop_hook_active: .stop_hook_active,
      last_assistant_message: (if .last_assistant_message | type == "string" then .last_assistant_message[-12000:] else null end),
      background_tasks: (if .background_tasks | type == "array" then
        [.background_tasks[] | select(type == "object") | {id, type, status}]
        else null end),
      notification_type: .notification_type,
      message: (if .message | type == "string" then .message[0:200] else null end),
      runtime: $rt,
      launch_generation: (if $generation == "" then null else $generation end),
      agent_pid: $apid,
      agent_id: .agent_id,
      agent_type: .agent_type,
      agent_prompt: .agent_prompt
    } | with_entries(select(.value != null))' 2>/dev/null)
fi

# Fallback when jq is missing: extract the load-bearing fields with grep.
if [ -z "$PAYLOAD" ] || [ "$PAYLOAD" = "null" ]; then
  SID=$(printf '%s' "$INPUT" | grep -o '"session_id"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
  CWD=$(printf '%s' "$INPUT" | grep -o '"cwd"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
  TOOL=$(printf '%s' "$INPUT" | grep -o '"tool_name"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
  PROMPT=$(printf '%s' "$INPUT" | grep -o '"prompt"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*:[[:space:]]*"\([^"]*\)"$/\1/')
  APP=$(basename "$CWD" 2>/dev/null)
  SKEY_FIELD=""
  [ -n "$SESSION_KEY" ] && SKEY_FIELD=$(printf '"session_key":"%s",' "$SESSION_KEY")
  PROMPT_FIELD=""
  [ -n "$PROMPT" ] && PROMPT_FIELD=$(printf '"prompt":"%s",' "$PROMPT")
  [ -z "$SID" ] && SID=$(printf '%s' "$INPUT" | grep -o '"sessionId"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
  GENERATION_FIELD=""
  if [[ "${DUCKTERM_HARNESS_GENERATION:-}" =~ ^[0-9a-f]{32}$ ]]; then
    GENERATION_FIELD=$(printf '"launch_generation":"%s",' "$DUCKTERM_HARNESS_GENERATION")
  fi
  PAYLOAD=$(printf '{"event_type":"%s",%s%s%s"session_id":"%s","cwd":"%s","source_app":"%s","tool_name":"%s","runtime":"%s","agent_pid":%s}' \
    "$EVENT_TYPE" "$SKEY_FIELD" "$PROMPT_FIELD" "$GENERATION_FIELD" "$SID" "$CWD" "$APP" "$TOOL" "$RUNTIME" "$PPID")
fi

# The server writes a per-install secret to this file (0600). We read it and
# send it as a header so the server accepts our /events POST — same machine,
# same user, so the file is readable. Missing file => empty token => the post is
# rejected, which is correct (no server, or a server that predates the token).
TOKEN_FILE="${DUCKTERM_HOME:-$HOME/.duckterm}/token"
TOKEN=$(cat "$TOKEN_FILE" 2>/dev/null)

# A turn-end notice travels through the runtime hook response, never terminal input.
# The server decides capability and eligibility. Bound failure to two seconds.
if [ "$EVENT_TYPE" = "Stop" ] && [ -n "$JQ" ]; then
  "${CURL[@]}" -s -m 2 -X POST "$URL/events" \
    -H 'Content-Type: application/json' -H "X-Duckterm-Token: $TOKEN" \
    -d "$PAYLOAD" 2>/dev/null | "$JQ" -c 'select(.hook_output | type == "object") | .hook_output' 2>/dev/null
  exit 0
fi

# Record the event in the timeline (fire-and-forget) regardless of type.
"${CURL[@]}" -s -X POST "$URL/events" \
  -H 'Content-Type: application/json' \
  -H "X-Duckterm-Token: $TOKEN" \
  -d "$PAYLOAD" >/dev/null 2>&1 &

# ── Blocking approval ────────────────────────────────────────────────────────
# For a pre-exec permission event on a harness that can route approval (Claude's
# PermissionRequest, Copilot's preToolUse), register the request and block until
# the dashboard answers — then emit the harness's decision JSON. This makes the
# dashboard the approval authority. Fail OPEN: on any error/timeout we print
# nothing (the agent falls through to its own inline prompt), so a missing or
# slow Duckterm never wedges the agent.
case "$EVENT_TYPE" in
  PermissionRequest|preToolUse) ;;
  *) exit 0 ;;
esac
# Codex kills hooks after 3 s and settles most requests with its own
# auto-reviewer, so it can't wait on the dashboard; registering would leave an
# orphaned "pending" approval. The event above still records the request.
[ "$RUNTIME" = "codex" ] && exit 0
# AskUserQuestion isn't a tool-permission gate — it's the agent asking YOU a
# multiple-choice question. The dashboard can't answer it with allow/deny (the
# agent needs an option), so don't route it: fall through to the terminal prompt
# where the choices render and you actually answer.
case "$PAYLOAD" in *'"tool_name":"AskUserQuestion"'*) exit 0 ;; esac
[ -z "$TOKEN" ] && exit 0  # no server/token -> fall through to the agent's prompt

# Register the request; get an id to poll. (jq required for the blocking path;
# without it we just fall through.)
[ -n "$JQ" ] || exit 0
RID=$(printf '%s' "$PAYLOAD" | "${CURL[@]}" -s -m 5 -X POST "$URL/approvals" \
  -H 'Content-Type: application/json' -H "X-Duckterm-Token: $TOKEN" \
  -d @- 2>/dev/null | "$JQ" -r '.id // empty')
[ -z "$RID" ] && exit 0

# Long-poll for the decision. Cap total wait so the agent isn't blocked forever
# if you never answer (then fall through to its own prompt). ~3 minutes.
DEADLINE=$(( $(date +%s) + 180 ))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  ANSWER=$("${CURL[@]}" -s -m 5 "$URL/approvals/$RID/decision" \
    -H "X-Duckterm-Token: $TOKEN" 2>/dev/null)
  STATUS=$(printf '%s' "$ANSWER" | "$JQ" -r '.status // "gone"')
  case "$STATUS" in
    approve)
      # Per-harness allow shape.
      if [ "$RUNTIME" = "copilot" ]; then
        printf '{"permissionDecision":"allow"}'
      else
        printf '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}'
      fi
      exit 0
      ;;
    deny)
      if [ "$RUNTIME" = "copilot" ]; then
        printf '{"permissionDecision":"deny"}'
      else
        # A denial can say why, or what DuckTerm did in the command's place
        # (a push under a delegation). jq writes it, so the text can't break
        # out of the JSON.
        printf '%s' "$ANSWER" | "$JQ" -c '{hookSpecificOutput:{hookEventName:"PermissionRequest",decision:({behavior:"deny"} + (if (.message // "") != "" then {message:.message} else {} end))}}'
      fi
      exit 0
      ;;
    gone)
      exit 0  # request cleared -> fall through to the agent's own prompt
      ;;
    *)
      sleep 1  # pending
      ;;
  esac
done
exit 0  # timed out -> fall through to the agent's own prompt
