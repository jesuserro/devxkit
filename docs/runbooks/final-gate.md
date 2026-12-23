# Final gate

Current workflow for the public DevXKit release. Applies to a task authorized for integration.

1. Review the exact implementation HEAD and diff. Review focused native
   checks and any applicable local-only validation obligations. Resolve
   failures without deselecting tests to manufacture PASS. Run the
   [exhaustive local gate](../validation.md) when explicitly requested or when
   a specific local obligation requires it. Local CI receipts provide
   context only for `devxkit delivery gate`. See [hosted gates](../hosted-gates.md)
   for the required GitHub evidence.
2. Push the reviewed branch and open an ordinary PR. GitHub Actions starts
   automatically; no comment, callback, delivery marker or manual dispatch.
3. Verify current PR HEAD, base and all applicable jobs, including wheel smoke.
   Missing or skipped required jobs are not PASS. Do not merge a changed HEAD
   using stale evidence. Use `gh pr view`, `gh pr checks` and `gh run view`, or
   the bounded read-only `devxkit delivery gate --pr N [--release] [--wait]`
   which reads classic protection and applicable rulesets, binds check-run
   and status evidence to the exact PR head and base, and verifies the
   merged-tree sentinel at the exact merge commit. Inferred or ambiguous
   evidence yields HOLD (exit 1). PASS exits 0.
4. Merge after green CI when authorized. Verify the exact merged main sentinel
   using the repository-declared check name (see [consumer declarations](../hosted-gates.md#consumer-declarations-and-main-evidence)).
   Preserve GitHub success, merge SHA, tree SHA and sentinel evidence. Under
   strict branch protection, assign the next writer the exact merged main SHA,
   even when the previous candidate has an equivalent tree. Starting from the
   integrated base avoids a later rebase and duplicate CI.
5. Publish the intended version/tag/release only when required. Recheck release
   identity and sync main; do not activate workstation tooling as a side effect.
   The release plan verifies the tag's tagger; a private tagger holds the
   release, and replacing a rejected unpublished tag needs explicit
   authorization (see [release identity](../release-identity.md)).
6. Close completed issues and applicable milestones, remove only integrated
   task branches/worktrees after checking ownership and cleanliness, and report
   evidence, limitations and residual work. Stop at the agreed checkpoint.

## Resume hosted validation without the workstation

An ordinary PR can be followed from any authenticated GitHub client. When the
PR opens, record its number, exact head and base SHAs, and the applicable
checks. If the hosted run is queued or in progress, schedule one delayed
read-only check. A scheduled wake says when to look, not that CI passed.

At that check, re-read the PR and the run for the recorded head. If the head or
base changed, discard the old checkpoint; do not reuse its result. If the run
is still pending, allow one more bounded check, then report HOLD rather than
polling indefinitely. Confirm the result of every applicable job before
reporting a hosted PASS. If run metadata is incomplete, inspect the GitHub
Actions run and its PR association; ambiguity is still HOLD.

This does not rerun CI, waive any local-only validation obligation, or authorize
integration. It requires no local CLI, worker receipt, or new service.

### Resume a local implementer handoff

For a native Herdr worker, record the assigned worktree, base SHA, worker and
attempt ID before stepping away. Have the worker leave a private receipt
outside the checkout. At a bounded scheduled check, read the receipt from that
worktree using the [worker handoff commands](../events.md#local-worker-handoff).
The workstation must be reachable for this path; the hosted PR path above is
independent.

A ready receipt is a self-report, not permission to proceed. Verify the
candidate HEAD and the actual deliverable independently before accepting the
handoff. If the receipt has not arrived, check the existing worker before
reassigning; do not start a duplicate. Scheduled checks may run early or late,
so neither the wake time nor a quiet terminal proves completion.

For tasks using [native Herdr observation](../herdr-native-observation.md),
report placement, actual native Agents status, verified worker closure and
task verdict separately. Record any explicitly approved headless fallback
and the evidence gap.
Close only the owned task terminal after closure is verified, subject to the
agreed stop boundary.

DevXKit CI: full locked native validation and wheel smoke on PR; lightweight
sentinel on main. Historical DIL wakeup was removed, not replaced with a no-op.
