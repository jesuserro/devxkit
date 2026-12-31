---
name: devxkit-agent-flow
description: Carry out a Director-scoped task with one worker in a managed worktree, validate it, and hand back exact evidence for CI and publication decisions. Works for Codex, Claude, OpenCode, Cursor CLI (explicitly assigned), and any explicitly selected agent backend.
---

# devxkit agent flow

## When to use

Use for Director → worker → managed-worktree implementation and handoff across
repositories. Read the consumer repository's `AGENTS.md`, project skills and
validation contract first; this recipe does not replace their authority rules.
ChatGPT is the Director, with Desktop Commander or authorized CLI access.
DIL is frozen historical compatibility: no issue-backed slice, callback,
Delivery Pack or Herdr bridge is required for ordinary direct work.

This skill is agent-agnostic: Codex, Claude, OpenCode, and Cursor CLI (explicitly assigned)
are all valid workers when explicitly assigned. Do not switch agents or start a
fallback worker without Director authorization.

## Agent selection and relevo

The Director assigns exactly one authoritative worker for the task. Accept the
assignment as-is; do not:

- Start a second worker "just in case".
- Fall back to a paid/model-specific backend to bypass quota or errors.
- Launch the Cursor GUI or IDE autonomously.
- Infer account, shared-wallet, or model-specific limits from process status.

If the assigned worker is unavailable, misidentified, or hits a hard stop, pause
and reconcile with the Director. `RUNNING` in a process table only means a
process exists; it does not mean the worker is busy, idle, or safe to interrupt.

For browser checks, load `devxkit-playwright`. For linked-worktree index
evidence, load `devxkit-gitnexus-recovery`.

For a changed route, run the focused browser test first while iterating. Wait
for the expected URL and fully rendered route-specific DOM after following
links, including streamed content. Seal the exact commit, then run one full
browser/public profile smoke when required. Record the commands, runtime,
route assertions, outcome and SHA. Preserve all required CI checks.

## Read-only preflight

The public default supports portable direct work. With a personal Herdr-first
opt-in, accept the Director's assignment through DevXKit 1.19's
`devxkit herdr native-launch` in the existing repository space and dedicated
Capacity task tab. Before edits, confirm visible central terminal placement
and genuine native Agents status separately with the Director. Record the
machine, space, tab and terminal IDs and the App-reported agent and state.
Use the Director's verified native HEC App evidence when supplied for the same
assignment, and repeat that identity and verification source at handoff.
Report HOLD for missing or unknown required evidence. A headless fallback
requires explicit operator approval and a record of the gap and fallback.

Use HOME DC WSL for Linux project commands. HOME DC Windows is a separate
connector for native host checks and recovery. WorkstationKit owns provisioning.
The App space folder and Core terminal cwd can reflect the launch checkout.
Verify your actual shell cwd and Git identity, compare your starting HEAD to
the assigned base or continuation SHA before editing, and report the current
HEAD at handoff. Process identity requires independent process/session evidence.
Task closure requires the repository's exact-SHA gate.

Use the operator-selected launch profile. Under an autonomous profile,
keep the existing sandbox and governance, and report a permission blocker
as HOLD without privilege escalation.

In the assigned worktree, record:

```bash
pwd
git rev-parse --show-toplevel
git rev-parse --path-format=absolute --git-common-dir
git branch --show-current
git rev-parse HEAD
git status --short
git worktree list --porcelain
devxkit agent preflight --local-only --json
```

A blank branch means detached HEAD; report it explicitly. Work in the exact
managed worktree assigned by the Director. If none exists, use the native
worktree mechanism of the assigned agent; do not switch the human checkout to
make room. Do not pull, stash, reset or clean another worktree. Preserve
pre-existing changes and record the starting diff. `preflight` describes
identity; it does not reserve a workspace, grant mutation rights or prove
another writer is absent.

Use `devxkit delivery preflight --json` for redacted Git identity and tool
evidence before implementation and before committing in the Git writer's
environment. Repeat before push with `--github` when read-only GitHub contact
is in scope. Check both effective roles and recorded history separately.
Report HOLD or unknown with the check reasons. Identity and account
configuration remedies belong to the operator.

## Implementation and Git writers

Confirm one authoritative writer for the task from the Director's assignment.
Before editing, check worktree/branch identity against that assignment. Separate
worktrees isolate files and indexes but still share refs and repository metadata.
Before any authorized branch, commit, push or other Git mutation, recheck HEAD,
branch, status and worktree reservations. If another writer or unexpected changes
appear, stop the conflicting action and reconcile with the Director. Do not
remove Git lock files, force an update or start a competing worker to recover.
Read-only inspection can continue where it does not race the affected operation.

Make the smallest change that meets acceptance, with deterministic regression
checks where appropriate. Use repo-native commands and existing tools. Do not
launch Cursor (CLI or IDE) by default. Do not start Herdr, FirstMate, Treehouse,
a bridge, watcher or another agent as an implicit dependency. An explicitly
selected orchestration workflow uses its own instructions; this skill neither
starts it nor promises automatic fallback or remote delivery.

## Code intelligence tools

Discover installed tools with `devxkit agent capabilities --json` and the
backend's native MCP list. Discovery does not require calling every tool on
every task. Prefer `rg` for fast text search and one-off lookups. Use GitNexus
for graph, architecture or blast radius only after exact canonical index
freshness for the assigned base; the graph is baseline evidence and is not
sole completeness. Use Serena when symbol identity, references or a scoped rename
matters. Use ast-grep for structural repetitive transformations: preview a
narrow pattern, inspect collisions, then validate with tests. Use Context7 on
demand for upstream documentation; inspect local version sources first when
they answer the question. Do not add extra LSP servers or per-worktree
GitNexus indexes. WorkstationKit owns installation and client configuration.
See DXK `docs/runbooks/operational-flow.md` and `docs/gitnexus-operations.md`.

## Tool events, process status, and completion evidence

When an agent backend emits JSON tool events (e.g., OpenCode), read only the
structured metadata needed for the handoff: tool name, invocation count,
completion/exit status, and duration if provided. Do not include raw tool
payloads, credentials, prompt text, or model outputs in the handoff.

Process status is evidence, not a verdict:

- `RUNNING` ≠ busy or safe to interrupt.
- `EXITED`/`COMPLETED` ≠ successful validation unless you also have the exit
code and test evidence.
- Unknown status ≠ failure; record it as unverified.

Capture completion evidence: final exit code, last HEAD, changed paths, and the
actual test/lint/type output.

## Quota and cost boundaries

Do not infer shared-wallet or model-specific quota from process presence, token
logs, or error messages. Quota unknown is honest. If a backend reports a quota
or rate-limit error, record the exact code/message and stop; do not auto-switch
to another backend or model tier. Relevo to another worker is a Director
decision, not an autonomous recovery.

## Test gates and handoff

Read the repository's actual CI workflow, Makefile or native validation
contract. Select commands from the project and run them explicitly. Never
execute commands automatically from documentation. Before push or protected
staging, run the applicable cheap native format, lint and type checks plus
targeted tests on the exact candidate. A focused pytest run covers only its
tests. Record the base, HEAD, tree or diff identity, each command, elapsed
time and exit code. Recheck affected inputs after edits. When practical,
defer protected deployment until the exact PR head and base pass hosted CI.

For routine public DevXKit (DXK) and WorkstationKit (WSK) PRs, run fast,
focused native checks and complete any applicable local-only validation
obligations. Run exhaustive local validation when explicitly requested or
when a specific local obligation requires it. GitHub supplies the required
hosted evidence. Follow the governing validation policy for every other
repository.

For fixed dependency or protected-path changes, use the focused checklist in
DXK `docs/delivery-preflight.md` before handoff: run the existing frozen-path
contract test and independently verify the exact artifact SHA-256 against the
reviewed pin using the build retrieval path. Unexpected bytes are a blocker.
Record both checks; retain required hosted CI.

Record actual commands, exit codes, skips and unavailable dependencies. A missing
tool or external service is unverified evidence, never a pass. Do not install or
reconfigure global runtime to make a check green without task authorization.

A selective local CI run — `devxkit ci run --selective --base <sha>`, where the
project commits an impact contract — is iteration economy only. Its evidence is
marked `mode: "selective"`, fail-closed to the full gate on any ambiguity, and
never substitutes for the full gate or hosted checks in the handoff.

When a project commits an exact-step recovery contract, use `devxkit ci plan
--recover-from RUN_ID --expected-head SHA` to preview reuse from the original
failed full run. Use `devxkit ci recover RUN_ID --expected-head SHA` only in the
same clean worktree and evidence directory. Report the source and composite
run IDs and which steps were reused. Composite coverage is local evidence and
cannot satisfy a requested single full execution or a hosted gate.

After an operator's metadata-only amend, add `--tree-equivalent` to the
preview and recovery commands and set `--expected-head` to the new SHA. Use
the sealed successful full run from before the amend as the source. Reuse
requires each prefix step to declare `metadata_independent = true` in the
committed recovery contract. Report both SHAs and trees and the steps that
executed at the target. Use an ordinary full run for exact-target single-run
evidence.

For an explicitly prepared DevXKit slice, fill its `pr-body.md` and use
`devxkit agent validate <issue>` as the canonical configured gate; do not first run
the same full commands manually. That command may write closure artifacts when
Git metadata is unavailable. Direct tasks use native test commands and do not
create slice/closure state or start a bridge merely to validate.

Return exact worktree, branch/detached HEAD, starting and current HEAD, changed
paths, test evidence, limitations and suggested CI/publication gates. A dirty
tree's diff is part of its identity: HEAD alone does not identify tested edits.
For a native receipt handoff, follow DXK `docs/events.md#local-worker-handoff`:
write the receipt with `devxkit event write-receipt` (numeric task, exact Git
HEAD, ready or blocked, summary and next-decision at most 300 characters) in
a unique 0700 attempt directory outside the checkout, keep worker detail in a
separate report, then run `devxkit event run-once --source worker-receipts
--receipt "$RECEIPT" --json` from the assigned worktree. Bind checks to the
expected current HEAD. Do not hand-edit receipt JSON.
Respect the assignment's stop point. If instructed to leave a diff, stop there;
do not commit, push or create a PR as a side effect of this recipe.

For an optional remote wake, require explicit user approval to comment on
the exact known repository and PR. Confirm the Director's subscription to
that PR's top-level comments, including bots. Only after the atomic receipt
and successful native ledger processing, send one small comment using the
agreed marker and public identifiers. For example, use
`DXK-HEC-WORKER-READY v1 repo=owner/repo pr=42 task=21 worker=codex run_id=attempt-1`
for a ready attempt. Use the agreed result-specific marker for blocked work.
Keep paths, secrets, logs and receipt contents private. Deduplicate by
attempt and exact comment. The original receipt controls the handoff and
the Director independently verifies the gate. The worker needs its host
online to send the signal. If delivery fails, report it through the agreed
bounded fallback. See DXK `docs/events.md#optional-pr-comment-wakes`.

For private work without a product PR, follow DXK `docs/events.md#private-worker-wake`.
Use `devxkit event wake-private` with the exact processed attempt, final HEAD,
preassigned opaque signal ID, independent private merged PR and expected
actor from the checkpoint. Confirm the subscription before launch. Only the
designated emitter may use `--apply` with explicit approval. After `unknown`,
re-read without `--apply` before any further decision. This wake carries no
task details, authority or CI evidence.

For a committed full validation graph, preview `devxkit ci plan --parallel`
and run `devxkit ci run --parallel --expected-head SHA` when authorized.
Check dependencies and all named resource assumptions, including resources
shared across worktrees. Report the full run ID, mode, wall and executed-step
seconds, and whether group cleanup was verified. A cleanup HOLD requires
operator verification before another run. Use the sequential path for
selection and recovery.

Use `devxkit ci observe` for current and historical receipt telemetry. Its
performance comparisons and opt-in budgets are advisory. Use `ci status`
and the configured exact-revision gate for validation acceptance.

## Later Director gates

These are checkpoints for the authorized owner, not permission to publish:

- PR: inspect the final diff and exact tested revision; use the repository's
  ordinary PR workflow when authorized (draft is optional). Send Markdown through a body
  file or structured API. For prepared slices, existing `devxkit agent ops pr-create`
  and `delivery-publish` enforce their own identity/Delivery Pack contracts.
- CI and merge: bind remote checks and required contexts to the exact PR HEAD
  and base. Recheck after changes or rebases. Missing, pending or skipped required
  checks do not prove readiness. For prepared slices,
  `devxkit agent ops pr-report <issue> --json` supplies the existing scorecard;
  `--local-only` cannot prove remote CI. The Director integrates automatically after the exact-head CI is green when
  that integration is within the user-authorized task.
- Release: inspect the actual merged revision and repository release policy.
  Where configured, `devxkit release plan --version X.Y.Z` is read-only. Publication
  requires the applicable human authorization; see the packaged `devxkit-release`
  skill for the existing release contract. Do not infer deployment readiness
  from a successful merge or release.

- Final gate: verify main sentinel, publish only the intended release when
  applicable, close completed issues/milestones, and remove only verified
  integrated task worktrees/branches. Stop at the agreed checkpoint.

## Hosted evidence

Use `devxkit delivery gate --pr N --json` for current classic protection and
applicable rulesets, exact PR head/base, and the canary at the exact merge SHA.
Record authority, policy sources, source app IDs, and typed HOLD evidence.
Declared fallback contexts are inferred and cannot satisfy the hosted gate.
`devxkit delivery status --ci --json` gives the main policy and exact-main
canary when GitHub main matches checkout HEAD. Keep raw CLI diagnostics and
credentials out of the handoff.

## Distribution

The versioned source is this DevXKit package. `devxkit skills install --dry-run`
previews installation; `devxkit skills install --target PATH` or
`devxkit skills export PATH` copies the same skill tree and ownership manifest to
an explicit catalog. Install only when requested. Updates preserve locally
modified/unmanaged entries by reporting conflicts. After the default install,
reconcile Claude Code's user catalog with
`devxkit skills install --target ~/.claude/skills` (dry-run first; refuse
conflicts); see director-flow `references/skill-lifecycle.md`. Verify native
discovery in the actual installed harness: DevXKit's own `skills show` is not
proof that an agent loaded an exported copy. Keep consumer domain rules and
credentials out of this portable skill.
