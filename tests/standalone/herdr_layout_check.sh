#!/usr/bin/env bash
# Isolated live proof of the native Herdr repository-family layout (issue #26).
#
# Runs a real Herdr 0.9.5 server on a private unique socket with a temporary
# HOME/XDG_CONFIG_HOME/XDG_DATA_HOME/XDG_STATE_HOME (never HERDR_HOME), proves
# the plugin registry is empty before any write, then verifies through the real
# `devxkit herdr cockpit observe` CLI that:
#   - linked and detached worktrees of one repository share ONE family workspace
#     with one tab per session and the exact worktree as each pane cwd;
#   - a second local repository with the same basename stays a separate space;
#   - creations never steal focus, a busy pane is reused untouched, tab labels
#     are short and deterministic, output is redacted, and closing one tab ends
#     only that observer; after a server restart the same spaces are reused
#     without duplicates.
# Nothing outside the private mktemp directory is read or written; the default
# Herdr configuration and any live named sessions are never contacted.
#
# Usage: tests/standalone/herdr_layout_check.sh [REPO_ROOT]
# REPO_ROOT defaults to this checkout; devxkit runs via `uv run --locked`.

set -euo pipefail

ROOT="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
command -v herdr >/dev/null || { echo "herdr is not on PATH" >&2; exit 2; }
command -v git >/dev/null || { echo "git is not on PATH" >&2; exit 2; }
command -v uv >/dev/null || { echo "uv is not on PATH" >&2; exit 2; }

ISO="$(mktemp -d /tmp/herdr-layout.XXXXXX)" || exit 2
mkdir -p "$ISO/home" "$ISO/cfg" "$ISO/data" "$ISO/state" "$ISO/run" "$ISO/fixtures"
: > "$ISO/home/.zshrc"   # empty zshrc: the first-run wizard must not eat commands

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
SID_B="0199f3e4-c3d4-7e5f-8a9b-000000000202"
CSID="11111111-2222-3333-4444-555555555555"
FAKE_SECRET="sk-FAKE-a1b2c3d4e5f6"

gitq() { git -c user.name=t -c user.email=a@b.c "$@"; }

REPO="$ISO/fixtures/example-api"
gitq init -b main "$REPO"
gitq -C "$REPO" commit --allow-empty -m c1
gitq -C "$REPO" worktree add "$ISO/fixtures/example-api-wt26" -b feat/26
gitq -C "$REPO" worktree add --detach "$ISO/fixtures/example-api-detached"
OTHER="$ISO/fixtures/two/example-api"
gitq init -b main "$OTHER"
gitq -C "$OTHER" commit --allow-empty -m c1

CODEX_HOME="$ISO/fixtures/codex-home"
mkdir -p "$CODEX_HOME/sessions/2026/11/29"
rollout() { # rollout SID CWD TEXT
  cat > "$CODEX_HOME/sessions/2026/11/29/rollout-2026-11-29T19-00-0$3-$1.jsonl" <<EOF
{"type": "session_meta", "payload": {"id": "$1", "cwd": "$2", "timestamp": "2026-11-29T19:00:00Z"}}
{"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "observer fixture $3 done; token $FAKE_SECRET must never appear"}]}}
EOF
}
rollout "$SID_A" "$ISO/fixtures/example-api-wt26" 1
rollout "$SID_B" "$ISO/fixtures/example-api-detached" 2

CLAUDE_HOME="$ISO/fixtures/claude-home"
CLAUDE_DIR="$CLAUDE_HOME/projects/$(printf '%s' "$OTHER" | tr -c 'A-Za-z0-9' '-')"
mkdir -p "$CLAUDE_DIR"
cat > "$CLAUDE_DIR/$CSID.jsonl" <<EOF
{"type": "user", "isSidechain": false, "cwd": "$OTHER", "sessionId": "$CSID", "message": {"role": "user", "content": "hello"}}
{"type": "assistant", "isSidechain": false, "cwd": "$OTHER", "sessionId": "$CSID", "message": {"role": "assistant", "model": "m", "content": [{"type": "text", "text": "claude fixture done; token $FAKE_SECRET must never appear"}]}}
EOF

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

# --------------------------------------------------------------- the syncs
observe() { # observe CWD SID [extra devxkit args...]
  local cwd="$1" sid="$2"; shift 2
  env "${ENVV[@]}" $DEVX herdr cockpit observe \
    --agent codex --agent-session "$sid" --cwd "$cwd" --issue 26 \
    --codex-home "$CODEX_HOME" --lines 5 --timeout 120 "$@" > "$ISO/observe-$sid.out" 2>&1
}

observe "$ISO/fixtures/example-api-wt26" "$SID_A"
observe "$ISO/fixtures/example-api-detached" "$SID_B"
env "${ENVV[@]}" $DEVX herdr cockpit observe \
  --agent claude --agent-session "$CSID" --cwd "$OTHER" \
  --claude-home "$CLAUDE_HOME" --lines 5 --timeout 120 > "$ISO/observe-claude.out" 2>&1

sleep 1
env "${ENVV[@]}" herdr workspace list > "$ISO/workspaces.json"
python3 - "$ISO" "$SID_A" "$SID_B" > "$ISO/family-wid.txt" <<'EOF' || fail "family grouping mismatch"
import json, re, sys
iso, sid_a, sid_b = sys.argv[1:4]
def family_of(sid):
    text = open(f"{iso}/observe-{sid}.out").read()
    match = re.search(r"family=example-api/([0-9a-f]+)", text)
    assert match, f"observe output for {sid} reports no family identity"
    return match.group(1)
claude = open(f"{iso}/observe-claude.out").read()
id_a, id_b = family_of(sid_a), family_of(sid_b)
match = re.search(r"family=example-api/([0-9a-f]+)", claude)
assert match, "claude observe output reports no family identity"
id_c = match.group(1)
assert id_a == id_b, "linked and detached worktrees must share ONE family identity"
assert id_a != id_c, "a separate local repository must be a separate family"
ws = json.load(open(f"{iso}/workspaces.json"))["result"]["workspaces"]
assert len(ws) == 2, f"expected one space per family (got {len(ws)})"
by_identity = {w["label"].split()[-1]: w for w in ws}
codex_ws, claude_ws = by_identity[id_a], by_identity[id_c]
assert codex_ws["tab_count"] == 2, "one tab per session in the shared family space"
assert claude_ws["tab_count"] == 1
assert all(w["label"].startswith("DXK repo example-api ") for w in ws)
print(codex_ws["workspace_id"])
EOF

FAMWID="$(cat "$ISO/family-wid.txt")"
env "${ENVV[@]}" herdr tab list --workspace "$FAMWID" > "$ISO/tabs-w1.json"
python3 - "$ISO" <<'EOF' || fail "tab labels are not short and deterministic"
import json, sys
iso = sys.argv[1]
tabs = json.load(open(f"{iso}/tabs-w1.json"))["result"]["tabs"]
labels = sorted(t["label"] for t in tabs)
assert len(tabs) == 2, "one tab per session"
assert all(l.startswith("DXK codex #26 ") for l in labels), labels
assert labels[0] != labels[1], "session prefixes distinguish tabs"
assert labels[0].split()[-2] != labels[1].split()[-2], labels
EOF

# panes sit at the exact worktrees, never at the family's canonical checkout
env "${ENVV[@]}" herdr pane list --workspace "$FAMWID" > "$ISO/panes-w1.json"
python3 - "$ISO" "$ISO/fixtures" <<'EOF' || fail "pane cwd is not the exact worktree"
import json, sys
iso, fixtures = sys.argv[1], sys.argv[2]
panes = json.load(open(f"{iso}/panes-w1.json"))["result"]["panes"]
cwds = sorted(p["cwd"] for p in panes)
expected = sorted([f"{fixtures}/example-api-wt26", f"{fixtures}/example-api-detached"])
assert cwds == expected, (cwds, expected)
EOF

# ---------------------------------------------------------- no-focus evidence
env "${ENVV[@]}" herdr workspace list > "$ISO/workspaces2.json"
python3 - "$ISO/workspaces2.json" <<'EOF' || fail "workspace creation stole focus"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
first, second = ws[0], ws[1]
assert first["focused"] is True and second["focused"] is False, ws
EOF

# ------------------------------------------------ busy panes are not overwritten
observe "$ISO/fixtures/example-api-wt26" "$SID_A"
grep -q "reused:" "$ISO/observe-$SID_A.out" || fail "busy observer pane was not reused"
grep -q "not verified" "$ISO/observe-$SID_A.out" || fail "busy reuse must stay unclaimed"

# redaction: the fake secret never reaches pane output
sleep 1
env "${ENVV[@]}" herdr pane read "$FAMWID:p1" --source recent-unwrapped --lines 40 \
  > "$ISO/pane-read.txt" 2>&1 || true
if grep -q "$FAKE_SECRET" "$ISO/pane-read.txt"; then
  fail "fake secret leaked into pane output"
fi
grep -q "observer fixture" "$ISO/pane-read.txt" \
  || fail "sanitized observer output is missing from the pane"

# --------------------------------------- independent ownership per tab/pane
env "${ENVV[@]}" herdr tab close "$FAMWID:t2" >/dev/null 2>&1
sleep 0.5
env "${ENVV[@]}" herdr pane list --workspace "$FAMWID" > "$ISO/panes-after.json"
python3 - "$ISO/panes-after.json" <<'EOF' || fail "closing one tab disturbed the other observer"
import json, sys
panes = json.load(open(sys.argv[1]))["result"]["panes"]
assert len(panes) == 1, panes  # only the closed tab's pane ended
EOF

# ------------------------------------------------ reuse after a server restart
env "${ENVV[@]}" herdr server stop >/dev/null 2>&1
sleep 0.5
setsid env "${ENVV[@]}" herdr server > "$ISO/server-restart.log" 2>&1 < /dev/null &
for _ in $(seq 1 40); do
  env "${ENVV[@]}" herdr status server > "$ISO/status2.json" 2>&1 || true
  grep -q "status: running" "$ISO/status2.json" && break
  sleep 0.25
done
grep -q "status: running" "$ISO/status2.json" || fail "isolated server did not restart"
env "${ENVV[@]}" herdr workspace list > "$ISO/workspaces3.json"
python3 - "$ISO/workspaces3.json" <<'EOF' || fail "restart did not restore the family spaces"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
assert len(ws) == 2, ws
assert all(w["label"].startswith("DXK ") for w in ws)
EOF
observe "$ISO/fixtures/example-api-wt26" "$SID_A" || true
grep -q "no verified observer token" "$ISO/observe-$SID_A.out" || fail "tokenless pane must remain untouched"
env "${ENVV[@]}" herdr tab list --workspace "$FAMWID" > "$ISO/tabs-after-restart.json"
python3 - "$ISO/tabs-after-restart.json" <<'EOF' || fail "restart duplicated an observer tab"
import json, sys
assert len(json.load(open(sys.argv[1]))["result"]["tabs"]) == 1
EOF
env "${ENVV[@]}" herdr workspace list > "$ISO/workspaces4.json"
python3 - "$ISO/workspaces4.json" <<'EOF' || fail "reuse after restart duplicated a space"
import json, sys
ws = json.load(open(sys.argv[1]))["result"]["workspaces"]
assert len(ws) == 2, ws
EOF

echo "OK: isolated Herdr 0.9.5 native repository-family layout verified"
echo "isolated state kept at: $ISO"
