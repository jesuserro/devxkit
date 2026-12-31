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
PR opens, record its number, exact head and base SHAs, the applicable checks,
the run ID and attempt, and an explicit deadline: the known duration of that
CI plus a stated margin. The deadline replaces any fixed count of checks; past
it, a still-pending run is HOLD.

While connected, wait in the active caller with one bounded wait, for example
`devxkit delivery gate --pr N --wait`. Where protection reads are refused (for
example HTTP 403 on a private repository without protection access), verify
the run with `gh run view RUN_ID --repo OWNER/REPO --json attempt,headSha,status,conclusion,jobs`
and wait once, bounded by the seconds remaining before the deadline:
`timeout --foreground "${REMAINING_SECONDS}s" gh run watch RUN_ID --repo OWNER/REPO --exit-status`.
Confirmed native exit 124 means the wait expired and the outcome is unknown.
Re-read the exact run attempt with `gh run view` before the next decision. Run a single wait per
run, with no extra sleep or polling loop alongside it.
The 403 means protection evidence is missing: report HOLD on protection, not
PASS, unless the repository owner has already approved a manual gate for it.

If the run is still pending, record one durable scheduled check with the same
PR, head, base, run ID, attempt and deadline before yielding or disconnecting.
A scheduled wake says when to look, not that CI passed. A PR notification can
wake a subscribed Director, but it is not a workflow-completion notification.
A local receipt alone cannot wake a remote Director.

For both hosted and worker checks, record actual UTC now (`date -u +%FT%TZ`),
the scheduled check ID and `scheduledFor` in UTC. Record now minus
`scheduledFor` in signed seconds (negative early, positive late) and
max(0, deadline minus now) in seconds. Mark missing timing evidence unknown.
Keep the original deadline. A process or session transport timeout leaves
the native exit unknown. Re-read the exact waiter process and session and the
current run or receipt ledger. Preserve a live waiter and the one scheduled
fallback. If waiter identity is uncertain, report HOLD. Start a bounded wait
only for pending work with time left and verified absence of an active waiter.

At that check, re-read the PR and the same run attempt. If the head, base, run
or attempt changed, discard the old checkpoint; do not reuse its result. Never
rerun or restart a run to obtain a result. Confirm the terminal result of every
applicable job before reporting a hosted PASS. If run metadata is incomplete,
inspect the GitHub Actions run and its PR association; ambiguity is still HOLD.

This does not rerun CI, waive any local-only validation obligation, or authorize
integration. It requires no local CLI, worker receipt, or new service.

### Resume a local implementer handoff

For a native Herdr worker, record the repository, task, assigned worktree,
base SHA, known HEAD, worker, run ID, ledger and deadline before stepping
away. While connected, use one `devxkit event wait-receipt` for that identity
with a timeout within the remaining time. Have the worker leave a private receipt
outside the checkout with `devxkit event write-receipt`; each new attempt writes
a new receipt file and never overwrites an earlier one. At a bounded scheduled
check, read the receipt from that worktree using the
[worker handoff commands](../events.md#local-worker-handoff).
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

## Public promotion verification

After an authorized provider-native promotion (for example Vercel) reports
success, retain its deployment identity and receipt. Poll the canonical
public `version.json` or another predetermined exact identity document using
known-good expected and previous SHA-256 values from the reviewed artifacts.
Poll HTTP 200 bodies explicitly because curl retries do not catch stale
success responses. Use the canonical URL without cache-busting query strings.

Source this function in the verification shell. Pass the canonical public URL,
the exact expected lowercase SHA-256, and the previous lowercase SHA-256
(use an empty string when the previous digest is unknown). For a stable
identity document this allows five requests of at most five seconds each,
with 1, 2, 4 and 8 seconds of backoff, for at most 40 seconds of request and
sleep time.

```bash
wait_public_identity() (
  url=${1:?identity URL required}
  expected=${2:?expected SHA-256 required}
  previous=${3:-}
  body=$(mktemp) || exit 1
  trap 'rm -f -- "$body"' EXIT

  for delay in 1 2 4 8 0; do
    if status=$(curl -q --silent --show-error --connect-timeout 2 --max-time 5 \
        --max-filesize 1048576 --output "$body" --write-out '%{http_code}' -- "$url") &&
        [ "$status" = 200 ]; then
      digest=$(sha256sum -- "$body") || exit 1
      digest=${digest%% *}
      if [ "$digest" = "$expected" ]; then
        printf 'Canonical identity matched %s\n' "$digest"
        exit 0
      fi
      if [ "$digest" = "$previous" ]; then
        printf 'Previous artifact %s\n' "$digest" >&2
      else
        printf 'HOLD: unexpected artifact %s\n' "$digest" >&2
        exit 1
      fi
    else
      printf 'Identity unavailable (HTTP %s)\n' "${status:-unknown}" >&2
    fi
    if [ "$delay" -gt 0 ]; then sleep "$delay"; fi
  done
  printf 'HOLD: canonical identity budget expired\n' >&2
  exit 1
)
```

After the match, fetch the agreed public key routes with bounded curl requests,
require HTTP 200 and compare each complete response against its reviewed
SHA-256. Run one targeted browser check of the promoted route. Wait for the
expected URL and final route DOM to render, especially for streamed pages.
Use read-only navigation with the project's existing test-analytics
suppression. Record the identity, expected/observed checksums, route assertions
and attempt outcome. An expired budget, unexpected artifact, or failed route
check is HOLD. Preserve the observed evidence for the Director. Cache delay
does not authorize a second promotion or a destructive recovery action.
