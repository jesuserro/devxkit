# Hosted gates: exhaustive PR validation and the main sentinel

This is the reusable design behind `.github/workflows/test.yml`: what each
hosted job proves, the exact trust boundaries between a PR PASS, the merged
integrated tree and required checks, and how a consumer repository adopts the
pattern. DevXKit **documents** this design; no DevXKit command ever rewrites
a workflow, edits branch protection or marks a commit status. Adoption in a
consumer repository is that repository's own committed change.

## The two-tier contract (reference implementation)

| Trigger | Job | Content | Proves |
|---|---|---|---|
| `pull_request` | `validate` | The project's canonical gate, exhaustive: `uv lock --check`, `ruff format --check`, `ruff check`, `ty check`, `pytest` | The PR's exact HEAD and base preview tree satisfies the full contract |
| `pull_request` | `wheel-smoke` | Build the wheel; install into a disposable clean-HOME venv; run the standalone consumer checks | The built artifact from this exact tree is installable and behaves |
| `push` to `main` | `main-sentinel` | A bounded subset: `uv lock --check`, `devxkit --version`, the sentinel pytest contracts (`test_ci_workflows`, `test_catalog`, `test_tools_status`, `test_agent_capabilities`) | The **exact integrated tree** is coherent: lock intact, package importable, the contracts most often broken by integration still hold |

Both tiers are least-privilege by construction: `permissions: contents: read`,
`persist-credentials: false`, no workflow secrets, `concurrency` with
`cancel-in-progress`, plain `pull_request` (never `pull_request_target`), no
`issue_comment` triggers, no self-hosted runners (untrusted fork PRs must never
execute code on a host you own).

## Trust boundaries

1. **A PR PASS binds to the PR, not to main.** Hosted checks evaluate the PR's
   merge-preview tree at its current HEAD. After a rebase or a new push, prior
   evidence is stale; required checks re-run and must be re-inspected at the
   new HEAD. Missing, pending or skipped required jobs are not PASS.
2. **Merge creates a new tree nobody evaluated.** A squash merge produces a
   new commit SHA and exact tree that no PR check ran against. The integrated
   tree is therefore verified *after* merge, by the main sentinel at the exact
   merged SHA. The sentinel is a **canary, not a second exhaustive gate**: it
   detects integration damage (lock drift, packaging breakage, sentinel
   contract regressions) cheaply; it does not re-prove the whole suite and it
   is not a release gate.
3. **Required checks are the repository owner's decision.** The PR jobs
   (`validate`, `wheel-smoke`) are the required contexts; the sentinel runs
   post-merge only and must not be configured as a PR requirement. DevXKit
   never edits these settings on a consumer's behalf.
4. **Local evidence never substitutes.** `devxkit ci` receipts say
   `scope: "local"` and `hosted_checks: "not_evaluated"`. A local full-gate
   PASS is fast feedback; a selective PASS (see
   [local CI](local-ci.md#selective-runs-opt-in-fail-closed)) is iteration
   economy with fail-closed fallback. Neither creates a hosted check, and the
   Director still verifies exact-head hosted CI before merge (see the
   [final gate](runbooks/final-gate.md)).
5. **Publication is separate.** A green PR and a green sentinel authorize
   nothing by themselves; tags, releases and consumer activation remain
   explicit human decisions.

## Consumer adoption checklist (JEC handoff)

- Write your repository's own workflow file with this shape; do not reference
  or invoke DevXKit's runner from it. Your five canonical commands are the
  exhaustive PR tier.
- Keep the sentinel subset **bounded and documented**: list exactly which
  contracts it re-checks and state in the repository docs what it does *not*
  re-check. A subset that silently grows to the full suite is just a slower
  duplicate; a subset nobody can name proves nothing.
- Preserve the least-privilege invariants verbatim: read-only permissions,
  `persist-credentials: false`, no secrets in workflow files, plain
  `pull_request` triggers, concurrency cancellation.
- Record measured job durations when you right-size the sentinel subset;
  a sentinel slower than the PR gate has no reason to exist.
- After every merge, verify the sentinel run at the exact merged SHA. A
  missing or skipped sentinel run means the integrated tree is unverified —
  record it as unverified, never as pass.

## What the design deliberately avoids

- No automatic workflow rewriting: no DevXKit command edits
  `.github/workflows/`, branch protection or required-check lists.
- No self-hosted runners for public repositories.
- No `pull_request_target`, no comment-triggered CI, no workflow secrets.
- No claim that a hosted PASS is publication readiness, or that the sentinel
  equals the exhaustive gate.

Measured local-gate timings that motivated the tiering live in
[local CI](local-ci.md#measured-baseline-v1.10); hosted-runner durations are
hardware-dependent and are not claimed from this workstation.

## Read-only verification: `devxkit delivery gate`

`devxkit delivery gate [--pr N | --branch NAME] [--release] [--wait ...]`
turns the trust boundaries above into one bounded, read-only report. It
never merges, comments, writes a status, or mutates anything — it re-reads
remote evidence on every invocation, so a repeat after an interruption is a
safe resume (nothing is persisted locally).

- **Exact identity.** The gate binds checks to the PR number, base branch and
  `baseRefOid`, and the exact `headRefOid`. It rechecks PR identity after
  reading evidence and HOLDs if the identity changes.
- **Required-check policy.** GitHub's classic required-status-check endpoint
  and active rules for the exact base branch are read together. The latter
  includes inherited rules that GitHub reports as applicable. Independent
  contexts accumulate. A pinned app constrains an otherwise unpinned
  requirement. Conflicting pins and active required workflow, merge queue,
  deployment or code-scanning rules yield HOLD because the report cannot
  prove those policies through status contexts. The report records policy
  source, ruleset identity, app pin and strictness when returned. A classic
  404 counts as absence only if GitHub explicitly confirms absence or
  reports the named branch as unprotected. Empty native policy yields HOLD.
- **Hosted evidence.** The gate reads latest check runs and combined legacy
  commit statuses. Each check run and each combined status page must bind
  to the requested SHA. A required name present in both sources needs
  success in both. The legacy status creator ID does not establish an App
  identity. Multiple candidates after applying an app pin yield HOLD.
  The API reads at most ten 100-item pages per source. Missing, pending,
  skipped, forbidden, rate-limited, malformed, incomplete or ambiguous
  evidence yields HOLD. JSON carries typed source states and source identity.
- **Integrated tree.** A merged PR requires its sentinel check run at the
  exact merge commit SHA. A consumer can specify a check name and optional
  source app. Missing, ambiguous or skipped evidence yields HOLD.
- **Release/final-gate readiness.** `--release` adds the read-only release
  plan for the declared version (published / ready-to-publish / blocked),
  with the same unknown-is-HOLD rule.
- **Bounded polling.** `--wait --max-attempts N --interval S` re-reads the
  same endpoints while required checks or an already-merged PR’s exact-SHA
  sentinel are pending. Both share one attempt budget (attempts ≤ 60, interval
  5–600 s). Each attempt rechecks PR identity and native required policy.
  A changed PR identity, policy or sentinel check identity yields HOLD. Missing
  sentinel evidence yields immediate HOLD because absent policy and a check
  yet to be reported cannot be distinguished reliably. Terminal or unverified
  evidence stops polling immediately. Ctrl-C leaves nothing behind.
- **Local evidence stays local.** The latest `devxkit ci run` receipt is
  surfaced as context only (`counts_toward: local_only`); a `mode:
  "selective"` receipt is explicitly not a full gate, and neither receipt
  ever satisfies a hosted check.

PASS exits 0; every HOLD exits 1 with the exact missing evidence and no
remote side effects. The Director still owns merge, release and every write;
the gate only states what is proven at which SHA.


### Consumer declarations and main evidence

The optional project declaration below provides a branch-scoped fallback
for unreadable native policy and a reusable check-run identity for the
integrated canary. Replace the example names and app ID with the identity
of the consumer's own hosted check.

```toml
[devxkit.delivery.fallback]
base_branch = "main"
required_contexts = ["validate", "wheel-smoke"]

[devxkit.delivery.sentinel]
name = "main-sentinel"
app_id = 15368
```

Fallback contexts are reported as `inferred` and always yield HOLD. The gate
retains any readable native requirements alongside the declaration. An
unconfigured sentinel uses `main-sentinel`. The report shows the selected
name before merge and when PR identity is unavailable. Malformed sentinel
configuration yields HOLD. An explicit `--sentinel` supplies
the check name for that invocation, and the declared app pin applies to
the declared name. For a consumer with a different sentinel, use its
authoritative repository declaration; for example, if its integrated check
is named `check`, use `devxkit delivery gate --pr N --sentinel check` when
the declaration is unavailable locally. Verify the actual successful GitHub
check at the merge SHA and retain the merge tree identity.

`devxkit delivery status --ci --json` adds `ci.hosted` with current main
policy, the live GitHub main SHA and sentinel evidence when that SHA equals
the checkout HEAD. It rechecks main identity after the sentinel read. This
section's verdict covers policy and the exact-main canary. PR checks and
release readiness retain their own verdicts. The default status path reads
local Git and files only.

Required-context evidence covers the documented exact revision and current
policy snapshot. GitHub independently enforces merge eligibility, including
merge-preview and queue evaluation, branch freshness, reviews, and bypasses.
See [GitHub's branch rules API](https://docs.github.com/en/rest/repos/rules#get-rules-for-a-branch)
and [required-check troubleshooting](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).
