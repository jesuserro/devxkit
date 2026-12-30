# Local exact-revision CI

`devxkit ci` runs the project's own committed validation contract against one
exact commit in one clean, already-assigned worktree and records private local
evidence. It is a convenience for fast, reproducible local gates. It is **not**
GitHub Actions, not a workflow engine, and its result is never a hosted check.

For read-only live and historical receipts, see [CI observability](ci-observability.md).

## Commands

| Command | Effect |
|---------|--------|
| `devxkit ci plan [--expected-head SHA] [--base SHA --selective] [--json]` | Read-only. Lists the commands that would run, how each would be executed, any blockers, recovery capability for this contract and execution mode, and — with `--base SHA --selective` — the changed-path impact decision (subset or full fallback, with reasons). Exit 1 when not ready; exit 2 when the selective request itself is refused. |
| `devxkit ci run --expected-head SHA [--timeout-seconds N] [--evidence-dir DIR] [--base SHA --selective] [--json]` | Runs the commands and writes private evidence, including the same recovery capability recorded by `plan`. Commands may create project artifacts. With `--base SHA --selective`, runs only the commands the committed impact contract selects (full fallback on any ambiguity). |
| `devxkit ci plan\|run --parallel --expected-head SHA [--json]` | Previews or executes the committed bounded full graph. The preview is read-only. |
| `devxkit ci plan --recover-from RUN_ID --expected-head SHA [--tree-equivalent] [--evidence-dir DIR] [--json]` | Verifies the source receipt and logs, then lists the verified prefix and the commands that would execute. Read-only. |
| `devxkit ci recover RUN_ID --expected-head SHA [--tree-equivalent] [--timeout-seconds N] [--evidence-dir DIR] [--json]` | Rechecks the recovery decision, executes its suffix sequentially, and writes a new composite receipt. |
| `devxkit ci status [--run-id ID] [--evidence-dir DIR] [--json]` | Read-only. Shows the latest (or named) evidence and whether it matches the current HEAD. Exit 0 only for a complete local **full-gate** PASS at the current HEAD; selective and composite evidence exit 1. |

Exit codes for `run`: `0` pass (a selective run exits 0 only when its
*selected subset* passed — the `mode` field, not the exit code, distinguishes
it), `1` command failure or drift, `2` refused (nothing executed), `124`
timeout, and `130` cancellation during child execution.

## Safety contract

- **Exact revision.** `--expected-head` must be the full 40-hex SHA and equal
  `HEAD`. Abbreviations, refs and mismatches are refused.
- **Clean, assigned worktree only.** The current worktree must have no tracked
  changes and no untracked files. The runner never stashes, resets, checks out
  or creates a worktree.
- **Trusted local config only.** Commands come only from
  `[devxkit.agent.validation].commands` in the worktree-root `.project.toml`,
  which must be committed, parse, and declare `[project].name`. There is no
  `--command` option, no parent-directory config lookup, no remote config.
- **Drift detection.** HEAD, tree and cleanliness are re-verified after every
  command and at completion. A command that moves HEAD or modifies/adds files
  turns the run into `drift` (not PASS) and stops it.
- **Stop on first failure.** Later steps are recorded as `not_run` with the
  reason. Nothing is silently omitted.
- **Bounded.** Each command has a timeout (default 1800 s, max 14400 s). On
  timeout the whole process group gets SIGTERM, then SIGKILL. Durations use a
  monotonic clock; exit codes are recorded (negative = killed by signal).
- **Command semantics preserved.** Simple commands (no shell syntax) run as
  argv without a shell. Commands with quotes, pipes, `&&`, redirects,
  variables, globs or leading `VAR=value` run via `/bin/sh -c`, exactly as the
  contract wrote them; `plan` shows the mode of each. Because the contract is
  committed and trusted, this is the same authority as running the gate by hand.
- **No credential exposure.** The child environment drops variables whose
  names look like credentials (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`,
  `*API_KEY*`, `*AUTH*`, …) **and** conventional credential-bearing
  connection-string names: `DATABASE_URL`, any `*_DSN`, `*_DB_URL`,
  `*_DATABASE_URL`, `*_CONNECTION_STRING`, and the documented provider
  connection variables (`REDIS_URL`, `CELERY_BROKER_URL`,
  `CELERY_RESULT_BACKEND`, `AMQP_URL`, `RABBITMQ_URL`, `MONGODB_URI`,
  `MONGO_URL`, `SQLALCHEMY_DATABASE_URI`, `SQLALCHEMY_DATABASE_URL`,
  `ELASTICSEARCH_URL`); only the count is reported. This is name-based
  defense-in-depth, **not** a claim that every secret is caught: a
  connection string named outside the documented rule still passes through.
  The precise boundary: sanitization governs only the *inherited process
  environment* of runner children; project-local dotenv files are untouched
  and outside the boundary, and the committed validation commands keep the
  authority to load project configuration deliberately (for example
  `sh -c '. ./.env.ci && uv run --locked pytest'`). Consequence for this
  repository: `DEVXKIT_TEST_DATABASE_URL` (it ends in `_DATABASE_URL`) is no
  longer inherited by `devxkit ci run` children, so the PostgreSQL
  integration tests are skipped under the local runner; run them natively or
  via a committed dotenv command. Stdin is closed. No network or GitHub write
  is performed by the runner itself.
- **Private evidence.** Default location:
  `${XDG_STATE_HOME:-~/.local/state}/devxkit/ci/<repo-key>/<run-id>/`, outside
  the worktree (an evidence dir inside the worktree is refused). Directories
  are `0700`, files `0600`, owned by the current user; pre-existing group/other
  accessible, foreign-owned or symlinked evidence directories are refused.
  `result.json` is replaced atomically (temp file, fsync, rename) after every
  step, so a crash leaves `state: "running"`, never a half-written file.
- **No raw logs in JSON/stdout.** Each step's combined stdout/stderr goes to
  `step-NN.log`; reports only carry its name, byte size and SHA-256. Logs may
  contain whatever the commands print: treat them as sensitive. They are not
  size-capped by the runner.

## Evidence JSON (`schema_version: 1`)

Key fields: `run_id`, `state` (`running`|`complete`), `result`
(`pass`|`fail`|`timeout`|`drift`|`incomplete`), `mode` (`full`|`selective`;
legacy evidence without `mode` is a full run by construction), `scope:
"local"`, `hosted_checks: "not_evaluated"`, `claim`, `head`, `tree`,
`expected_head`, `final_head`, `final_tree`, `config_sha256`, `steps[]`
(`index`, `command`, `mode`, `status` =
`pass`|`fail`|`timeout`|`drift`|`not_run`|`skipped`, `exit_code`,
`duration_seconds`, `reason`, `log`), `duration_seconds`, `evidence_dir`,
and — only for runs requested with `--selective` — a `selection` object
(see below). Additive fields keep schema version 1.

## Generate, validate, deliver

1. Run the project's generator once, review its output and commit the exact
   tree to be delivered. Validation commands in the committed contract should
   check that output and must avoid repeating generation or performing delivery.
2. From the clean assigned worktree, execute the full validation once:

   ```bash
   devxkit ci run --expected-head "$(git rev-parse HEAD)" --json
   ```

   Record the returned `run_id`, HEAD, tree and config digest in the private
   handoff (for example, in the worker notice summary). Retain its evidence
   directory. A failed, incomplete, drifted, selective or composite run does
   not qualify as a reusable full PASS.
3. Immediately before a delivery decision, verify that named receipt without
   re-running any validation commands:

   ```bash
   devxkit ci status --run-id "$RUN_ID" --json
   ```

   Require exit 0 and `verified_local_pass: true`. This rechecks the clean
   worktree, exact expected/current/final HEAD and tree, committed config
   digest, and the complete ordered successful step evidence. Parallel runs
   additionally require the verified graph and cleanup. A changed HEAD,
   including a metadata-only amend, requires new exact-HEAD full evidence for
   this check. Use the same evidence directory if it was explicitly selected.
   Repeated status queries execute no generator, test or delivery command.
4. Review the diff and the required hosted checks using the existing delivery
   gate (`devxkit delivery gate --pr N --json`) when applicable. The named local
   receipt is private handoff context; authorized publication is a separate
   step. Hosted evidence remains independently required.

## Selective runs (opt-in, fail-closed)

Selective validation is **economy for local iteration**; it never weakens the
hosted checks and never replaces the full gate for integration decisions.

- **Opt-in, explicit, committed.** It happens only when the operator passes
  `--selective --base <full-sha>` (both flags together; each alone is a
  refusal), and only the *committed* project contract decides the subset —
  the tool never invents one:

  ```toml
  [[devxkit.agent.validation.selective.impact]]
  name = "docs-and-release-notes"      # bounded identifier, recorded in evidence
  paths = ["docs/**", "releases/**", "*.md"]  # repo-relative globs; ** crosses /
  run = [1]                            # 1-based indices into the committed commands
  ```

  Bounds: at most 16 rules, 32 patterns per rule, 128 characters per
  pattern; patterns are `[A-Za-z0-9._*?/[]-]` only, never absolute; `*`
  never crosses `/`, `**` does, a trailing `**` requires at least one
  segment; `run` indices must exist and be unique. A missing contract is a
  refusal (`selective_contract_missing`); a malformed one is a typed refusal
  (`selective_contract_invalid`) that never breaks a plain full run.
- **Explicit base.** `--base` must be a full SHA that exists and is an
  ancestor of HEAD; the changed paths are `git diff --name-only -z
  --no-renames base head`, at most 512.
- **Full fallback (fail-closed).** The selection is a subset only when every
  changed path matches at least one rule and none of these apply; otherwise
  the *full* gate runs with the reason recorded:
  a change to `.project.toml`, `pyproject.toml`, `uv.lock` or `.github/**`
  (`forced_full_path`), any unmatched path (`unmatched_path`), an empty diff
  (`no_changes`), an oversized diff (`changed_paths_exceed_bound`), an
  unreadable diff (`changed_paths_unreadable`), or a selection that covers
  every command (`selection_equals_full`).
- **Truthful evidence.** The report carries `mode: "selective"` or
  `"full"`, and a `selection` object: `requested`, `decision`
  (`selective`|`full_fallback`), `base`, `changed_paths_count`,
  `matched_rules`, `selected_commands`, `skipped_commands`, `reasons`.
  Unselected steps appear with status `skipped` (reason
  `not_selected_by_impact_rule`); nothing is silently omitted. Durations use
  the same monotonic clock as full runs.
- **Never a full PASS.** `devxkit ci status` exits 0 only for a complete
  **full** PASS at the current HEAD (`mode: "full"`); a selective PASS exits
  1 with `mode: "selective"` and `full_gate: false` in JSON. The distributed
  workers contract is stricter still: a `mode: "selective"` receipt is always
  judged `unknown` — it can never be reported as a worker PASS (see
  [workers](workers.md)).
- **Hosted checks untouched.** Selection is a local decision recorded in
  local evidence; no workflow, required check or GitHub state is read,
  rewritten or signaled (see [hosted gates](hosted-gates.md)).

## Exact-step recovery (opt-in)

`ci plan` and `ci run` report `recovery_capability` before any recovery attempt.
An undeclared contract is shown as `undeclared` because a sequential receipt
then lacks current recovery proof. A parallel invocation is shown as
`unsupported` because parallel receipts cannot supply recovery proof. A
declared sequential contract is shown as `declared`; that records proof for a
later exact-step check and does not itself prove that `ci recover` will
succeed. Additive `schema_version: 1` fields keep older receipts readable.

Add a recovery declaration to the committed validation contract, keeping the
existing command order. Run the full gate once with `ci run --expected-head SHA`
to record proof. After an ordinary failure, address a retryable condition
without editing or switching the checkout, preview with `ci plan
--recover-from RUN_ID --expected-head SHA`, and execute with `ci recover
RUN_ID --expected-head SHA`. Use the same evidence directory for all commands.
An ordinary retryable failure leaves the original source eligible. A later
interrupted, timed-out or drifted receipt in the same evidence directory
blocks older recovery proof.

```toml
# Example order: build creates .ci-cache/build.json, then a check reads it.
[[devxkit.agent.validation.recovery.steps]]
index = 1
inputs = ["build.py", ".ci-cache/build-options.json"]
outputs = [".ci-cache/build.json"]
tools = ["python3"]
retry_safe = true

[[devxkit.agent.validation.recovery.steps]]
index = 2
inputs = [".ci-cache/build.json"]
outputs = []
tools = ["python3"]
retry_safe = true
```

- Declare every relevant file, including ignored inputs, and every executable
  or interpreter a step relies on. Empty arrays affirm that there are no
  resources of that type to declare. Files are literal, worktree-relative paths.
  Inputs must be present to accredit a step. Outputs must be Git-ignored,
  untracked files with a single writer. A reader of an output must follow its
  writer and declare it as an input. In-place writes, symlinked workspace paths,
  hard-linked workspace files, directories and special files are unsupported.
- Use `retry_safe = true` only for a step that can safely be retried after a
  normal nonzero exit, with no background processes, surviving resources or
  cleanup obligation. The runner compares declared files before and after the
  failed step and refuses recovery if they changed. An undeclared failed step
  or a signal, timeout, interruption or dirty checkout also blocks recovery.
- Recovery requires the original worktree, branch, exact SHA, tree and committed
  command/config identity. File fingerprints include bytes and permission bits.
  One aggregate digest covers the scrubbed child environment, resolved command
  and declared tools, DevXKit runner code, Python executable and runtime, and
  host platform. Recovery-enabled full runs discard child output and record
  runner-generated step logs. Proof stores digests, with environment values and
  file contents kept out of the evidence. Keep credentials out of committed
  command text, which is recorded in the receipt.
- Every later step depends conservatively on the verified prefix. A missing
  artifact, changed input, tool or environment, or missing declaration ends
  reuse there and invalidates the entire suffix. During recovery, a command
  that removes a declared output or changes another step's declared resources
  stops the run before downstream execution. A missing or unreadable source
  receipt, seal or log blocks recovery. The source receipt remains in its
  original directory. Its content hash and each reused step's original log
  summary are preserved in the new receipt. Source receipt reads are capped at
  4 MiB and file reads at 64 MiB. A contract can declare up to 64 steps and 64
  distinct workspace paths. Recovery reviews at most 64 later receipts in the
  same worktree's evidence directory.
- The declarations attest that the step is determined by the committed tree
  and declared resources. Use ordinary full validation for workflows with
  unknown inputs, services, network state, mutable runtimes or caches that
  cannot be fingerprinted as files, clock-dependent results, or unmanaged
  cleanup. Declare runtime support files and lockfiles when relevant. Recovery
  assumes a trusted local user and exclusive use of the checkout and its
  resources. Private hashes detect corruption and inconsistency. They do
  not authenticate evidence against the owner of the receipt directory.

`recover` exits 0 for `result: "covered"` with `coverage: "full_contract"`.
Failure, refusal, and timeout use the ordinary run exit codes. A recovery
receipt uses `kind: "local_ci_composite"` and `mode: "composite"`, with
`status: "reused"` and source provenance on reused steps. Its coverage
describes the completed recovery at the time it ran. `status` displays it as
historical coverage and exits 1. Delivery, workers and local CI events continue
to require single-run evidence for a full local PASS. Hosted checks remain
independent. Selective, unsealed, parallel and composite receipts cannot be
recovery sources. A sequential receipt without current recovery proof is
refused as `source lacks current recovery proof`; when no contract is declared
the refusal also says `recovery is undeclared`.

### Tree-equivalent recovery after a metadata-only amend

Use this when an authorized commit amend changes the SHA without changing the
checked-out files. For example, GitHub can reject a push with GH007 when the
author email would expose a private address. Before the original full run,
commit `metadata_independent = true` in each existing
`[[devxkit.agent.validation.recovery.steps]]` entry whose result is independent
of the commit SHA, author and committer identity, message, timestamps, signature,
Git history, refs and reflogs. For example, a deterministic build reading only
the committed tree and declared resources can qualify.

```toml
[[devxkit.agent.validation.recovery.steps]]
index = 1
inputs = ["build.py", ".ci-cache/build-options.json"]
outputs = [".ci-cache/build.json"]
tools = ["python3"]
retry_safe = true
metadata_independent = true
```

Omit the field or set it to `false` for checks that inspect Git metadata or
whose independence is unknown. A SHA-stamping build, signature verification,
or a commit-message check must execute again. Every step from the first
ineligible step onward also executes, even if a later step is eligible on its
own. The same file, runtime, environment and log checks apply. The original
successful proof-enabled full run discards child output as described above.

```bash
devxkit ci run --expected-head "$old_sha" --evidence-dir "$evidence_dir" --json
# Record run_id. After the operator's metadata-only amend, resolve new_sha.
devxkit ci plan --recover-from "$run_id" --tree-equivalent \
  --expected-head "$new_sha" --evidence-dir "$evidence_dir" --json
devxkit ci recover "$run_id" --tree-equivalent \
  --expected-head "$new_sha" --evidence-dir "$evidence_dir" --json
```

- Both commits must exist locally, differ in SHA, and have identical Git trees
  and ordered parents. The same clean worktree, Git repository, named branch
  and committed validation configuration are required. The source and target
  snapshots permit the checked-out branch tip to move from the source to the
  target. Changes to other refs, including tags and remote-tracking refs, block
  reuse. Shallow history, grafts, replace refs, submodules, and index flags
  that hide tracked changes are unsupported.
- The source must have finished successfully in one full run and have a
  matching receipt seal, intact logs for every command, and a tree-proof
  snapshot that was stable across the run. v1.15 receipts lack this snapshot
  and cannot be used across commits. Same-SHA failure recovery retains its
  existing receipt format and fingerprint checks. DevXKit only checks the
  resulting Git identity and context. The operator performs any history change.
- A changed fingerprint ends the reusable prefix. An unverifiable source or
  target refuses the request before running commands. Use an ordinary
  `ci run --expected-head "$new_sha"` for fresh single-run evidence.
  A successful recovery records local composite coverage at the exact target,
  even when it reuses all steps or has to execute all of them. The receipt
  records both SHAs and trees, the source receipt digest, and the reuse and
  execution decision. Hosted checks and exact-target single-run gates still
  require their own evidence.

## What a local PASS means

It means the committed commands exited 0 on this machine at this exact tree,
and the tree was unchanged afterwards. It does **not** establish: required
GitHub checks, hosted-runner OS/tool differences, the wheel-smoke job unless
that command is in the contract, branch protection, or publication. For a
**selective** PASS it only establishes the recorded subset at this tree —
never the full gate. The Director still verifies exact-head hosted CI before
merge ([final gate](runbooks/final-gate.md)).

## Why native, not `act` or a self-hosted runner

Baseline measured on the #18 discovery checkpoint (not identical workloads):
DevXKit exact-head local gate 94.92 s versus hosted validate 101 s + wheel
23 s (parallel); WorkstationKit native combined gate 228 s versus hosted PR
validate 347 s and Nix 402 s (parallel).

- `act` 0.2.88 and Docker are installed on the maintainer workstation, but
  `act` does not implement all GitHub Actions features
  ([not supported](https://nektosact.com/not_supported.html)), so a green `act`
  run is not parity evidence. It was **not executed** for this feature: running
  workflows safely needs an isolated, trusted, secret-free workflow and no
  such candidate was needed to deliver the native runner.
- GitHub's [secure-use guidance](https://docs.github.com/en/actions/reference/security/secure-use)
  warns against self-hosted runners for public repositories (untrusted fork PRs
  could execute code on the host). No runner is registered and no workflow is
  changed; hosted required checks remain mandatory.

## Measured baseline (v1.10)

Exact-head full-gate run of the committed five-command contract at the v1.10
implementation commit `3dfc32bedf41` (receipt
`20261202T190543Z-3dfc32bedf41-33daaf`, private evidence, this maintainer
workstation, warm uv/pytest caches, sequential single run):

| Step | Command | Measured |
|---|---|---|
| 1 | `uv lock --check` | 0.008 s |
| 2 | `uv run --locked ruff format --check .` | 0.032 s |
| 3 | `uv run --locked ruff check .` | 0.032 s |
| 4 | `uv run --locked ty check` | 0.215 s |
| 5 | `uv run --locked pytest` | 161.427 s |
| | **full gate total** | **161.834 s** |

Representative selective subsets of the committed contract, derived from those
measured step timings (same tree, same warm caches, sequential):

- `docs-and-release-notes` rule → command 1 only: ~0.03 s of command time
  (vs ~161.8 s full) — this is the rule that carries almost all of the
  selective economy, because the full-gate cost is ~99.5% pytest.
- `tests-only` rule → commands 1, 2, 3, 5: ~161.5 s — it skips only
  `ty check` (0.215 s here, because `ty` checks `src/` only); its value is
  contract simplicity and the *guarantee* that a src-affecting command is
  never skipped for a tests-only diff, not a large timing win in this
  repository.

Limits of these numbers: one workstation, one sequential run per
measurement, warm caches (a cold first run pays uv sync and pytest
collection), and no hosted-runner hardware parity (see the historical hosted
comparison in the section above). A selective run requested for this
repository's v1.10 branch itself fell back to the full gate — the diff
touches `.project.toml`, `pyproject.toml` and `uv.lock` — which is the
fail-closed behavior working as designed, recorded by
`devxkit ci plan --selective --base <main-sha>` as
`forced_full_path`.

## Limitations

- Linux/POSIX process-group semantics; Windows is unsupported.
- Commands that daemonize out of their process group can outlive a timeout.
- Evidence is local to one machine and user; it is not tamper-proof (a user
  with the same uid can edit it).
- The tree check detects visible Git changes; ignored files (e.g. `.venv`,
  caches) may change legitimately.
- No parallelism, matrix, caching, secrets, services or artifact upload.
- Selective classification is by changed-path *name* only. A committed rule
  can be semantically wrong for a project; that is the project's own
  committed decision, recorded in evidence, and it is why unmatched paths,
  config/dependency/workflow changes and every ambiguity fall back to the
  full gate — which remains the only local evidence that counts for
  integration.

## Bounded parallel full runs

Commit the graph beside the existing validation commands and opt in at
invocation with `ci plan --parallel` or `ci run --parallel --expected-head SHA`.
The default execution order remains sequential. Each graph row binds a stable
ID to the corresponding one-based command index in contract order.

```toml
[devxkit.agent.validation.parallel]
max_parallel = 3
groups = { checks = 2, setup = 1 }
resources = { generated = 1, fixture_pool = 2 }
steps = [
  { index = 1, id = "prepare", group = "setup", needs = [], resources = [] },
  { index = 2, id = "build", group = "checks", needs = ["prepare"], resources = ["generated"] },
  { index = 3, id = "lint", group = "checks", needs = ["prepare"], resources = [] },
  { index = 4, id = "smoke", group = "checks", needs = ["build"], resources = ["fixture_pool"] },
]
```

This example binds a four-command validation contract. All fields are required,
including empty dependency and resource lists and empty resource tables. IDs
match `[a-z][a-z0-9_-]{0,63}`. The command count and each capacity are bounded
to 1–1,000. Each step belongs to one named group and claims one unit of each
listed resource. A capacity of one gives mutual exclusion. List every
command exactly once in ascending index order, keep IDs unique, and reference
declared resources, groups, and dependency IDs only. Cycles, duplicate
references, undeclared fields and malformed command lists block execution.
Audit the graph whenever the command list or isolation assumptions change.

The coordinator considers ready steps in ascending command index order and
admits the first whose group, global slots and resources are available.
It can use a slot for a later eligible step while an earlier one waits.
A single admission claims all its resources, preventing partial-acquisition
deadlocks. Declare dependencies and conflicts explicitly. The scheduler has
no project-specific knowledge of safe overlap.

Parallel execution produces an ordinary `mode: full` receipt when every
obligation runs at the target revision. Use the sequential invocation for
selective execution and recovery. Parallel receipts cannot supply recovery
proofs, including tree-equivalent recovery. `ci plan --parallel` and
`ci run --parallel` report that unsupported recovery capability before
execution. The graph and simultaneous step states live in the private atomic
receipt. Use [CI observability](ci-observability.md)
for execution, wait and performance fields.

### Ownership and cleanup

- All `ci run` and `ci recover` invocations in this version use a nonblocking,
  per-user worktree lock, including invocations with different evidence bases.
  Read-only commands can run during validation. The lock lives in the
  user-private `/tmp/devxkit-ci-locks-UID` directory and is keyed by the
  canonical worktree path. Processes using a different user, filesystem
  namespace, worktree, host, or runner version may not participate in the
  same lock. Named resource capacities scope only to the current parallel run.
- Coordinate shared ports, Docker tags/services, DB pools, caches, and
  fixtures outside this runner, or provision isolated namespaces for each
  worktree and external caller. A capacity declaration authorizes overlap
  only under the isolation assumptions of that particular contract.
- Parallel execution requires Linux with a matching `/proc` process view.
  The coordinator checks HEAD, tree, config and Git status before launch,
  during execution, and at completion. Checks sample workspace state. Commands
  that temporarily change Git-visible files can be interrupted as drift.
  Use ignored or external locations for generated state and keep other
  worktree writers out of the run.
- A failure, timeout, drift or caught SIGINT/SIGTERM stops new admissions.
  The coordinator sends TERM and, after a bounded grace period, KILL to
  owned process groups as needed. It verifies the absence of each group
  and reaps its leader before releasing capacity. Use foreground commands
  that keep children in the original group and implement their own
  owned-service cleanup. Detached processes and services launched outside the
  group are outside process-group supervision. The runner performs no global
  Docker, database, cache or fixture deletion.
- Abrupt coordinator loss or uncertain parallel cleanup leaves a HOLD marker
  in the worktree lock. Later executions refuse even with a different
  evidence base. Unknown cleanup gives a failed receipt when the coordinator
  can publish one. If the writer crashed, use the marker's run ID and the
  last private snapshot to investigate. The operator must independently
  verify no runner holds the lock, all owned groups and external resources
  are safe, and the worktree is clean before clearing the marker **in place**.
  Keep the lock inode in place to avoid concurrent lockers using different
  files. The marker is local to the lifetime of its filesystem and can be
  lost when the host clears `/tmp`. Preserve the usual operator controls
  across a reboot or namespace change.

See the [v1.18 consumer handoff](runbooks/ci-parallel-handoff.md) for the
comparison procedure and JEC/WSK adoption details.

### Same-user host slot

Add `--machine-slot` to each participating `devxkit ci run` or
`devxkit ci recover` invocation. This applies to sequential, selective,
recovery, and parallel runs. An admitted parallel run still uses its own
committed graph and concurrency limits.

The slot is shared across repositories, worktrees, and evidence bases for
one Unix UID that shares the same local `/tmp` lock inode and process
namespace. On WSL, coordinate within the same execution environment.
Other users, distributions or hosts, isolated namespaces, older versions,
and commands without the flag can still run concurrently. Coordinate those
separately before starting heavy work.

- **Busy** means a runner holds the slot. Retry after it exits. Read the
  registered worktrees' receipts with `devxkit ci observe`; pass
  `--evidence-dir` where a run used a custom base.
- **Cleanup HOLD** means a runner left a nonempty `machine.lock` marker in
  the private lock directory. It contains the absolute private run directory.
  Inspect its `result.json` if present and the corresponding worktree lock.
  A crashed runner may leave incomplete evidence. Sequential opt-in receipts
  expose `observation.cleanup` when the runner can verify or report the
  process group outcome.
- Use foreground commands that keep descendants in the original process
  group. Check external services separately. Before clearing either marker,
  independently establish that the affected runner and owned command groups
  are gone, external resources are safe, and the worktree is clean. With
  admissions paused, acquire exclusive locks on the affected files and
  truncate them in place. If any evidence is uncertain, leave HOLD in place.
