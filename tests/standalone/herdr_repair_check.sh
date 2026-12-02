#!/usr/bin/env bash
# Isolated live proof of Herdr identity recovery and legacy retirement (#42).
#
# Runs a real Herdr 0.9.5 server on a private unique socket with a temporary
# HOME/XDG state (never HERDR_HOME), proves the plugin registry is empty
# before any write, then verifies through the real `devxkit herdr cockpit`
# CLI that:
#   - the #41 evidence state (a family workspace missing its family token
#     while its observer pane still carries the native observer token) makes
#     `cleanup` refuse fail-closed with the repair hint;
#   - `cockpit repair` (dry-run first, then --apply) re-attaches the token
#     only after independent Git-family plus observer-token plus
#     label-consistency proof, and never touches a purely human workspace;
#   - after repair, the same cleanup dry-run verifies (would_close) and an
#     observe sync reuses the one canonical workspace without duplicates;
#   - a provably completed legacy `DXK observe` workspace is retired by
#     `cockpit retire` (dry-run first, then --apply) while an unknown-token
#     legacy workspace stays HOLD, never a deletion target.
# Nothing outside the private mktemp directory is read or written; the
# default Herdr configuration and any live named sessions are never contacted.
#
# Usage: tests/standalone/herdr_repair_check.sh [REPO_ROOT]
# REPO_ROOT defaults to this checkout; devxkit runs via `uv run --locked`.

set -euo pipefail

ROOT="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
command -v herdr >/dev/null || { echo "herdr is not on PATH" >&2; exit 2; }
command -v git >/dev/null || { echo "git is not on PATH" >&2; exit 2; }
command -v uv >/dev/null || { echo "uv is not on PATH" >&2; exit 2; }

ISO="$(mktemp -d /tmp/herdr-repair.XXXXXX)" || exit 2
mkdir -p "$ISO/home" "$ISO/cfg" "$ISO/data" "$ISO/state" "$ISO/run" "$ISO/fixtures"
: > "$ISO/home/.zshrc"

DEVX="uv run --locked -q --project $ROOT python -m devxkit.main"
REAL_UV_CACHE="${UV_CACHE_DIR:-$HOME/.cache/uv}"
ENVV=(HOME="$ISO/home" XDG_CONFIG_HOME="$ISO/cfg" XDG_DATA_HOME="$ISO/data"
      XDG_STATE_HOME="$ISO/state" HERDR_SOCKET_PATH="$ISO/run/herdr.sock"
      UV_CACHE_DIR="$REAL_UV_CACHE" UV_PROJECT_ENVIRONMENT="$ROOT/.venv")

cleanup() {
  env "${ENVV[@]}" herdr server stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; echo "isolated state kept at: $ISO" >&2; exit 1; }

# ---------------------------------------------------------------- fixtures
SID_A="0198a1b2-c3d4-7e5f-8a9b-000000000101"
KEY_A="aaaaaaaaaaaaaaaa"
KEY_B="bbbbbbbbbbbbbbbb"
KEY_C="cccccccccccccccc"

gitq() { git -c user.name=t -c user.email=a@b.c "$@"; }

REPO="$ISO/fixtures/example-api"
gitq init -b main "$REPO"
gitq -C "$REPO" commit --allow-empty -m c1
gitq -C "$REPO" worktree add "$ISO/fixtures/example-api-wt42" -b feat/42

CODEX_HOME="$ISO/fixtures/codex-home"
mkdir -p "$CODEX_HOME/sessions/2026/12/02"
cat > "$CODEX_HOME/sessions/2026/12/02/rollout-2026-12-02T19-00-01-$SID_A.jsonl" <<EOF
{"type": "session_meta", "payload": {"id": "$SID_A", "cwd": "$ISO/fixtures/example-api-wt42", "timestamp": "2026-12-02T19:00:00Z"}}
{"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "fixture done"}]}}
EOF

COMMON="$(git -C "$ISO/fixtures/example-api-wt42" rev-parse --path-format=absolute --git-common-dir)"
COMMON_REAL="$(cd "$(dirname "$COMMON")" && pwd -P)/$(basename "$COMMON")"
FAMID="$(printf '%s' "$COMMON_REAL" | sha256sum | cut -c1-8)"
FAMLABEL="DXK repo example-api $FAMID"

# ------------------------------------------------- isolation and empty proof
[ -z "${HERDR_HOME:-}" ] || fail "HERDR_HOME must not be part of the isolation"
env "${ENVV[@]}" herdr plugin list --json > "$ISO/plugins-before.json"
python3 - "$ISO/plugins-before.json" <<'EOF' || fail "plugin registry is not empty"
import json, sys
plugins = json.load(open(sys.argv[1]))["result"]["plugins"]
sys.exit(0 if plugins == [] else 1)
EOF

# ------------------------------------------------------------------- server
setsid env "${ENVV[@]}" herdr server > "$ISO/server.log" 2>&1 < /dev/null &
for _ in $(seq 1 40); do
  env "${ENVV[@]}" herdr status server > "$ISO/status.json" 2>&1 || true
  grep -q "status: running" "$ISO/status.json" && break
  sleep 0.25
done
grep -q "status: running" "$ISO/status.json" || fail "isolated herdr server did not start"

jsonval() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['result'][sys.argv[2]][sys.argv[3]])" "$1" "$2" "$3"; }

# --------------------------- the #41 evidence state: tokenless family space
# A family workspace whose label and panes are right but whose native family
# token is missing (the state an owned-observer cleanup refused on).
env "${ENVV[@]}" herdr workspace create --cwd "$ISO/fixtures/example-api-wt42" \
  --label "$FAMLABEL" --no-focus > "$ISO/ws-create.json"
WID="$(jsonval "$ISO/ws-create.json" workspace workspace_id)"
TAB1="$(jsonval "$ISO/ws-create.json" tab tab_id)"
PANE1="$(jsonval "$ISO/ws-create.json" root_pane pane_id)"
env "${ENVV[@]}" herdr tab rename "$TAB1" "codex ${KEY_A:0:6}" >/dev/null
env "${ENVV[@]}" herdr pane report-metadata "$PANE1" --source devxkit \
  --token "devxkit_observer=$KEY_A" >/dev/null

# cleanup must refuse fail-closed and point at repair
set +e
env "${ENVV[@]}" $DEVX herdr cockpit cleanup --pane "$PANE1" --verified-complete \
  > "$ISO/cleanup-refused.out" 2>&1
RC=$?
set -e
[ "$RC" -eq 3 ] || fail "tokenless-workspace cleanup should refuse with exit 3 (got $RC)"
grep -q "not token-verified" "$ISO/cleanup-refused.out" || fail "cleanup refusal reason missing"
grep -q "cockpit repair" "$ISO/cleanup-refused.out" || fail "cleanup refusal does not point at repair"

# --------------------------------------------------------------- repair
env "${ENVV[@]}" $DEVX herdr cockpit repair --workspace "$WID" > "$ISO/repair-dry.out" 2>&1
grep -q "Action: would_repair" "$ISO/repair-dry.out" || fail "repair dry-run did not verify"
env "${ENVV[@]}" herdr workspace list > "$ISO/ws-before-apply.json"
python3 - "$ISO/ws-before-apply.json" "$WID" <<'EOF' || fail "dry-run must not attach the token"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
target = next(w for w in ws if w["workspace_id"] == sys.argv[2])
assert not (target.get("tokens") or {}).get("devxkit_family"), target
EOF

env "${ENVV[@]}" $DEVX herdr cockpit repair --workspace "$WID" --apply \
  > "$ISO/repair-apply.out" 2>&1
grep -q "Action: repaired" "$ISO/repair-apply.out" || fail "repair apply failed"
env "${ENVV[@]}" herdr workspace list > "$ISO/ws-after-apply.json"
python3 - "$ISO/ws-after-apply.json" "$WID" "$FAMID" <<'EOF' || fail "family token was not re-attached"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
target = next(w for w in ws if w["workspace_id"] == sys.argv[2])
assert (target.get("tokens") or {}).get("devxkit_family") == sys.argv[3], target
EOF

# an observe sync must reuse the repaired canonical workspace, not duplicate it
env "${ENVV[@]}" $DEVX herdr cockpit observe --agent codex --agent-session "$SID_A" \
  --cwd "$ISO/fixtures/example-api-wt42" --issue 42 --codex-home "$CODEX_HOME" \
  --lines 5 --timeout 60 > "$ISO/observe.out" 2>&1 || true
grep -q "created:\|synced:\|reused:" "$ISO/observe.out" || fail "observe did not bind after repair"
env "${ENVV[@]}" herdr workspace list > "$ISO/ws-final.json"
python3 - "$ISO/ws-final.json" <<'EOF' || fail "repair duplicated the family space"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
family = [w for w in ws if (w.get("tokens") or {}).get("devxkit_family")]
assert len(family) == 1, ws
EOF

# the same cleanup dry-run now verifies end to end (the workspace now holds the
# observe tab besides the original observer tab, so closing one tab is safe)
env "${ENVV[@]}" $DEVX herdr cockpit cleanup --pane "$PANE1" --verified-complete \
  > "$ISO/cleanup-ok.out" 2>&1
grep -q "Action: would_close" "$ISO/cleanup-ok.out" || fail "verified cleanup dry-run failed after repair"

# ------------------------------------------- a human workspace never repairs
env "${ENVV[@]}" herdr workspace create --cwd "$ISO/fixtures/example-api-wt42" \
  --label "Human space" --no-focus > "$ISO/human-create.json"
HUMAN="$(jsonval "$ISO/human-create.json" workspace workspace_id)"
set +e
env "${ENVV[@]}" $DEVX herdr cockpit repair --workspace "$HUMAN" --apply \
  > "$ISO/repair-human.out" 2>&1
RC=$?
set -e
[ "$RC" -eq 3 ] || fail "human workspace repair must refuse with exit 3 (got $RC)"
grep -q "purely human workspace" "$ISO/repair-human.out" || fail "human refusal reason missing"

# ------------------------------------------------- legacy observer retirement
env "${ENVV[@]}" herdr workspace create --cwd "$ISO/fixtures/example-api-wt42" \
  --label "DXK observe codex $KEY_B" --no-focus > "$ISO/legacy-create.json"
LWID="$(jsonval "$ISO/legacy-create.json" workspace workspace_id)"
LTAB="$(jsonval "$ISO/legacy-create.json" tab tab_id)"
LPANE="$(jsonval "$ISO/legacy-create.json" root_pane pane_id)"
env "${ENVV[@]}" herdr pane report-metadata "$LPANE" --source devxkit \
  --token "devxkit_observer=$KEY_B" >/dev/null

set +e
env "${ENVV[@]}" $DEVX herdr cockpit retire --legacy-workspace "$LWID" \
  > "$ISO/retire-unauth.out" 2>&1
RC=$?
set -e
[ "$RC" -eq 3 ] || fail "retire without --verified-complete must refuse (got $RC)"
grep -q "verified-complete" "$ISO/retire-unauth.out" || fail "authorization refusal missing"

env "${ENVV[@]}" $DEVX herdr cockpit retire --legacy-workspace "$LWID" --verified-complete \
  > "$ISO/retire-dry.out" 2>&1
grep -q "Action: would_retire" "$ISO/retire-dry.out" || fail "retire dry-run did not verify"
env "${ENVV[@]}" herdr tab list --workspace "$LWID" > "$ISO/legacy-tabs.json"

env "${ENVV[@]}" $DEVX herdr cockpit retire --legacy-workspace "$LWID" --verified-complete \
  --apply > "$ISO/retire-apply.out" 2>&1
grep -q "Action: retired" "$ISO/retire-apply.out" || fail "retire apply failed"
# closing the only tab must retire the whole observer-only workspace
env "${ENVV[@]}" herdr workspace list > "$ISO/ws-post-retire.json"
python3 - "$ISO/ws-post-retire.json" "$LWID" <<'EOF' || fail "legacy workspace survived retirement"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
assert not any(w["workspace_id"] == sys.argv[2] for w in ws), ws
EOF

# ----------------------------------- unknown-token legacy stays HOLD, untouched
env "${ENVV[@]}" herdr workspace create --cwd "$ISO/fixtures/example-api-wt42" \
  --label "DXK observe codex $KEY_C" --no-focus > "$ISO/unknown-create.json"
UWID="$(jsonval "$ISO/unknown-create.json" workspace workspace_id)"
set +e
env "${ENVV[@]}" $DEVX herdr cockpit retire --legacy-workspace "$UWID" --verified-complete \
  --apply > "$ISO/retire-unknown.out" 2>&1
RC=$?
set -e
[ "$RC" -eq 3 ] || fail "unknown-ownership retire must HOLD with exit 3 (got $RC)"
grep -q "HOLD" "$ISO/retire-unknown.out" || fail "unknown-ownership HOLD reason missing"
env "${ENVV[@]}" herdr tab list --workspace "$UWID" > "$ISO/unknown-after.json"
python3 - "$ISO/unknown-after.json" <<'EOF' || fail "HOLD target must keep its tab"
import json, sys
tabs = json.load(open(sys.argv[1]))["result"]["tabs"]
assert len(tabs) == 1, tabs
EOF

echo "OK: isolated Herdr identity recovery and legacy retirement verified"
echo "isolated state kept at: $ISO"
