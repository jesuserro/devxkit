#!/usr/bin/env bash
# Clean-HOME standalone validation of an installed DevXKit wheel (no WorkstationKit).
#
# Usage: build the wheel and install it into VDIR/venv, then run:
#   env -i bash clean_home_check.sh VDIR
#
# Safety: all state lives in a new private `mktemp -d VDIR/clean-home.XXXXXX`
# directory. Nothing outside it is created, modified or deleted, and the
# script never deletes anything (evidence is kept for inspection). GitNexus is
# simulated by a fake binary on PATH (native `status` and `analyze`, metadata
# with repoPath); no real index, registry or process is touched.
set -u

V="${1:-}"
if [[ -z "$V" || ! -d "$V" || ! -x "$V/venv/bin/devxkit" ]]; then
	echo "usage: clean_home_check.sh VDIR   (VDIR/venv/bin/devxkit must exist)" >&2
	exit 2
fi
V="$(cd "$V" && pwd -P)"
project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
expected_version="$("$V/venv/bin/python" -I -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' "$project_root/pyproject.toml")" || exit 2
RUN="$(mktemp -d "$V/clean-home.XXXXXX")" || {
	echo "ERROR: cannot create private run directory under $V" >&2
	exit 2
}
H="$RUN/home"
W="$RUN/work"
mkdir "$H" "$W" "$W/proc" "$W/bin"
export HOME="$H" PATH="$V/venv/bin:$W/bin:/usr/bin:/bin" LANG=C.UTF-8
unset WORKSTATIONKIT_ROOT DEVXKIT_DOTFILES_ROOT DEVX_DOTFILES_ROOT
unset DOTFILES_ROOT DOTFILES_DIR DOTFILES_SOURCE DEVXKIT_REPOS_FILE DEVX_REPOS_FILE
unset XDG_CONFIG_HOME CODEX_HOME CLAUDE_CONFIG_DIR
# A synthetic consumer contract prevents the source checkout from becoming an
# accidental ancestor authority when validation scratch space is inside it.
printf '[project]\nname = "wheel-consumer"\n' >"$W/.project.toml"
cd "$W" || exit 2

pass=0
fail=0
LAST=""
check() { # name expected_exit cmd...
	local name="$1" want="$2" out rc
	shift 2
	out="$("$@" 2>&1)"
	rc=$?
	if [[ "$rc" == "$want" ]]; then
		pass=$((pass + 1))
		printf 'PASS  %-50s exit=%s\n' "$name" "$rc"
	else
		fail=$((fail + 1))
		printf 'FAIL  %-50s exit=%s want=%s\n%s\n' "$name" "$rc" "$want" "$out"
	fi
	LAST="$out"
}
expect() {
	if [[ "$LAST" == *"$1"* ]]; then
		pass=$((pass + 1))
		printf 'PASS    contains: %s\n' "$1"
	else
		fail=$((fail + 1))
		printf 'FAIL    missing: %s\n%s\n' "$1" "$LAST"
	fi
}
reject() {
	if [[ "$LAST" != *"$1"* ]]; then
		pass=$((pass + 1))
		printf 'PASS    excludes: %s\n' "$1"
	else
		fail=$((fail + 1))
		printf 'FAIL    unexpected: %s\n' "$1"
	fi
}
outcome() { # repo expected (from LAST JSON)
	local got
	got="$(printf '%s' "$LAST" | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print({r["name"]: r["outcome"] for r in d["repos"]}.get(sys.argv[1]))' "$1" 2>/dev/null)"
	if [[ "$got" == "$2" ]]; then
		pass=$((pass + 1))
		printf 'PASS    %-10s %s\n' "$1" "$2"
	else
		fail=$((fail + 1))
		printf 'FAIL    %-10s got=%s want=%s\n' "$1" "$got" "$2"
	fi
}

echo "INFO  run directory: $RUN"
[[ ! -e "$H/workstationkit" ]] && echo "INFO  no ~/workstationkit in clean HOME"
[[ ! -e "$H/dotfiles" ]] && echo "INFO  no ~/dotfiles in clean HOME"
before="$(cd "$H" && find . | sort)"

check "devxkit --version" 0 devxkit --version
expect "devxkit $expected_version"
check "temporary executable alias" 0 devx --version
expect "devxkit $expected_version"
check "one installed Python implementation" 0 "$V/venv/bin/python" -I -c 'import importlib.util,sys; from pathlib import Path; import devxkit; assert importlib.util.find_spec("devx") is None; assert Path(devxkit.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())'
check "devxkit agent capabilities --json" 0 devxkit agent capabilities --json
check "devxkit skills list" 0 devxkit skills list
check "devxkit skills show devxkit-agent-flow" 0 devxkit skills show devxkit-agent-flow
expect "Agent selection and relevo"
check "devxkit skills show devxkit-director-flow" 0 devxkit skills show devxkit-director-flow
expect "Dependency DAG and disjoint waves"
check "devxkit catalog json" 0 devxkit catalog json
expect '"generator": "devxkit catalog"'
check "devxkit catalog export html" 0 devxkit catalog export "$W/devxkit-catalog.html"
[[ -f "$W/devxkit-catalog.html" ]] && { pass=$((pass + 1)); echo "PASS    catalog html written"; } ||
	{ fail=$((fail + 1)); echo "FAIL    catalog html missing"; }
check "devxkit tools status (project-first)" 0 devxkit tools status
check "devxkit agent inventory (project-first)" 0 devxkit agent inventory --json
check "retired profile backend fails closed" 2 devxkit profile current
expect "WorkstationKit root not found"
check "devxkit gitnexus --help lists refresh" 0 devxkit gitnexus --help
expect "refresh"
check "gitnexus status --all without inventory" 2 devxkit gitnexus status --all
expect "never discovered"
check "gitnexus refresh without scope" 2 devxkit gitnexus refresh
check "knowledge sources (project-first)" 0 devxkit knowledge sources
expect "README.md"
check "agent status --json provenance" 0 devxkit agent status --json
expect '"provenance"'
check "project summary without inventory" 2 devxkit project summary
expect "repositories are never discovered"

# --- standalone delivery consumer (portable fixture) -------------------------
mkdir -p "$W/delivery-consumer/releases"
{
	echo '[project]'
	echo 'name = "delivery-consumer"'
	echo ''
	echo '[devxkit.agent.validation]'
	echo 'commands = ["true"]'
} >"$W/delivery-consumer/.project.toml"
{
	echo '[project]'
	echo 'name = "delivery-consumer"'
	echo 'version = "0.0.0"'
} >"$W/delivery-consumer/pyproject.toml"
echo '# Delivery consumer release notes' >"$W/delivery-consumer/releases/v0.0.0.md"
git -C "$W/delivery-consumer" init -q -b main
git -C "$W/delivery-consumer" -c user.name=t -c user.email=test@example.invalid add .
git -C "$W/delivery-consumer" -c user.name=t -c user.email=test@example.invalid commit -q -m init
git -C "$W/delivery-consumer" update-ref refs/remotes/origin/main HEAD
check "delivery status in standalone repo" 0 bash -c 'cd "$0" && devxkit delivery status --json' "$W/delivery-consumer"
expect '"readiness": "unknown"'
expect '"executed": false'
ci_head="$(git -C "$W/delivery-consumer" rev-parse HEAD)"
check "ci plan in standalone repo" 0 bash -c 'cd "$0" && devxkit ci plan --json' "$W/delivery-consumer"
expect '"hosted_checks": "not_evaluated"'
check "ci run refuses a wrong head" 2 bash -c 'cd "$0" && devxkit ci run --expected-head "$1" --evidence-dir "$2" --json' "$W/delivery-consumer" "$(printf '0%.0s' {1..40})" "$W/ci-evidence"
check "ci run exact head" 0 bash -c 'cd "$0" && devxkit ci run --expected-head "$1" --evidence-dir "$2" --json' "$W/delivery-consumer" "$ci_head" "$W/ci-evidence"
expect '"result": "pass"'
check "ci status matches head" 0 bash -c 'cd "$0" && devxkit ci status --evidence-dir "$1" --json' "$W/delivery-consumer" "$W/ci-evidence"
expect '"matches_current_head": true'
check "usage quota unknown provider is honest" 0 bash -c 'cd "$0" && devxkit agent usage quota --provider cursor --json' "$W/delivery-consumer"
expect '"read_only": true'
expect '"status": "unknown"'

# --- task inventory (simulated gh: read-only GET, no network) --------------
cat >"$W/bin/gh" <<'GH'
#!/usr/bin/env bash
case "$*" in
  *"--method GET"*"/repos/o/r/actions/runs"*)
    echo '[{"total_count":2,"workflow_runs":[{"id":11,"run_attempt":1,"head_sha":"0000000000000000000000000000000000000000","status":"completed","conclusion":"success","updated_at":"2026-01-02T00:00:00Z","html_url":"https://github.com/o/r/actions/runs/11","name":"test","event":"push"}]}]' ;;
  *"--method GET"*"/repos/o/r/issues/2/dependencies/blocked_by"*)
    echo '[[{"number":1,"state":"open","repository_url":"https://api.github.com/repos/o/r"}]]' ;;
  *"--method GET"*"/repos/o/r/issues"*)
    echo '[[{"number":1,"state":"open","title":"A","issue_dependencies_summary":{"total_blocked_by":0}},{"number":2,"state":"open","title":"B","issue_dependencies_summary":{"total_blocked_by":1}}]]' ;;
  *) echo "unexpected gh call: $*" >&2; exit 9 ;;
esac
GH
chmod +x "$W/bin/gh"
check "task plan read-only dependency waves" 0 bash -c 'cd "$0" && devxkit task plan --repo o/r --json' "$W/delivery-consumer"
expect '"kind": "task_plan"'
expect '"read_only": true'
expect '"o/r#2"'

# --- event ledger (bounded durable pass, private dir outside HOME) ----------
check "event dry run writes nothing" 0 bash -c 'cd "$0" && devxkit event poll --source local-ci --evidence-dir "$1" --ledger-dir "$2" --dry-run --json' "$W/delivery-consumer" "$W/ci-evidence" "$W/event-ledger"
expect '"dry_run": true'
[[ ! -e "$W/event-ledger" ]] && { pass=$((pass + 1)); echo "PASS    dry run created no ledger"; } ||
	{ fail=$((fail + 1)); echo "FAIL    dry run created a ledger"; }
check "event poll records ci and hosted runs" 0 bash -c 'cd "$0" && devxkit event poll --repo o/r --source github-actions --source local-ci --evidence-dir "$1" --ledger-dir "$2" --json' "$W/delivery-consumer" "$W/ci-evidence" "$W/event-ledger"
expect '"new": 2'
check "event run-once processes recorded actions" 0 bash -c 'cd "$0" && devxkit event run-once --repo o/r --source github-actions --source local-ci --evidence-dir "$1" --ledger-dir "$2" --json' "$W/delivery-consumer" "$W/ci-evidence" "$W/event-ledger"
expect '"local_gate_pass"'
expect '"ci_green"'
expect '"processed": 2'
check "event status reports durable counts" 0 bash -c 'cd "$0" && devxkit event status --ledger-dir "$1" --json' "$W/delivery-consumer" "$W/event-ledger"
expect '"error": 0'
check "event replay is idempotent" 0 bash -c 'cd "$0" && devxkit event run-once --repo o/r --source github-actions --source local-ci --evidence-dir "$1" --ledger-dir "$2" --json' "$W/delivery-consumer" "$W/ci-evidence" "$W/event-ledger"
expect '"new": 0'
expect '"processed": 0'

# worker receipts stay self-reports: recorded, never verified completion
receipt="$W/worker-receipt.json"
printf '%s\n' '{"schema_version": 1, "worker": "codex", "repo": "o/r", "task": 7, "head": "'"$ci_head"'", "result": "pass", "completed_at": "2026-01-02T00:00:00Z", "run_id": "run-1"}' >"$receipt"
chmod 600 "$receipt"
check "event worker receipt records a self-report" 0 bash -c 'cd "$0" && devxkit event run-once --source worker-receipts --receipt "$1" --ledger-dir "$2" --json' "$W/delivery-consumer" "$receipt" "$W/event-ledger"
expect '"worker_reported"'
shared="$W/shared-receipt.json"
cp "$receipt" "$shared"
chmod 644 "$shared"
check "event refuses a group-readable receipt" 1 bash -c 'cd "$0" && devxkit event poll --source worker-receipts --receipt "$1" --ledger-dir "$2" --json' "$W/delivery-consumer" "$shared" "$W/event-ledger"
expect 'malformed_receipt'

# --- agent routing (pure plan from declared policy + saved quota; no launch) --
printf '#!/bin/sh\nexit 99\n' >"$W/bin/codex"
chmod +x "$W/bin/codex"
cat >"$W/route-policy.toml" <<'POLICY'
[devxkit.routing]
schema_version = 1
subscription_only = true

[[devxkit.routing.candidates]]
provider = "codex"
model = "gpt-x"
billing = "subscription"
capabilities = ["implement"]
max_complexity = "high"
priority = 10
POLICY
stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
reset_epoch=$(( $(date -u +%s) + 3600 ))
printf '{"generated_at": "%s", "providers": [{"provider": "codex", "quota": {"status": "available", "windows": [{"name": "primary", "percent_remaining": 80, "freshness": "fresh", "resets_at": "%s", "resets_at_epoch": %s}]}}]}\n' \
	"$stamp" "$(date -u -d "@$reset_epoch" +%Y-%m-%dT%H:%M:%SZ)" "$reset_epoch" >"$W/route-quota.json"
check "route plan selects verified provider" 0 bash -c 'cd "$0" && devxkit route plan --policy "$1" --quota-file "$2" --capability implement --state-dir "$3" --json' "$W/delivery-consumer" "$W/route-policy.toml" "$W/route-quota.json" "$W/route-state"
expect '"selected"'
expect '"launched": false'
expect '"fallback": null'
[[ ! -e "$W/route-state" ]] && { pass=$((pass + 1)); echo "PASS    route plan created no state"; } ||
	{ fail=$((fail + 1)); echo "FAIL    route plan created state"; }
check "route plan has no route without capability" 1 bash -c 'cd "$0" && devxkit route plan --policy "$1" --quota-file "$2" --capability review --json' "$W/delivery-consumer" "$W/route-policy.toml" "$W/route-quota.json"
expect 'capability_missing:review'
expired_epoch=$(( $(date -u +%s) - 3600 ))
printf '{"generated_at": "%s", "providers": [{"provider": "codex", "quota": {"status": "available", "windows": [{"name": "primary", "percent_remaining": 80, "freshness": "fresh", "resets_at": "%s", "resets_at_epoch": %s}]}}]}\n' \
	"$stamp" "$(date -u -d "@$expired_epoch" +%Y-%m-%dT%H:%M:%SZ)" "$expired_epoch" >"$W/route-expired.json"
check "route plan treats a passed reset epoch as not fresh" 1 bash -c 'cd "$0" && devxkit route plan --policy "$1" --quota-file "$2" --capability implement --json' "$W/delivery-consumer" "$W/route-policy.toml" "$W/route-expired.json"
expect 'quota_unverified'
printf '{"generated_at": "%s", "providers": [{"provider": "codex", "quota": {"status": "available", "windows": [{"name": "primary", "percent_remaining": 80, "freshness": "fresh", "resets_at": "%s", "resets_at_epoch": %s}]}}]}\n' \
	"$(date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%SZ)" "$(date -u -d '+2 hours' +%Y-%m-%dT%H:%M:%SZ)" "$(( $(date -u +%s) + 7200 ))" >"$W/route-future.json"
check "route plan rejects a future-dated quota snapshot" 2 bash -c 'cd "$0" && devxkit route plan --policy "$1" --quota-file "$2" --capability implement --json' "$W/delivery-consumer" "$W/route-policy.toml" "$W/route-future.json"
expect 'future'
check "route claim refuses a missing process" 1 bash -c 'cd "$0" && devxkit route claim --task 22 --worker w --provider codex --model gpt-x --pid 999999 --expected-head "$3" --policy "$1" --state-dir "$2" --json' "$W/delivery-consumer" "$W/route-policy.toml" "$W/route-state" "$ci_head"
expect 'process_missing'
check "route status reads no reservation" 0 bash -c 'cd "$0" && devxkit route status --state-dir "$1" --json' "$W/delivery-consumer" "$W/route-state"
expect '"reservation": null'
[[ ! -e "$W/route-state" ]] && { pass=$((pass + 1)); echo "PASS    route dry paths created no state"; } ||
	{ fail=$((fail + 1)); echo "FAIL    route dry paths created state"; }

# --- distributed workers (declared profiles; fake ssh; fixed CI contract) -----
# A fake ssh on PATH answers the fixed probe/route/CI templates and enforces the
# forced noninteractive no-forwarding options; no SSH server is configured or
# contacted. The local profile runs the real contract in a disposable fixture
# whose origin is a plain config entry (never fetched).
mkdir -p "$W/workers-fixture"
{
	echo '[project]'
	echo 'name = "workers-fixture"'
	echo ''
	echo '[devxkit.agent.validation]'
	echo 'commands = ["true"]'
} >"$W/workers-fixture/.project.toml"
git -C "$W/workers-fixture" init -q -b main
git -C "$W/workers-fixture" remote add origin git@github.com:jesuserro/devxkit.git
git -C "$W/workers-fixture" -c user.name=t -c user.email=test@example.invalid add .
git -C "$W/workers-fixture" -c user.name=t -c user.email=test@example.invalid commit -q -m init
wf_head="$(git -C "$W/workers-fixture" rev-parse HEAD)"
mkdir -p "$W/workers-bin"
cat >"$W/workers-bin/ssh" <<'FAKESSH'
#!/usr/bin/env bash
set -u
printf '%s\n' "$*" >>"$WORKERS_LOG"
seen=0
for arg in "$@"; do
	case "$arg" in
	BatchMode=yes | StrictHostKeyChecking=yes | ConnectTimeout=10 | ForwardAgent=no) seen=$((seen + 1)) ;;
	ForwardX11=no | ClearAllForwardings=yes | PermitLocalCommand=no) seen=$((seen + 1)) ;;
	esac
done
[[ "$seen" == "7" ]] || { echo "fake ssh: forced options missing" >&2; exit 98; }
[[ "$WORKERS_MODE" == "fail" ]] && { echo "ssh: connect to host failed" >&2; exit 255; }
[[ "$WORKERS_MODE" == "hang" ]] && exec sleep 300
cmd="${*: -1}"
case "$cmd" in
	*"rev-parse --show-toplevel") printf '%s\n' "/srv/checkouts/devxkit" ;;
	*"--git-common-dir") printf '%s\n' "/srv/checkouts/devxkit/.git" ;;
	*"rev-parse HEAD") printf '%s\n' "$WORKERS_HEAD" ;;
	*"log -1 --format=%T HEAD") printf '%s\n' "$WORKERS_TREE" ;;
	*"symbolic-ref -q --short HEAD") printf 'main\n' ;;
	*"status --porcelain=v1"*) [[ "$WORKERS_MODE" == "flood" ]] && { head -c 1048576 /dev/zero | tr '\0' 'x'; exit 0; }; printf '' ;;
	*"remote get-url origin") printf 'git@github.com:jesuserro/devxkit.git\n' ;;
	*"devxkit route status"*) printf '%s' "$WORKERS_ROUTE_JSON" ;;
	*"devxkit ci run --expected-head"*) printf '%s' "$WORKERS_CI_JSON" ;;
	*"devxkit ci status"*) printf '%s' "$WORKERS_CI_STATUS" ;;
	*) echo "fake ssh: unexpected command: $cmd" >&2; exit 97 ;;
esac
FAKESSH
chmod +x "$W/workers-bin/ssh"
export PATH="$W/workers-bin:$PATH"
export WORKERS_LOG="$W/ssh-calls.log" WORKERS_MODE=ok
export WORKERS_HEAD="$(printf 'a%.0s' {1..40})" WORKERS_TREE="$(printf 'c%.0s' {1..40})"
export WORKERS_ROUTE_JSON='{"worktree":{"path":"/srv/checkouts/devxkit"},"problem":null,"agent_processes_in_worktree":[],"reservation":null}'
workers_receipt() { # head tree
	printf '{"schema_version":1,"kind":"local_ci_run","run_id":"r1","state":"complete","result":"pass","worktree":"/srv/checkouts/devxkit","expected_head":"%s","head":"%s","tree":"%s","final_head":"%s","final_tree":"%s","config_sha256":"%s","steps":[{"index":1,"status":"pass","exit_code":0,"log":{"file":"step-01.log","bytes":0,"sha256":"%s"}}]}' "$1" "$1" "$2" "$1" "$2" "$(printf 'e%.0s' {1..64})" "$(printf 'd%.0s' {1..64})"
}
export WORKERS_CI_JSON="$(workers_receipt "$WORKERS_HEAD" "$WORKERS_TREE")"
export WORKERS_CI_STATUS="$(printf '{"schema_version":1,"kind":"local_ci_status","found":true,"matches_current_head":true,"current_head":"%s","current_dirty":false,"evidence":%s}' "$WORKERS_HEAD" "$WORKERS_CI_JSON")"
{
	echo '[devxkit.workers]'
	echo 'schema_version = 1'
	echo ''
	echo '[[devxkit.workers.profiles]]'
	echo 'name = "lab-ssh"'
	echo 'transport = "ssh"'
	echo 'host = "lab-fake"'
	echo 'path = "/srv/checkouts/devxkit"'
	echo 'repo = "jesuserro/devxkit"'
	echo ''
	echo '[[devxkit.workers.profiles]]'
	echo 'name = "lab-local"'
	echo 'transport = "local"'
	echo "path = \"$W/workers-fixture\""
	echo 'repo = "jesuserro/devxkit"'
} >"$W/workers.toml"
check "workers plan without declared profiles refuses" 1 devxkit workers plan
expect "declare [devxkit.workers] explicitly"
check "workers plan lists declared profiles" 0 devxkit workers plan --profiles "$W/workers.toml"
expect "lab-ssh"
expect "lab-local"
check "workers status over ssh verifies identity" 0 devxkit workers status --profile lab-ssh --profiles "$W/workers.toml" --expected-head "$WORKERS_HEAD" --json
expect '"verdict": "reachable"'
expect '"head_matches": true'
expect '"origin_repo": "jesuserro/devxkit"'
export WORKERS_MODE=fail
check "workers status ssh transport failure is HOLD" 3 devxkit workers status --profile lab-ssh --profiles "$W/workers.toml" --json
expect '"transport_error"'
export WORKERS_MODE=hang
check "workers status ssh timeout is bounded HOLD" 3 devxkit workers status --profile lab-ssh --profiles "$W/workers.toml" --timeout 2 --json
expect '"timeout"'
export WORKERS_MODE=flood
check "workers status capped output fails closed" 1 devxkit workers status --profile lab-ssh --profiles "$W/workers.toml" --json
expect "output_exceeded_cap"
export WORKERS_MODE=ok
check "workers status local real checkout" 0 devxkit workers status --profile lab-local --profiles "$W/workers.toml" --expected-head "$wf_head" --json
expect '"verdict": "verified"'
expect '"head_matches": true'
check "workers run dry run never contacts ci" 0 devxkit workers run --profile lab-ssh --expected-head "$WORKERS_HEAD" --profiles "$W/workers.toml" --json
expect '"dry_run": true'
if grep -q "devxkit ci run" "$WORKERS_LOG"; then
	fail=$((fail + 1)); echo "FAIL    dry run executed the CI command"
else
	pass=$((pass + 1)); echo "PASS    dry run never executed the CI command"
fi
check "workers run ssh validated receipt at expected head" 0 devxkit workers run --profile lab-ssh --expected-head "$WORKERS_HEAD" --confirm --profiles "$W/workers.toml" --json
expect '"outcome": "pass"'
expect '"basis": "validated_ci_receipt"'
expect "never treated as validation PASS"
WORKERS_CI_JSON_GOOD="$WORKERS_CI_JSON"
export WORKERS_CI_JSON='{"state":"complete","result":"pass","final_head":"'"$WORKERS_HEAD"'"}'
check "workers run synthetic minimal receipt is unknown" 3 devxkit workers run --profile lab-ssh --expected-head "$WORKERS_HEAD" --confirm --profiles "$W/workers.toml" --json
expect '"outcome": "unknown"'
export WORKERS_CI_JSON="$WORKERS_CI_JSON_GOOD"
export XDG_STATE_HOME="$W/workers-state"
check "workers run local real exact-revision contract" 0 devxkit workers run --profile lab-local --expected-head "$wf_head" --confirm --timeout 120 --profiles "$W/workers.toml" --json
expect '"outcome": "pass"'
expect '"head_after_run"'
check "workers evidence local real pass" 0 devxkit workers evidence --profile lab-local --profiles "$W/workers.toml" --json
expect '"verified_pass_at_current_head": true'
unset XDG_STATE_HOME
if [[ ! -e "$W/workers-state/devxkit/routing" ]]; then
	pass=$((pass + 1)); echo "PASS    workers never wrote routing reservations"
else
	fail=$((fail + 1)); echo "FAIL    workers wrote routing state"
fi
ci_calls="$(grep -c 'devxkit ci run --expected-head' "$WORKERS_LOG")"
if [[ "$ci_calls" == "2" ]]; then
	pass=$((pass + 1)); echo "PASS    ssh execution used the fixed CI contract only when confirmed"
else
	fail=$((fail + 1)); echo "FAIL    ssh ci executions: $ci_calls"
fi
export PATH="${PATH#"$W/workers-bin:"}"
unset WORKERS_LOG WORKERS_MODE WORKERS_HEAD WORKERS_TREE WORKERS_ROUTE_JSON WORKERS_CI_JSON WORKERS_CI_STATUS WORKERS_CI_JSON_GOOD

# --- ecosystem snapshot (explicit inventory; offline; creates no state) -------
printf 'schema_version = 1\n\n[[repos]]\nname = "consumer"\npath = "%s"\n\n[[repos]]\nname = "ghost"\npath = "%s"\n' "$W/delivery-consumer" "$W/no-such-repo" >"$W/eco-repos.toml"
check "ecosystem status reports a partial snapshot offline" 3 bash -c 'cd "$0" && devxkit ecosystem status --inventory "$1" --evidence-dir "$2" --ledger-dir "$3" --route-state-dir "$4" --json' "$W/delivery-consumer" "$W/eco-repos.toml" "$W/eco-ci" "$W/eco-ledger" "$W/eco-route"
expect '"kind": "ecosystem_snapshot"'
expect '"network": false'
expect '"status": "skipped"'
[[ ! -e "$W/eco-ci" && ! -e "$W/eco-ledger" && ! -e "$W/eco-route" ]] && { pass=$((pass + 1)); echo "PASS    ecosystem status created no state"; } ||
	{ fail=$((fail + 1)); echo "FAIL    ecosystem status created state"; }
check "ecosystem status refuses a missing inventory" 2 bash -c 'cd "$0" && devxkit ecosystem status --inventory "$1"' "$W/delivery-consumer" "$W/absent-repos.toml"

# --- operational dashboard (snapshot renderer; owner-only; fail-closed) ------
check "dashboard build writes a partial owner-only page" 3 bash -c 'cd "$0" && devxkit dashboard build --inventory "$1" --output "$2" --evidence-dir "$3" --ledger-dir "$4" --route-state-dir "$5"' "$W/delivery-consumer" "$W/eco-repos.toml" "$W/dash.html" "$W/eco-ci" "$W/eco-ledger" "$W/eco-route"
expect "Dashboard written"
if [[ -f "$W/dash.html" && "$(stat -c %a "$W/dash.html" 2>/dev/null)" == "600" ]]; then
	pass=$((pass + 1)); echo "PASS    dashboard html is owner-only (0600)"
else
	fail=$((fail + 1)); echo "FAIL    dashboard html mode: $(stat -c %a "$W/dash.html" 2>/dev/null)"
fi
if grep -qi "static point-in-time snapshot" "$W/dash.html"; then
	pass=$((pass + 1)); echo "PASS    dashboard states it is a static snapshot"
else
	fail=$((fail + 1)); echo "FAIL    dashboard static-snapshot claim missing"
fi
if grep -Eq 'https?://|src="|href=' "$W/dash.html"; then
	fail=$((fail + 1)); echo "FAIL    dashboard references an external resource"
else
	pass=$((pass + 1)); echo "PASS    dashboard has no external references"
fi
printf 'do not touch\n' >"$W/victim.html"
ln -s "$W/victim.html" "$W/dash-link.html"
check "dashboard refuses a symlink output" 2 bash -c 'cd "$0" && devxkit dashboard build --inventory "$1" --output "$2" --evidence-dir "$3" --ledger-dir "$4" --route-state-dir "$5"' "$W/delivery-consumer" "$W/eco-repos.toml" "$W/dash-link.html" "$W/eco-ci" "$W/eco-ledger" "$W/eco-route"
expect "symlink"
if [[ "$(cat "$W/victim.html" 2>/dev/null)" == "do not touch" ]]; then
	pass=$((pass + 1)); echo "PASS    symlink victim untouched"
else
	fail=$((fail + 1)); echo "FAIL    symlink victim was modified"
fi
check "dashboard refuses a missing inventory and writes nothing" 2 bash -c 'cd "$0" && devxkit dashboard build --inventory "$1" --output "$2"' "$W/delivery-consumer" "$W/absent-repos.toml" "$W/dash-none.html"
[[ ! -e "$W/dash-none.html" ]] && { pass=$((pass + 1)); echo "PASS    no page written for a missing inventory"; } ||
	{ fail=$((fail + 1)); echo "FAIL    page written without an inventory"; }

# --- simulated GitNexus (native status + analyze writing repoPath) ----------
cat >"$W/bin/gitnexus" <<'GNX'
#!/usr/bin/env bash
case "$1" in
status)
	[[ -f .gitnexus/status-fail ]] && exit 1
	if [[ -f .gitnexus/runner-stale ]]; then echo 'Status: stale'; else echo 'Status: up-to-date'; fi
	;;
analyze)
	[[ -f .gitnexus/hang ]] && { sleep 60 & wait; }
	rm -f .gitnexus/runner-stale
	printf '{"repoPath":"%s","lastCommit":"%s","branch":"%s"}' "$(pwd -P)" \
		"$(git rev-parse HEAD)" "$(git branch --show-current)" >.gitnexus/meta.json
	echo "Repository indexed successfully"
	;;
*) exit 9 ;;
esac
GNX
chmod +x "$W/bin/gitnexus"
printf '#!/usr/bin/env bash\nexit 1\n' >"$W/lsof"
chmod +x "$W/lsof"
export GNX_PROC_ROOT="$W/proc" GNX_LSOF_BIN="$W/lsof"

g() { git -C "$1" -c user.name=t -c user.email=test@example.invalid "${@:2}"; }
mkrepo() { # name [meta repoPath override]
	local r="$W/$1"
	mkdir "$r"
	g "$r" init -q -b main
	echo ".gitnexus/" >"$r/.gitignore"
	g "$r" add .gitignore
	g "$r" commit -q -m init
	mkdir "$r/.gitnexus"
	: >"$r/.gitnexus/lbug"
	printf '{"repoPath":"%s","lastCommit":"%s","branch":"main"}' "${2:-$(cd "$r" && pwd -P)}" \
		"$(g "$r" rev-parse HEAD)" >"$r/.gitnexus/meta.json"
}
for r in alpha beta gamma delta eta zeta theta; do mkrepo "$r"; done
mkrepo epsilon "$W/copied-elsewhere"
{
	echo "schema_version = 1"
	printf '[[repos]]\nname = "alpha"\npath = "alpha"\n'
	printf '[[repos]]\nname = "delta"\npath = "delta"\n'
} >"$W/projects.toml"
check "project summary over inventory" 0 devxkit project summary --inventory "$W/projects.toml"
expect "alpha"
expect "delta"
g "$W/alpha" commit -q --allow-empty -m drift # STALE_VS_HEAD
g "$W/beta" commit -q --allow-empty -m drift
: >"$W/beta/.gitnexus/lbug.lock"             # stale-lock candidate
: >"$W/gamma/.gitnexus/runner-stale"         # commit-current, RUNNER_DRIFT
: >"$W/eta/.gitnexus/status-fail"            # native status failure
g "$W/zeta" commit -q --allow-empty -m drift # upstream behind
g "$W/zeta" update-ref refs/remotes/origin/main HEAD~1
g "$W/theta" commit -q --allow-empty -m drift
: >"$W/theta/.gitnexus/hang"
{
	echo "schema_version = 1"
	for r in alpha beta gamma delta epsilon eta; do printf '[[repos]]\nname = "%s"\npath = "%s"\n' "$r" "$r"; done
	printf '[[repos]]\nname = "zeta"\npath = "zeta"\nbranch = "main"\nupstream = "origin/main"\n'
} >"$W/repos.toml"
printf 'schema_version = 1\n[[repos]]\nname = "theta"\npath = "theta"\n' >"$W/hang.toml"

check "status --all --json (packaged preflight)" 0 devxkit gitnexus status --all --json --inventory "$W/repos.toml"
expect '"preflight": "sidecar"'
outcome epsilon CURRENT # legacy read-only status does not judge repoPath

check "refresh --all --dry-run (no analyze)" 3 devxkit gitnexus refresh --all --dry-run --json --inventory "$W/repos.toml"
outcome alpha WOULD_REFRESH
outcome beta STALE_LOCK
outcome gamma WOULD_REFRESH
expect '"drift": "RUNNER_DRIFT"'
outcome delta FRESH
outcome epsilon REFUSED_REPO_PATH
outcome eta UNKNOWN
outcome zeta REFUSED_UPSTREAM
[[ -f "$W/gamma/.gitnexus/runner-stale" ]] && { pass=$((pass + 1)); echo "PASS    dry run did not analyze"; } ||
	{ fail=$((fail + 1)); echo "FAIL    dry run analyzed"; }

check "refresh --all (packaged analyzer)" 3 devxkit gitnexus refresh --all --json --inventory "$W/repos.toml"
outcome alpha REFRESHED
outcome gamma REFRESHED
outcome delta FRESH
outcome beta STALE_LOCK
expect "No process was signalled"
[[ -e "$W/beta/.gitnexus/lbug.lock" ]] && { pass=$((pass + 1)); echo "PASS    stale lock left in place"; } ||
	{ fail=$((fail + 1)); echo "FAIL    lock removed"; }

g "$W/zeta" update-ref refs/remotes/origin/main HEAD
check "refresh --repo zeta after local upstream alignment" 0 devxkit gitnexus refresh --repo zeta --json --inventory "$W/repos.toml"
outcome zeta REFRESHED

check "refresh timeout bounds own analyzer group" 1 devxkit gitnexus refresh --repo theta --timeout 1 --json --inventory "$W/hang.toml"
outcome theta REFRESH_FAILED
expect '"SIGTERM"'
expect "only the analyzer process group(s) started by this command"

g "$W/alpha" commit -q --allow-empty -m pending
printf 'reason=lock-active\ncommand=gnx-analyze-here --skip-agents-md\n' >"$W/alpha/.git/gitnexus-refresh-pending"
check "refresh-pending (free index)" 0 bash -c "cd '$W/alpha' && devxkit gitnexus refresh-pending"
expect "Pending marker cleared."
check "mcp-dedupe (no kill suggestion)" 0 bash -c "cd '$W/alpha' && devxkit gitnexus mcp-dedupe"
reject "kill "
unset GNX_PROC_ROOT GNX_LSOF_BIN

check "agent status --json (real /proc)" 0 devxkit agent status --json
expect '"process_inspection": "available"'
check "agent tail codex --latest (no sessions)" 3 devxkit agent tail codex --latest --codex-home "$W/codex" --cwd "$W/alpha"
check "agent tail cursor fails closed" 2 devxkit agent tail cursor --latest
check "dotfiles compatibility group fails closed" 1 devxkit dotfiles doctor
expect "WorkstationKit root not found"

after="$(cd "$H" && find . | sort)"
if [[ "$before" == "$after" ]]; then
	pass=$((pass + 1))
	echo "PASS  clean HOME unchanged by all commands"
else
	fail=$((fail + 1))
	echo "FAIL  HOME changed:"
	diff <(echo "$before") <(echo "$after")
fi
echo "INFO  evidence kept in $RUN (nothing was deleted)"
echo "RESULT pass=$pass fail=$fail"
[[ "$fail" == 0 ]]
