# Bounded durable event ledger (`devxkit event`)

`devxkit event` consumes existing evidence through interfaces that already
exist in DevXKit and records durable, deduplicated events in a private
owner-only SQLite ledger. It is deliberately **not** a generic event framework,
message bus or daemon: there is no loop, no scheduler, no plugin registry and
no shell handler. Poll and run-once are single bounded passes. A separate
read-only wait can observe a processed worker notice for a bounded duration.

Recorded events are **historical observations**, not live readiness: the
ledger proves that a source reported a state at poll time, nothing more.
State deduplication does not replay every transition (an event ID is stable
per state, so a state seen twice is one record), and a `task_ready` or
`local_gate_pass` record grants no ownership and authorizes no action.
Pending and retrying are explicit statuses, never completion.

## Commands

| Command | Effect |
|---------|--------|
| `devxkit event poll [--repo OWNER/REPO]... [--source NAME]... [--receipt PATH]... [--branch NAME] [--max-runs N] [--max-issues N] [--max-dependency-calls N] [--timeout S] [--evidence-dir DIR] [--ledger-dir DIR] [--dry-run] [--json]` | Read every enabled source once and record new events. |
| `devxkit event run-once` (same options) `[--max-events N] [--max-attempts N]` | Poll, then process pending events through the single built-in handler, one transaction per event. |
| `devxkit event write-receipt --receipt PATH --repo OWNER/REPO --task N --worker NAME --run-id ID --base SHA --head SHA --result RESULT --summary TEXT --next-decision TEXT [--json]` | Write one owner-only ready/blocked receipt. No ledger or network. |
| `devxkit event wait-receipt --repo OWNER/REPO --task N --worker NAME --base SHA --run-id ID [--head SHA] [--timeout S] [--ledger-dir DIR] [--json]` | Wait for a processed ready/blocked notice for one attempt. |
| `devxkit event wake-private --repo OWNER/REPO --task N --worker NAME --base SHA --head SHA --run-id ID --signal-id HEX --target-repo OWNER/REPO --target-pr N --actor-id N [--ledger-dir DIR] [--apply] [--json]` | Check an opaque private wake. Only explicit `--apply` can post. |
| `devxkit event status [--ledger-dir DIR] [--max-events N] [--json]` | Read-only ledger snapshot: counts, checkpoints, recent events, explicit errors. |

Exit codes: `0` complete, `1` a source read failed, a source reported an
explicit problem (malformed evidence, stale evidence, conflicting head or
result) or an event was parked as an error, `2` refused or usage error
(nothing was recorded, including unsafe or incompatible ledgers in a dry run).

## Sources

Sources are selected with repeatable `--source`; the default is all four.
Every source reads through a native interface DevXKit already owns:

| Source | Native interface | Event identity | Event state |
|--------|-------------------|----------------|-------------|
| `github-actions` | bounded single-page `gh api --method GET /repos/{repo}/actions/runs` | `run:{id}:{attempt}` | `completed:{conclusion}` |
| `task-inventory` | the read-only task engine (`GET /issues`, native dependencies) | `issue:{number}` | readiness `ready` / `blocked` / `unknown` |
| `local-ci` | exact local CI evidence (`devxkit ci`), verified against the current worktree | `run:{run_id}` | `pass` / `fail` / `timeout` / `drift` |
| `worker-receipts` | explicit `--receipt` JSON files (owner-only, max 5, 64 KiB) | `{worker}#{task}@{head}` (legacy), plus `!{base}!{run_id}` for notices | `pass` / `fail` / `ready` / `blocked` |

Completion is only ever explicit:

- A hosted run is an event only when GitHub reports `status: "completed"`
  with a conclusion; queued, in-progress and unknown conclusions are counted
  `non_terminal` and never become completion events. Run ids and attempts must
  be real positive integers (booleans are rejected). Workflow-run reads use a
  single-page GET fetcher (never `--paginate`), so one poll downloads at most
  `--max-runs` entries. The task inventory keeps the task engine's own
  paginating fetcher and its explicit truncation contract.
- Local CI evidence becomes an event only when it is internally exact
  (`state: "complete"`, `expected_head == head == final_head`, a claimed pass
  has every step `pass`/exit 0) **and** it describes the current worktree:
  same root (evidence is worktree-scoped by repo key), the current HEAD and
  tree, the current validation-config digest, and no blockers. Stale or
  mismatched evidence is an explicit non-actionable problem
  (`evidence_head_mismatch`, `evidence_tree_mismatch`,
  `evidence_config_mismatch`, `worktree_blocked`) and produces no event; a
  failure that matches the current worktree is recorded as a current
  observation, never as a PASS.
- A worker receipt is a **self-report**, not proof that a worker stopped or
  that its work passed. It becomes an event only if its exact identity
  verifies (`schema_version: 1`, restricted worker name, valid `owner/repo`,
  positive integer task, full 40-hex head SHA, explicit `result`, timestamps,
  `run_id`) **and** the file itself is an owner-only regular bounded file
  (current uid, no group/other access, no symlink following). Anything else is
  a `malformed_receipt` problem. Receipts are the only worker completion
  signal; nothing is inferred from agent logs or process status.

## Local worker handoff

The Director chooses a positive task number and a unique `run_id` for each
assignment (including retries), along with repository, worker and assigned
base SHA. Allocate a unique private attempt directory (mode `0700`) outside
the checkout. Prefer the native producer over hand-edited JSON:

```bash
# ready: exact Git HEAD, numeric task, compact summary
devxkit event write-receipt --receipt "$ATTEMPT/receipt.json" \
  --repo owner/repo --task 21 --worker codex --run-id assignment-21-attempt-1 \
  --base aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --head bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  --result ready \
  --summary "Focused tests passed; see report.md" \
  --next-decision "Review exact HEAD and decide whether to publish"

# blocked: same identity, exact current HEAD, blocker in summary
devxkit event write-receipt --receipt "$ATTEMPT/receipt.json" \
  --repo owner/repo --task 21 --worker codex --run-id assignment-21-attempt-1 \
  --base aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --head bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  --result blocked \
  --summary "Validation blocked: missing fixture" \
  --next-decision "Provide the fixture or reassign"
```

The producer requires the current worktree, an existing owner-only `0700`
attempt directory outside the checkout, and a new receipt path. It generates
UTC `completed_at`, writes a same-directory temporary file with mode `0600`,
fsyncs, validates that file with the existing ledger parser, then publishes
with an atomic no-clobber link. It refuses an existing final path, a symlink,
invalid identity or text, and it never truncates summary or next-decision.
HEAD and result come only from the caller: nothing is inferred from process
logs. The command does not touch the ledger or the network. Keep detailed
worker notes in a separate `report.md`. Use a numeric task and verify the
exact Git HEAD before writing. Keep detailed artifacts, check
outputs and build environments in separate paths in that attempt directory;
never reuse a previous attempt's output or build environment. Record the
expected current HEAD for validation (pass `--expected-head SHA` to
`devxkit ci run` when used) and verify it against Git before and after checks. Publish the receipt by absolute path to the existing ledger
from the assigned worktree. Example receipt (synthetic identities):

```json
{
  "schema_version": 1,
  "repo": "owner/repo",
  "task": 21,
  "worker": "codex",
  "run_id": "assignment-21-attempt-1",
  "base": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "result": "ready",
  "completed_at": "2026-12-19T23:30:00Z",
  "summary": "Focused tests passed; local CI run ID or artifact reference here",
  "next_decision": "Review exact HEAD and decide whether to publish"
}
```

Use `blocked` with the exact current HEAD, blocker in `summary` and requested
human decision in `next_decision`. Both fields are required nonempty strings
of at most 300 characters; keep them free of credentials and raw log content.
Keep the report in a separate file. Before renaming the temporary receipt,
check the serialized UTF-8 byte count, including whitespace. Above 65,536
bytes the ledger reports `malformed_receipt` and records no event for it.
The worker publishes with the existing command:

```bash
devxkit event run-once --source worker-receipts --receipt "$RECEIPT" --json
```

The Director can start this command before the worker publishes, from the same
worktree and account (and with the same `--ledger-dir` if overridden):

```bash
devxkit event wait-receipt --repo owner/repo --task 21 --worker codex \
  --base aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --run-id assignment-21-attempt-1 --timeout 120 --json
```

Once the final HEAD is known, verify it in the assigned worktree and include
`--head <full-sha>` when accepting or rereading the notice. If waiting before
the final commit exists, resolve and verify the actual current HEAD on receipt. The notice carries
both commits, worker identity, outcome, evidence summary and next decision;
review the reported HEAD against Git. A new attempt at the same HEAD has its own
identity. Replaying a receipt for the same attempt retains the original event
and evidence. Conflicting base, HEAD or result within one attempt yields a
conflict; receipts for other attempts and legacy pass/fail records do not
interfere with the wait. The wait reads only processed notices from the private
ledger once per second, with a monotonic deadline (0–3600 seconds, default 60).
`--timeout 0` observes once. Exit 0 means an explicit ready or blocked self-report
is available, exit 1 means mismatch/conflict/error, exit 2 means refusal, exit
124 means no processed notice by the deadline. The JSON `result` distinguishes
ready from blocked. Timeout leaves the task outcome unknown.

The notification is local JSON on stdout and is repeatably observable by event
ID. A local wait does not wake a disconnected remote Director. Use bounded
standby while connected, or an available authorized bounded scheduled check
when disconnected. Record the attempt and inspect the same ledger on resume;
a scheduled check or timeout alone proves no completion. No remote push, background process, terminal scraping, provider hook or
execution of receipt contents is involved. Keep the output private. If the
worker cannot publish, no notice is produced; investigate separately.

## Optional PR comment wakes

Subscribe to top-level comments on the exact repository and PR, including
bot comments. Record the expected sender, public attempt identity and deadline
in the private checkpoint. The connector handles PR comments. GitHub Actions
handles `workflow_run`. Deduplicate by comment ID and attempt. Verify the
sender and current evidence before acting. Keep one bounded fallback for
missed or delayed delivery.

**Worker handoff.** Require explicit user approval for a comment on the known
PR. After the atomic receipt and successful native ledger pass, send one
agreed signal with public identifiers only. For example, a ready attempt
could use the following line.

```text
DXK-HEC-WORKER-READY v1 repo=owner/repo pr=42 task=21 worker=codex run_id=attempt-1
```

Keep the receipt, paths, logs and secrets private. The worker host must be
online to send the comment. The Director reads the original receipt and
ledger, verifies the exact checkout and checks, and applies the independent
gate. In the worker pilot, the PR comment woke Dot in 7.5 seconds and the
receipt-to-wake interval was 29 seconds without polling. These are observed
times for that run.

**DevXKit CI pilot.** Put the exact marker `<!-- dxk-hec-wake:v1 -->` in the
PR body. GitHub needs `.github/workflows/hec-wake.yml` on the default branch
when the `test` run completes. The first feature PR can therefore use its own
post-merge main sentinel as the pilot. Subscribe before merging and retain
the marker through completion. The existing `test` workflow supplies the CI.

`hec-wake.yml` is a small `workflow_run` wrapper. It calls the reusable
`.github/workflows/hec-wake-notify.yml` (`workflow_call` only) with
`workflow_name: test`. Another repository adopts the same notifier with a
default-branch wrapper that pins the public workflow to a full merged commit
SHA, never a branch or tag. `workflow_name` must equal the watched workflow's
`name:` exactly, including case; for example, `Check` does not match `check`.

```yaml
name: HEC wake

on:
  workflow_run:
    workflows: [Check]
    types: [completed]

permissions: {}

jobs:
  notify:
    permissions:
      actions: read
      pull-requests: write
    uses: jesuserro/devxkit/.github/workflows/hec-wake-notify.yml@<full-40-character-merged-sha>
    with:
      workflow_name: Check
```

Do not pass `secrets: inherit` or any secret. The reusable workflow sees the
caller's repository, `workflow_run` event and automatic `GITHUB_TOKEN`. That
token is limited to the caller job's `actions: read` and
`pull-requests: write` on the calling repository only. The notifier reads
the run and PRs and writes one PR comment through the issues comments API;
it uses no checkout, repository files or other dependency. The job is
skipped before a runner starts unless the event is a completed
`workflow_run` for that workflow from the same repository, on a PR or a
`main` push. It fails without posting if `GITHUB_REPOSITORY` is not
`owner/repo` or `workflow_name` is empty, longer than 128 characters or
contains control characters. The job has a 2-minute timeout. Actions
expressions compare names case-insensitively, so the script re-checks the
name exactly against the API run.

The notifier compares the completed event with the current run and uses
`/commits/{sha}/pulls` for both events. GitHub can return an empty
`workflow_run.pull_requests` even for an associated PR. The notifier requires
one matching same-repository PR targeting `main` and rechecks its current
state and marker. A `pull_request` needs the exact open PR head. A `push`
needs the merged PR's exact `merge_commit_sha` on `main`. The notifier checks
all comment pages for the exact signal before posting. Only a copy from the
authentic `github-actions[bot]` (numeric ID 41898282, type `Bot`) suppresses
it; an identical human, missing or wrong-identity copy does not. The line
uses the run's full SHA and actual conclusion, including failures.

```text
DXK-HEC-CI-COMPLETE v1 repo=<owner/repo> pr=<number> run=<id> attempt=<number> head=<sha> event=<pull_request|push> conclusion=<conclusion>
```

Verify the GitHub Actions sender, PR, run, attempt and SHA. Check the
required PR contexts against the exact head and base, then the sentinel at
the exact merge SHA. The comment grants no publication authority. Keep #78
open until the real main completion, comment, Director wake and independent
gate are verified.

**Missing wake.** Check the watched run ID, attempt and SHA first. Look for
the wrapper on the default branch at completion and a matching `workflow_run`.
If the notifier ran, check the exact PR association, opt-in marker and bot
comment. A successful job can exit without posting when eligibility changes.
If the comment exists, check the connector subscription for that PR and bot
sender, then the Director's scheduled fallback. Record the comment and wake
times separately. CI notifications run independently of local worker receipts.

## Private worker wake

For private work without a product PR, use a dedicated, independently
authorized private GitHub repository and an existing merged, closed PR.
Never post this signal in a public repository. Before launch, subscribe to
top-level comments on that exact PR, including bot comments. Record the
target, expected numeric GitHub actor ID, one emitter, attempt identity and
a fresh opaque signal ID (32 lowercase hex digits) in the private checkpoint.
Allocate one signal per attempt, independent of task data. Keep a single
bounded fallback scheduled after the deadline with time for delivery.

After [local handoff](#local-worker-handoff), run in the assigned worktree
with the same ledger. Supply the actual final HEAD and the assigned base.

```bash
devxkit event wake-private --repo "$REPO" --task "$TASK" --worker "$WORKER" \
  --base "$BASE" --head "$HEAD_SHA" --run-id "$RUN_ID" --signal-id "$SIGNAL_ID" \
  --target-repo "$TARGET_REPO" --target-pr "$TARGET_PR" --actor-id "$ACTOR_ID"
```

The default reads only. A processed `ready` or `blocked` notice must match
the exact attempt and current Git HEAD. Native `gh api` checks the account,
the private repository and the PR's base repository, number and merged
state. The scan requires a complete comment list matching the PR count.
Each request has a 10-second timeout. At most ten pages of 100 comments
are read, including the final short page. At 1,000 comments choose a fresh
authorized destination before launch.

The command returns compact JSON. Exit 0 covers `dry_run` (eligible),
`already_sent` (one exact match by the expected actor) and `sent` (confirmed
POST). Exit 1 covers `hold` for conflicting or incomplete evidence, including
a foreign or duplicate match, and `unknown` for an uncertain POST. Only with
explicit approval, repeat the command with `--apply` to recheck and send at
most one top-level comment. Its entire body is
`DXK-HEC-PRIVATE-WAKE v1 event=<signal-id>`. Keep the receipt and ledger local.

Use one emitter per attempt. Concurrent invocations can race between the
read and the POST. After `unknown`, re-read with the same arguments without
`--apply` and reconcile delivery before any new decision. The Director checks
the sender and checkpoint, deduplicates by comment ID and attempt, then
reads the actual receipt and verifies the checkout and checks. The signal
grants no authority and carries no result or CI evidence.

## Hosted completion

For hosted completion, use `devxkit delivery gate --pr N --wait --max-attempts 10 --interval 30`
while connected. On an already-merged PR this can wait for a reported pending
sentinel at the exact merge SHA within the same budget as required PR checks.
Missing or unverified evidence stops with HOLD. This read-only wait reports
evidence to the active caller and grants no integration or publication authority.
For a long CI run with a known duration, set an explicit deadline and, before
disconnecting, one durable scheduled check bound to the same run and attempt
(see [final gate](runbooks/final-gate.md#resume-hosted-validation-without-the-workstation)).
A PR notification is not workflow completion.

## Event identity and idempotency

The event ID is `sha256(source | repo | identity | state)[:32]` — a pure
function of the source, repository scope, stable identity and observed state.
It contains no timestamp, so replaying the same source data always produces
the same event ID and dedupes (insert only when new). Re-observing an existing
event updates `last_seen_at` and never resets its status: a processed event
stays processed, so poll, replay and process restart are idempotent. GitHub
repository scopes are lower-cased and resolved from explicit `--repo` values
or an anchored strict origin parse (`https://github.com/`, `git@github.com:`,
`ssh://git@github.com/` URLs only — never a substring match). Local evidence
uses the private `local:{repo-key}` scope of this worktree.

## Ledger and checkpoints

Default location:
`${XDG_STATE_HOME:-~/.local/state}/devxkit/events/<repo-key>/ledger.db`,
outside the worktree (an in-worktree `--ledger-dir` is refused). Directories
are `0700`, the database and its rollback journals are `0600`, owned by the
current user; SQLite is opened under a private umask, and pre-existing
foreign-owned, special, symlinked or group/other-accessible files (including
ledger-adjacent files) are refused before connecting. `status` and dry-run
dedupe open the ledger read-only (`mode=ro`); an unsafe or incompatible
ledger is refused even in a dry run, never reported as "all new".

Checkpoints are keyed by `(source, repo)`, so multi-repository polls record
one row per source scope and never overwrite each other; poll totals are
aggregated across outcomes without double counting.

Ledger schema is version 2 (`meta.schema_version`). There is no migration
from the unreleased schema-1 candidate: an incompatible ledger is refused
explicitly; remove it or choose a fresh `--ledger-dir`.

Every recorded state change is an explicit `BEGIN IMMEDIATE` transaction:

- one transaction per poll upserts all events and checkpoints (atomic pass);
- one transaction per processed event (crash-safe per-event outcomes), and
  every status transition is guarded to act only while the row is still
  `pending`, so concurrent retries never clobber a settled outcome;
- unexpected handler failures count bounded attempts (`--max-attempts`,
  default 3) and park the event as `error` with the exact reason.

## The built-in handler

One handler exists. It maps `(source, state)` to a recorded action label and
writes the action with the exact source evidence into the ledger:

| Event state | Action | Actionable |
|-------------|--------|------------|
| `github-actions completed:success` | `ci_green` | yes |
| `github-actions completed:failure/timed_out/cancelled/startup_failure/action_required` | `ci_failed` | no |
| `github-actions completed:neutral/skipped` | `ci_recorded` | no |
| `github-actions completed:unknown` | `ci_unknown` | no |
| `task-inventory ready` | `task_ready` | yes |
| `task-inventory blocked` | `task_blocked` | no |
| `task-inventory unknown` | `task_unknown` | no |
| `local-ci pass` | `local_gate_pass` | yes |
| `local-ci fail/timeout/drift` | `local_gate_fail` | no |
| `local-ci cancelled` | `local_gate_cancelled` | no |
| `worker-receipts pass` | `worker_reported` | no |
| `worker-receipts fail` | `worker_failed` | no |
| `worker-receipts ready` | `worker_ready_reported` | no |
| `worker-receipts blocked` | `worker_blocked_reported` | no |

"Actionable" means the record is a positive input for the Director's explicit
review — nothing is ever executed automatically. The handler never merges,
pushes, comments, launches a process, edits GitHub or starts anything else.
Worker receipts are deliberately non-actionable: verifying a worker's claim
(exact-head CI review, worktree inspection, task reconciliation) is a separate
Director step. A legacy receipt that contradicts a processed legacy one — a different head
for the same task, or the same head with a different reported result — is
parked as an explicit `head_conflict` / `result_conflict` error for
reconciliation instead of being recorded as a second outcome. An incomplete
task-inventory snapshot (cycles, truncation, unreadable or inconsistent
dependencies) makes the source outcome an error and suppresses every `ready`
state from that snapshot.

## Bounds

Per-request `--timeout` (default 30 s, max 120 s); `--max-runs` per repository
(default 20, max 100, one GET page); `--max-issues` (default 500) and
`--max-dependency-calls` (default 100) as in the task engine; at most 5
`--receipt` files of 64 KiB each; `--max-events` processed per run-once
(default 50, max 500); `--max-attempts` (default 3, max 10); at most 5
`--repo` repositories (lower-cased, deduplicated). Titles and evidence
strings are capped. `--dry-run` performs the whole read and reports dedupe
against an existing ledger but writes nothing — no directory or file is
created.

## What a recorded event means

It means one native source reported this identity in this state with this
evidence at poll time, and the ledger has preserved that fact exactly. It
does **not** mean a hosted required check passed (see
[local CI](local-ci.md)), that a task may be started (readiness is a planning
signal, and only from complete snapshots), that a worker's claim was
verified, or that any merge, release or publication decision has been made.
The Director still reviews exact-head CI before integration
([final gate](runbooks/final-gate.md)).

## Limits

- `gh` resolves its own authentication; no credentials are read by DevXKit.
- GitHub reads need network and repository access; a failed read is an
  explicit per-source error, never silence.
- The ledger is private local state for one machine, user and worktree
  (`repo-key`); it is not tamper-proof against the same uid.
- The worker-receipt conflict scan is bounded to the most recent 1000
  processed receipts per repository.
- No subscription, webhook or cron exists. Each bounded wait or poll is invoked
  explicitly by a human or authorized command.
- Receipt files are accepted only from the current user with owner-only
  permissions; a receipt written by another uid or a world-readable file is
  refused, which also means receipts must be produced by the same account
  that runs the poll.
