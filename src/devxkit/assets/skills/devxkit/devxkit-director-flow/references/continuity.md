# Continuity and recovery (private checkpoint)

An authorized scheduled check can wake a Director. Timing varies. A local
receipt reaches an attached waiter through stdout. For a disconnected Director,
keep **durable, private evidence that a later session can re-read**.

## Private checkpoint

Keep one owner-only JSON file (`0600`, in a `0700` directory outside every
worktree, e.g. under `${XDG_STATE_HOME:-~/.local/state}/devxkit/director/`),
rewritten atomically (temp file, fsync, rename). Contents, all exact and none
inferred:

- authorization: repositories, agents allowed, commit/push/PR/merge/release/
  install/cleanup rights, stop boundary
- stable release and merged `main` SHA; active issue, branch, worktree path
- active agent identity: worker name, provider, model and session ID
- for personal Herdr-first opt-in: App machine, space, Capacity task tab and
  central terminal IDs, actual reported agent and state, and any approved
  fallback with its evidence gap
- for legacy TUI opt-in: canonical Herdr server session (name or `default`
  and how it was selected) and observer workspace/tab/pane
- active process identity: `pid:starttime` (plus boot id) and its cwd, or
  `null` when no process is running
- phase and the exact next gate (what evidence closes it)
- true UTC deadline, scheduled check ID and `scheduledFor` if available,
  active waiter process and session identity,
  and for hosted CI the repository, PR, head, base, run ID and attempt
- before merge, the selected sentinel name, any explicit override and the
  declared app pin (or unknown), with provenance from committed
  `.project.toml` or the authoritative workflow/check. Record the revision
  or check identity and compare the name with the premerge gate JSON.
- assigned base, reviewed HEAD (full SHAs), unique run ID, private attempt
  directory, receipt path and separate completed check/artifact paths
- for an authorized private worker wake, the independent private repository,
  merged PR, expected actor ID, single emitter, preassigned 32-digit lowercase
  hex signal ID and subscription confirmed before launch. Schedule the bounded
  fallback after the deadline with a delivery margin. Match the wake to the
  checkpoint and re-read the receipt. Track hosted CI separately.
- pending tasks and their dependency order
- last-updated timestamp

It holds no tokens, transcripts, prompts or raw tool payloads. Update it
*before* starting a worker and *after* each verified gate; a stale checkpoint is
a hypothesis to re-verify, not a fact.

## Recovery after an interrupted session

Re-read, in this order, and trust only what is re-proven:

1. Checkpoint → what was intended.
2. Git: `git rev-parse HEAD`, branch, `git status`, worktree list. Compare with
   the reviewed HEAD; any difference is an explicit finding.
3. Process identity: `devxkit route status` and `devxkit agent status`. A
   writer is live only when `pid` and `starttime` (and cwd/provider) match; a
   missing, reused or zombie pid means the recorded writer is gone; an
   unreadable entry means **unknown → HOLD**.
4. Exact-head local CI: `devxkit ci status` (evidence must name the current
   HEAD, tree and config) and, when authorized, hosted checks for that SHA.
5. Event evidence: follow DXK `docs/events.md#local-worker-handoff`.
   The worker writes the private receipt with `devxkit event write-receipt`
   in a unique 0700 attempt directory outside the checkout (see DXK
   `docs/events.md#local-worker-handoff`) and submits it with
   `devxkit event run-once --source worker-receipts --receipt "$RECEIPT" --json`.
   The Director uses `devxkit event wait-receipt --repo OWNER/REPO --task N
   --worker NAME --base SHA --run-id ID --head SHA --timeout 120 --json`
   in the same worktree and ledger, binding the known current HEAD (if still
   unknown at start, verify it on receipt before acceptance). Keep richer
   check outputs separate; use fresh build/output paths per attempt and bind
   validation to expected current HEAD. A receipt is a self-report requiring
   independent verification of Git, checks and writer closure. Local wait
   returns local stdout.

While attached, use one bounded native wait for the exact attempt. For CI,
verify the run ID, attempt and head with `gh run view` before and after
`gh run watch RUN_ID --repo OWNER/REPO --exit-status`, bounded by the
remaining time. Before yielding with pending work, arrange one durable
authorized scheduled fallback if available. Keep the original deadline.

On any wake, read actual UTC now (for example `date -u +%FT%TZ`) and record
it beside `scheduledFor` in UTC. Subtract `scheduledFor` from now and retain
the sign. For example, +295 seconds is 4m55s late and −248 seconds is
4m08s early. Record missing schedule metadata as unknown. Calculate remaining
seconds as max(0, deadline minus now) and bound any wait by that time.

A process or session transport timeout leaves the native exit unknown.
Re-read the exact process, session and ledger or CI state before deciding.
Only a confirmed native exit 124 means the wait timed out. The task outcome
still requires fresh evidence. Keep one active waiter and reuse the single
scheduled fallback. If waiter identity is uncertain, report HOLD.

Re-read the checkpoint and current evidence above. If early,
preserve the active waiter, worker, CI and artifact. Use the remaining time
only for an outstanding wait with no active waiter. If late, resume the exact
gate from current evidence. A still-pending gate past its deadline is HOLD.
Confirm completion against the recorded identities before advancing.

Under the personal Herdr-first opt-in, re-verify the visible central terminal
and actual native Agents status before resuming implementation. Record HOLD
if either is unverified and require explicit operator approval for a headless
fallback.

Then decide: continue, hand off, or HOLD. Never start a second writer to "see
what happens", and never transfer a worktree while the previous write-capable
process may still be running.

## Routing and ownership commands

- `devxkit route plan` ranks declared providers from installed-CLI and quota
  evidence (unknown/stale quota is never claimed available; no paid fallback).
  It launches nothing and creates no reservation.
- `devxkit route claim` (dry run by default) records the one writer of a
  worktree after verifying its live process identity, exact cwd, exact checkout
  and HEAD; `route handoff` transfers only when the previous process is proven
  gone, preserving dirty evidence and never resetting or stashing.
- A reservation is cooperative private state. It makes a duplicate writer
  visible and refusable; it is not task PASS and not an OS lock.
