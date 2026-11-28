# Historical DIL R5 — frozen

Archived for compatibility and historical reference. Since v0.9.14, this is NOT the recommended operating model. The comment-triggered workflow is retired. No callback, Delivery Pack, Herdr bridge, PKC or DIL slice is required for normal work. See [current operating workflow](runbooks/operational-flow.md).

## Agent workflow and DIL R5

The issue-backed flow remains:

```bash
devxkit agent preflight --local-only --json
devxkit agent slice issue --handoff handoff.md --dry-run
devxkit agent slice prepare 123
devxkit agent slice start 123 --dry-run
devxkit agent validate 123
devxkit agent ops pr-create 123 --dry-run
devxkit agent ops pr-report 123 --local-only --json
devxkit agent postflight 123 --local-only --json
```

`preflight` is read-only workspace identity (exact HEAD, branch, dirty,
worktree/reservations, upstream, open PR when `gh` is available). It does not
replace `doctor` or `inventory`. `postflight` reuses existing validation-evidence
and `ops pr-report` facts for an issue without re-running test gates or mutating
state. Both soft-degrade when auth/network is missing and refuse to imply that
shared `main`/primary worktrees are safe to mutate.

Every managed worker completes the implementation report in
`.agent-runs/<issue>/pr-body.md` and uses one canonical final command:

```bash
devxkit agent validate 123
```

Do not manually run the configured validation commands first. On PASS, DevXKit
probes the actual Git metadata directories. Writable Git preserves the existing
workflow; read-only/unavailable Git automatically writes versioned validation
evidence plus a closure request bound to the exact repository, issue, branch,
HEAD, changed-file set, and content hashes. The resident Herdr bridge consumes it with its
already-authorized Git access and resumes an idempotent sequence: commit only
the validated paths, non-force push/set upstream, create or reuse the Draft PR,
then publish the canonical exact-HEAD Delivery Pack. It never reruns the
validation suite and has no authority to mark Ready, merge, release, or deploy.
Moved branches/HEADs, changed worktrees, ambiguous statuses, missing PASS
evidence, or non-fast-forward pushes fail closed in the durable request state.

Workers with writable Git continue to use the existing `ops pr-create` and
`ops delivery-publish` path. This lane was introduced during private v0.9.1 development
for distribution closure and remains frozen compatibility behavior.

`delivery-publish` retains the durable DIL R5 contract: exactly one canonical
Delivery Pack marker, exact repository/branch/HEAD identity, and exact remote
Draft PR HEAD before a comment can be created or updated. It never marks a PR
Ready for Review, merges, releases, or deploys. Callback verification is
read-only and binds Director wakeup to the durable Delivery Pack identity.

The official handoff template is
[`assets/handoffs/devxkit-agent-slice.md`](../assets/handoffs/devxkit-agent-slice.md).
The Herdr plugin is under
[`integrations/herdr/jesuserro-cockpit`](../integrations/herdr/jesuserro-cockpit).
