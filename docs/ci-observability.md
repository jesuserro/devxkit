# Local CI observability

`devxkit ci observe` emits one JSON document for the current Git worktree. It
reads atomic `result.json` receipts from the same private state used by
`ci run`, `ci recover`, and the local CI event source. The projection is
independent of the validation verdict from `devxkit ci status --json`.
Observing an empty or partially unreadable history succeeds and reports the
available evidence and problem counts.

```sh
devxkit ci observe
devxkit ci observe --limit 10 --wall-budget-seconds 900 --step-budget-seconds 900
devxkit ci observe --evidence-dir /path/to/private/ci
```

See the [v2 JSON Schema](../src/devxkit/ci/schemas/observation.schema.v2.json)
and [example snapshot](examples/local-ci-observation.v2.json). The
[v1 schema](../src/devxkit/ci/schemas/observation.schema.v1.json) describes
snapshots emitted by DevXKit v1.17. Consumers should dispatch on `kind` and
`schema_version`, tolerate additional fields and treat unknown future state
tokens as unknown. The private receipt remains schema v1 with versioned
observation data. Older full receipts with no `mode` default to `full`.
Fields without historical evidence are null.

- `current` is the latest usable receipt in the bounded worktree scan.
  `history` includes it, newest first. The default limit is 20 and the maximum
  is 100. At most 200 matching run IDs are read, newest names first, with
  `scan_truncated` indicating that earlier runs may be missing. Within that
  window, receipt start time determines order, with run ID breaking ties.
  `active` can contain multiple independently verified runs from the scan.
  `matches_current_head` compares the recorded commit and tree to the current
  worktree revision. Check it before associating any row with today's checkout.
- `worktree_id` is an opaque local worktree key. Project and branch labels are
  bounded and may be null. Agent attribution is null until verified attribution
  exists. A step ID is the validation contract SHA-256 and its one-based
  ordinal. It is stable across revisions using that contract and changes with
  the contract. Run ID plus step ID identifies a particular observation.
- The runner atomically publishes the active step as `launching` before
  starting its child, updates it to `launched` with process evidence, and
  publishes the terminal step after drift and proof checks. UTC timestamps
  identify boundaries. Durations and live elapsed time use the local
  monotonic clock. A Linux process match checks PID, boot, PID and clock namespaces, and
  kernel start ticks. A dead, replaced or zombie runner yields `interrupted`.
  Unavailable or incompatible process evidence yields `unknown`. An interrupted
  runner may still have a verified live child. A live runner or child says
  nothing about CPU use or agent activity. Ctrl-C caught while waiting for the
  child records cancellation and exits 130. Abrupt termination leaves the
  last atomic snapshot.
- Local states include `pass`, `fail`, `timeout`, `drift`, `cancelled`,
  `not_run`, `skipped`, and `reused`. A composite can record `covered`.
  Selective PASS and composite coverage retain their existing gate semantics.
  `wall_seconds` is final local runner wall time. `executed_step_seconds`
  sums finished execution intervals, including unsuccessful steps that ran.
  `reused_step_seconds` is source-run work excluded from the execution sum.
  Active step elapsed is separate. A failed launch contributes zero execution
  seconds for receipts that record the launch phase.
- The reader checks receipt type, owner, permissions, size, worktree scope and
  canonical run ID. It omits unusable receipts and counts them. Receipt and log
  references are relative to the private worktree evidence directory
  (`<evidence-base>/<worktree_id>`). Only use these references locally and
  recheck privacy before opening files. `recovery_summary` means child stdout
  and stderr were discarded. The output contains no command strings,
  environments, log contents or absolute evidence paths.
- V2 adds `execution` (sequential or parallel), `limits` and `cleanup` to
  each run. Its existing `steps` array can show several running entries at
  once. A parallel step includes the committed `step_id`, `needs`, `group`
  and `resources`, while the existing `id` keeps its contract-based format.
  A step waiting to launch can show its last observed `wait_reason`.
  Parallel teardown can publish a `stopping` phase for owned groups.
- Dependency wait ends when the coordinator observes all prerequisites
  passed. Resource wait measures subsequent time blocked on named resources.
  Slot wait accounts for global or group capacity and dispatch delays.
  When multiple constraints apply, the coordinator accounts for dependency,
  then resource, then slot wait. Waits are sampled with monotonic time and
  can overlap across steps. A single wall-time total cannot be obtained by
  adding them. Parallel execution intervals end at observed group cleanup.
  Unverified cleanup leaves the aggregate null.
- On a complete parallel PASS, `dag_critical_path_seconds` is the longest
  declared dependency path weighted by observed execution durations. It
  estimates a lower bound for the same durations with unlimited slots and
  resources. `observed_critical_path_seconds` is null because the receipt
  does not record enough causal information to reconstruct scheduling delays.
  Hosted job duration, billed minutes and cost are separately unknown in
  this local view.

## Performance comparisons

The current receipt is compared with the nearest older eligible receipt in the
scan. Eligibility requires complete successful full executions, the same
worktree scope, validation-config digest, step count, timeout, execution mode, log mode, and
host/runtime fingerprint. The fingerprint covers the local machine identity,
operating system, Python runtime and executable path, and recognized project
dependency manifests and lockfiles. It provides a comparison cohort.
Changes in untracked dependencies, external services, machine load, and
arbitrary tools inside shell commands can still affect measured timing.
Legacy, active, interrupted, failed, selective and composite receipts can
supply history without supplying a baseline. Lower values are faster.

`baseline_increase` denotes a positive delta from the comparable baseline.
An explicit wall or executed-step budget emits `budget_exceeded` when an
eligible execution exceeds the supplied seconds, even if no earlier baseline
exists. These observations leave CI exit codes and proof sealing independent.
