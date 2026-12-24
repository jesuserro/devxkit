# Resume an ordinary PR

Record the canonical repository, PR number, exact head and base SHAs, and
results from focused native checks and any applicable local-only validation
obligations. Include the full local validation receipt only if a full run was
executed. The hosted gate determines HOLD independently of local receipt
availability. Use the same repository checkout when resuming. The implementing
worker stops at the ordinary PR and hands off its evidence for independent
Director review.

1. Run `devxkit delivery gate --pr N --wait --json` from the repository.
   The polling budget is bounded. If checks have yet to appear or the budget
   expires, rerun the gate when checks are visible. An interrupted read leaves
   no continuation state to recover. `gh pr checks N --repo OWNER/REPO`
   can show workflow progress and links to jobs.
   For a long CI run of known duration, use the explicit deadline and single
   same-run scheduled check in the [final gate](final-gate.md#resume-hosted-validation-without-the-workstation).
2. Compare the gate's head and base to the review record. Hold on drift,
   ambiguous policy, missing or skipped required checks, unreadable sources,
   or a failed check. A new head or base needs fresh evidence and review.
   A green job list alone does not establish which checks GitHub requires.
   If a repository's plan makes policy APIs unavailable, record that HOLD
   and hand the exact-SHA workflow evidence to the repository owner.
3. After independent review and explicit merge authority, refresh the gate
   immediately before merging. For a repository whose merge policy is squash,
   use `gh pr merge N --repo OWNER/REPO --squash --match-head-commit SHA`
   with the reviewed head SHA. GitHub enforces the head match and applies
   repository protections. If queued, let GitHub apply its queue policy.
4. After integration, rerun the gate and verify the configured sentinel on
   the exact merged SHA. Pending or missing sentinel evidence stays HOLD
   until a fresh report verifies it. Use the release procedure separately
   if publication is in scope.

See the [final gate](final-gate.md) for integration and release authority.
