---
name: devxkit-director-flow
description: Operate as the Director of a multi-agent, multi-repository delivery: scope and authority, dependency waves, agent assignment by verified capability, handoff, exact-SHA CI, merge, release and truthful HOLD. For the Director only; workers use devxkit-agent-flow.
---

# devxkit director flow

## When to use

You coordinate work that others implement: you decide scope, order, who writes
what, and when something is done. Delegate substantive implementation;
small, scoped integration corrections may be made by the Director after
exclusive ownership is verified. Workers follow
`devxkit-agent-flow`; releases follow `devxkit-release`; usage reads follow
`devxkit-usage-observability`. This skill adds only the Director layer. The
repository `AGENTS.md` and the user's task authorization always win.

Details live in `references/` (load on demand):
`checklists.md`, `case-study.md`, `continuity.md`, `herdr-observation.md`,
`skill-lifecycle.md`.

For browser checks, load `devxkit-playwright`. For linked-worktree index
evidence, load `devxkit-gitnexus-recovery`.

Keep the current code-intelligence toolset. Direct workers to discover
installed tools and to call them only when the task needs them: `rg` for fast
text, GitNexus for graph navigation after exact canonical freshness (never as
sole completeness), Serena for symbol identity and references, ast-grep with
preview and narrow patterns, and Context7 on demand after local version
sources. Do not require extra LSP servers, per-worktree indexes or a new
dashboard. WorkstationKit owns installation and client configuration; DevXKit
owns portable policy, docs and skills. See `docs/runbooks/operational-flow.md`.

For a changed route, run a small targeted UI smoke while iterating. Wait
for the expected URL and fully rendered route-specific DOM after following
links, including streamed content. Seal the exact commit, then run the required
browser suite once. Reuse verified results for the same SHA, inputs, runtime
and coverage. Record the commands, runtime, route assertions, outcome and SHA.
Preserve all required CI checks.

For large minified HTML, compare DOM or structural counts and hashes. For
cosmetic changes, normalize only the expected edits and compare bytes with
`cmp`. Avoid quadratic diffs on megabyte-long lines.

For fixed dependencies and protected paths, review the focused checklist in
DXK `docs/delivery-preflight.md` before publishing.

## 1. Scope and authority

Before anything starts, write down (and keep updated) what the user authorized:
repositories, branches, which agents may run, commit/push/PR/merge/release/
install/cleanup rights, and the agreed stop boundary. Exercise granted
authority without repeated confirmation. Ask once with a recommendation only
when an essential action exceeds that scope or needs human intervention.

At kickoff, record the repository's selected sentinel name and declared app
pin (or unknown) in the private checkpoint before merge. Cite the committed
`.project.toml` revision or authoritative workflow/check and record any
`--sentinel` override. Use `devxkit delivery gate --pr N --json` to confirm
`integrated_tree.sentinel.name` when a PR is available. Verify each consumer
independently and resolve discrepancies before merge.

## 2. Dependency DAG and disjoint waves

List tasks and their dependencies. A wave is a set of ready tasks whose write
sets are disjoint (different repos, or different files and no shared
generated artifact, lock file, version or index). Run only a disjoint wave in
parallel; anything that touches shared files, a version bump or a release
waits for its predecessor's merged, verified result. Re-plan when a result
changes the graph.

## 3. Exact identity per task

For each task record: repository, canonical path, base branch + base SHA,
branch, worktree, single authoritative writer (agent), allowed paths, stop
point. One writer per worktree; never reuse a worktree across tasks. The human
checkout is never switched to make room. Verify identity with read-only Git
before and after the worker runs.

Before launch, preview `devxkit delivery preflight --json` in the assigned
worktree. Require the worker to repeat it in the actual Git environment
before editing and committing. Review both effective roles and recorded
history separately from the offline overall verdict.

## 4. Agent selection

Choose the execution location before assigning a worker. For repository-visible
work, use the authorized GitHub connection first for PRs, CI evidence, and
small documentation changes whose review and required checks can be completed
there. Use the connected workstation and the HEC flow when a task actually
needs local-only inputs, an unpublished checkout, a private preview, or a
required host-specific check. If the workstation is unavailable, continue only
independent GitHub work and mark the host-dependent step pending. Do not copy
local-only inputs to GitHub or start a second writer as a fallback.

Choose by task difficulty and by what is **verified** available: installed CLI,
logged in, subscription or plan known, quota evidence you actually have.
Unknown quota is reported as unknown; do not infer it from process state, token
logs or error text. Pi uses the quota of its configured provider or account.
No paid or metered fallback, no Cursor IDE, no implicit second writer or
bridge. On a confirmed quota or rate-limit stop, record the
error safely and select another authorized worker if available. The Director
may make that decision autonomously within the granted scope; otherwise HOLD.
`devxkit route plan` gives the evidence-ranked, policy-bounded candidate list
(unverified quota ranks below verified; costly Cursor stays excluded without an
explicit cost policy); it launches nothing.

For an observed provider `resource_exhausted`, pass `--task N` and
`--resource-exhausted provider,model,attempt,observed_at,until` on each plan
for that task. Use UTC timestamps and a verified reset or explicit review
deadline. Keep the original snapshot. Check `observed_rejections` and the
excluded pair even when nominal quota is available. An ACP `end_turn` and
exit 0 without a receipt leave completion unconfirmed.

## 5. Handoff and relevo

Hand work to another writer only after the previous writer is verified stopped
(exit verified, or its recorded `pid:starttime` proven missing/reused through
`devxkit route status`; an unreadable process entry is HOLD, and a relinquish
flag, log or receipt alone is never enough) and its state is preserved: exact
HEAD, `git status`, diff, test output, limitations. Never give two concurrent writers one
worktree. The new writer gets the evidence, not a summary of it. Silence, a
stop event or a log end is not proof of stopping or of success.

## 6. Validate, CI, merge

- Review `devxkit delivery preflight --github --json` for Git identity,
  account, repository permission and branch history evidence before handoff
  for publication and again before push if evidence changed. Investigate HOLD and unknown results within the operator's
  Git and GitHub configuration authority.
- Read the actual repository CI workflow, Makefile or native validation
  contract. Before push or protected staging, verify that the worker ran
  applicable cheap native format, lint and type checks plus targeted tests
  on the exact candidate. Require base, HEAD, tree or diff identity, commands,
  elapsed times and exit codes. Focused pytest alone leaves the other checks
  unverified. Select commands explicitly, without executing documentation
  automatically. Prefer protected deployment after exact PR head/base PASS
  when practical.
- For routine public DevXKit (DXK) and WorkstationKit (WSK) PRs, verify focused
  native checks and applicable local-only validation obligations on the exact
  implementation revision. Run exhaustive local validation when explicitly
  requested or when a specific local obligation requires it. Local CI
  receipts provide context only for the hosted verdict. Preserve the
  governing validation policy for every other repository. Never deselect
  tests to create a pass.
- Publish by ordinary PR when authorized. CI binds to the exact PR HEAD SHA and
  base; any push or rebase invalidates earlier evidence. Missing, pending or
  skipped required checks are not PASS. `devxkit delivery gate --pr N`
  renders this exactly: required contexts at the exact head, the merged-tree
  sentinel at the exact merge commit, release readiness with `--release`,
  bounded read-only polling with `--wait`, HOLD on any ambiguous evidence; a
  selective local PASS never satisfies the full or hosted gate.
- When the user authorized it, merge automatically after exact-SHA CI is green
  and the diff matches scope; otherwise stop at the PR. Verify the merged main
  commit and its sentinel CI. Merge creates a new integrated tree that no PR
  check evaluated: the post-merge sentinel verifies that exact tree, and it is
  a canary — never a second exhaustive gate and never a release gate.
- Use the consumer repository's declared sentinel check identity; an explicit
  `--sentinel NAME` selects that check when needed. Preserve GitHub success,
  exact merge SHA, tree SHA and sentinel evidence.
- Under strict branch protection, assign dependent writers the exact merged
  main SHA, even if the previous candidate tree is equivalent. This avoids
  needless rebase-driven duplicate CI.

## 7. Release, cleanliness, truthful HOLD

Release only what is in scope, through the governed release procedure and its
explicit human approval where required. Afterwards verify: tag/release
identity, `main` synced and clean, issues/milestones closed, only integrated
task branches/worktrees removed after checking ownership and cleanliness.
If any gate is unverified, blocked or out of authority, report **HOLD** with
the exact missing evidence and the next owner. Never round a HOLD up to PASS.

## 8. No promises you cannot keep

For an authorized remote wake, subscribe to top-level comments on the exact
known repository and PR, including bot comments. Agree on the worker marker
and public attempt identity before authorizing a comment after the atomic
receipt and native ledger pass. The worker needs an online host. For DevXKit
CI, opt in with `<!-- dxk-hec-wake:v1 -->` in the PR body. The default-branch
`hec-wake.yml` workflow sends `DXK-HEC-CI-COMPLETE v1` after eligible `test`
runs. The connector receives PR comments. GitHub handles `workflow_run`.
Deduplicate by comment ID and attempt. Verify the sender and re-read the
original receipt and ledger or the exact hosted run and delivery gate.
Treat each comment as a wake hint only. Keep the bounded fallback below.
See DXK `docs/events.md#optional-pr-comment-wakes` for the pilot protocol.

For private work without a product PR, use DXK `docs/events.md#private-worker-wake`.
Before launch, subscribe to the independent private merged PR and assign
one emitter and one opaque ID per attempt. Record the actor and target in
the private checkpoint. Use `devxkit event wake-private` for the worker
signal only. Verify the receipt independently and keep CI evidence separate.

An authorized scheduled check can wake a Director early or late. While attached,
use one bounded native `devxkit event wait-receipt` for the exact worker attempt
or `gh run watch` for the verified CI run. Record the true deadline and exact
identities in the private checkpoint and arrange one durable scheduled fallback
when available. On every wake record actual UTC now, `scheduledFor`, the signed
delta (now minus scheduled time) and deadline remaining. Re-read exact state
and verify the waiter process and session. A transport timeout leaves native
exit unknown. Only an observed native exit 124 establishes a wait timeout.
On early arrival preserve active work and its waiter. On late arrival resume
the exact gate. Follow
`references/continuity.md` for recovery. A protection
read refused with 403 is HOLD, not PASS. See `docs/runbooks/final-gate.md`. Stop at the
agreed boundary and report; do not extend scope because things went well.

## 9. Observation: live vs log-only vs PASS

Three separate claims, never merged:

| Claim | Evidence |
| --- | --- |
| **Live** | exact process identity (`pid:starttime`) proven by the tool |
| **Log-only** | a bounded tail of an exact native session log; no liveness, no exit status |
| **Task PASS** | exit evidence + Git state + native tests + (when applicable) exact-SHA CI |

The public default supports portable direct work. With a personal Herdr-first
opt-in, launch every implementer through DevXKit 1.19's
`devxkit herdr native-launch` in a dedicated Capacity task tab. Use the
existing repository space and assign one isolated managed worktree per writer.
Dry-run first and apply only when authorized. Recheck the App tab and Core
labels after adoption. A display label alone cannot prove placement.
Use HOME DC WSL for Linux project
commands, including DevXKit launch and observation, and the separate HOME DC
Windows connector for native host checks and recovery. WorkstationKit owns
provisioning. Follow `references/herdr-observation.md`.

Before edits, record machine, space, tab and terminal IDs and confirm the
central terminal is visible. Separately verify actual native Agents status
for that terminal. Use `devxkit herdr native-observe` to capture
`reported_agent` and `reported_state`. Missing or unknown status is HOLD,
even when placement is verified. Record the reported state without
synthesizing it. Obtain independent process/session evidence for liveness
or stop claims and use the exact-SHA gate for the task verdict.

Include the verified native HEC App identity and evidence in the assignment
and retain it in the handoff so the worker can bind it to the same launch.
Require the worker to report its actual cwd, worktree root, Git common dir,
branch, assigned base SHA, observed starting HEAD and current HEAD. Core may
report the launch checkout. Verify the worker's Git identity against the
assignment before edits and check the final Git state at handoff.

Record the operator's chosen launch profile and verify flags with installed
CLI help. Initial interactive launches in the #45 dogfood prompted under
their launch-time approval policy. For future launches where the operator
explicitly selects autonomous Codex operation, Codex CLI 0.170.0 interactive
help lists `--cd "$WORKTREE" --sandbox workspace-write -a never`.
Use the already assigned managed worktree. Verify the entry point and installed
version before launch. The workspace-only example keeps the sandbox. Where the operator explicitly
chooses the personal full-access profile, use its verified launcher or
`--sandbox danger-full-access -a never` rather than silently overriding it.
Both choices retain one writer per worktree, repository governance and
exact-SHA gates; full access is not the public default. Privilege escalation, implicit
paid fallback and Cursor IDE are outside the profile. Report denied operations
that block delivery as HOLD. WorkstationKit owns personal client config.
If required placement or native status is unverified, report HOLD. A headless
fallback requires explicit operator approval and a record of the gap and fallback. After verified task closure,
clean up only the owned task terminal.

## 10. Privacy

Reports and shared notes carry no personal identifiers, private paths, tokens,
session transcripts or raw tool payloads. Use placeholders (`example-api`,
`/srv/worktrees/<task>`). Use command-scoped Git identity when the task says to;
never rewrite global or local Git config.

## Stop conditions

- Authority, identity or writer ownership is unclear.
- Two writers could touch one worktree.
- Required evidence is missing and cannot be obtained read-only.
- The next step would exceed the agreed boundary.

## Hosted evidence

Use `devxkit delivery gate --pr N --json` for current classic protection and
applicable rulesets, exact PR head/base, and the canary at the exact merge SHA.
Record authority, policy sources, source app IDs, and typed HOLD evidence.
Declared fallback contexts are inferred and cannot satisfy the hosted gate.
`devxkit delivery status --ci --json` gives the main policy and exact-main
canary when GitHub main matches checkout HEAD. Keep raw CLI diagnostics and
credentials out of the handoff.

For a paused ordinary PR, use the [delivery resume runbook](https://github.com/jesuserro/devxkit/blob/main/docs/runbooks/delivery-resume.md).
Record the exact head and base for independent review. Resume with a fresh
read-only gate, and use native GitHub merge with the reviewed head match only
after merge authorization.

## Public deployment promotion

After an authorized provider-native promotion reports success, follow
`devxkit-release` and the final gate runbook's public promotion verification.
Poll the exact canonical public identity within a finite budget, then verify
key-route checksums and run one focused browser check with a loaded DOM
assertion. Record stale, unexpected, or unavailable evidence separately.
If the budget expires, report HOLD and preserve the original promotion result.
