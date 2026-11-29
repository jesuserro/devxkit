# Bounded durable event ledger (`devxkit event`)

`devxkit event` consumes existing evidence through interfaces that already
exist in DevXKit and records durable, deduplicated events in a private
owner-only SQLite ledger. It is deliberately **not** a generic event framework,
message bus or daemon: there is no loop, no scheduler, no plugin registry and
no shell handler. One invocation is one bounded pass that terminates.

## Commands

| Command | Effect |
|---------|--------|
| `devxkit event poll [--repo OWNER/REPO]... [--source NAME]... [--receipt PATH]... [--branch NAME] [--max-runs N] [--max-issues N] [--max-dependency-calls N] [--timeout S] [--evidence-dir DIR] [--ledger-dir DIR] [--dry-run] [--json]` | Read every enabled source once and record new events. |
| `devxkit event run-once` (same options) `[--max-events N] [--max-attempts N]` | Poll, then process pending events through the single built-in handler, one transaction per event. |
| `devxkit event status [--ledger-dir DIR] [--max-events N] [--json]` | Read-only ledger snapshot: counts, checkpoints, recent events, explicit errors. |

Exit codes: `0` complete, `1` a source read failed, a source reported an
explicit problem (malformed evidence, conflicting head) or an event was parked
as an error, `2` refused or usage error (nothing was recorded).

## Sources

Sources are selected with repeatable `--source`; the default is all four. Every
source reads through a native interface DevXKit already owns:

| Source | Native interface | Event identity | Event state |
|--------|-------------------|----------------|-------------|
| `github-actions` | `gh api --method GET /repos/{repo}/actions/runs` (single page, bounded) | `run:{id}:{attempt}` | `completed:{conclusion}` |
| `task-inventory` | the read-only task engine (`GET /issues`, native dependencies) | `issue:{number}` | readiness `ready` / `blocked` / `unknown` |
| `local-ci` | exact local CI evidence (`devxkit ci`, `schema_version: 1`) | `run:{run_id}` | `pass` / `fail` / `timeout` / `drift` |
| `worker-receipts` | explicit `--receipt` JSON files (max 5, 64 KiB each) | `{worker}#{task}@{head}` | `pass` / `fail` |

Completion is only ever explicit:

- A hosted run is an event only when GitHub reports `status: "completed"`
  with a conclusion; queued, in-progress and unknown conclusions are counted
  `non_terminal` and never become completion events. Logs, process exits and
  silence are never interpreted.
- Local CI evidence is an event only when it is `state: "complete"` at an
  exactly matching head (`expected_head == head == final_head`). A moved head
  is an explicit `head_conflict` problem and produces no event; an interrupted
  run (`state: "running"`) is non-terminal and produces no event.
- A worker receipt becomes an event only if its exact identity verifies:
  `schema_version: 1`, restricted worker name, valid `owner/repo`, positive
  task number, full 40-hex head SHA, explicit `result` and timestamps.
  Anything else is a `malformed_receipt` problem. Receipts are the only worker
  completion signal; nothing is inferred from agent logs or process status.

## Event identity and idempotency

The event ID is `sha256(source | repo | identity | state)[:32]` — a pure
function of the source, repository scope, stable identity and observed state.
It contains no timestamp, so replaying the same source data always produces
the same event ID and dedupes (`INSERT` only when new). Re-observing an
existing event updates `last_seen_at` and never resets its status: a processed
event stays processed, so poll, replay and process restart are idempotent.
GitHub repository scopes are lower-cased; local evidence uses the private
`local:{repo-key}` scope of this worktree.

## Ledger and checkpoints

Default location:
`${XDG_STATE_HOME:-~/.local/state}/devxkit/events/<repo-key>/ledger.db`,
outside the worktree (an in-worktree `--ledger-dir` is refused). Directories
are `0700`, the database and its rollback journals are `0600`, owned by the
current user; SQLite is opened under a private umask, and pre-existing
foreign-owned, special, symlinked or group/other-accessible files are refused.

Every recorded state change is an explicit `BEGIN IMMEDIATE` transaction:

- one transaction per poll upserts all events and checkpoints (atomic pass);
- one transaction per processed event (crash-safe per-event outcomes);
- unexpected handler failures count bounded attempts (`--max-attempts`,
  default 3) and park the event as `error` with the exact reason.

`checkpoints` records the last poll time, outcome and detail per source;
`status` shows them. The `events` table itself is the processing checkpoint:
`pending` → `processed` (or `error`) with attempts, action and action evidence.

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
| `worker-receipts pass` | `worker_completed` | yes |
| `worker-receipts fail` | `worker_failed` | no |

"Actionable" means the record is a positive input for the Director's explicit
review. The handler never merges, pushes, comments, launches a process, edits
GitHub or starts anything else. A second verified worker completion for the
same worker+task at a **different** head contradicts a processed one; the
handler parks it as an explicit `head_conflict` error for reconciliation
instead of recording a second completion.

## Bounds

Per-request `--timeout` (default 30 s, max 120 s); `--max-runs` per repository
(default 20, max 100, one GET page); `--max-issues` (default 500) and
`--max-dependency-calls` (default 100) as in the task engine; at most 5
`--receipt` files of 64 KiB; `--max-events` processed per run-once (default
50, max 500); `--max-attempts` (default 3, max 10); at most 5 `--repo`
repositories. Titles and evidence strings are capped. `--dry-run` performs
the whole read and reports dedupe against an existing ledger but writes
nothing — no directory or file is created.

## What a recorded event means

It means one native source reported this identity in this state with this
evidence at poll time, and the ledger has preserved that fact exactly. It does
**not** mean a hosted required check passed (see [local CI](local-ci.md)), that
a task may be started (readiness is a planning signal), or that any merge,
release or publication decision has been made. The Director still reviews
exact-head CI before integration ([final gate](runbooks/final-gate.md)).

## Limits

- `gh` resolves its own authentication; no credentials are read by DevXKit.
- GitHub reads need network and repository access; a failed read is an
  explicit per-source error, never silence.
- The ledger is private local state for one machine, user and worktree
  (`repo-key`); it is not tamper-proof against the same uid.
- The worker-receipt conflict scan is bounded to the most recent 1000
  processed receipts per repository.
- No subscription, webhook, cron or follow-up polling exists in v1.5; every
  pass is invoked explicitly by a human or authorized command.
