# Local exact-revision CI

`devxkit ci` runs the project's own committed validation contract against one
exact commit in one clean, already-assigned worktree and records private local
evidence. It is a convenience for fast, reproducible local gates. It is **not**
GitHub Actions, not a workflow engine, and its result is never a hosted check.

## Commands

| Command | Effect |
|---------|--------|
| `devxkit ci plan [--expected-head SHA] [--json]` | Read-only. Lists the commands that would run, how each would be executed, and any blockers. Exit 1 when not ready. |
| `devxkit ci run --expected-head SHA [--timeout-seconds N] [--evidence-dir DIR] [--json]` | Runs the commands. Writes only to the private evidence directory. |
| `devxkit ci status [--run-id ID] [--evidence-dir DIR] [--json]` | Read-only. Shows the latest (or named) evidence and whether it matches the current HEAD. Exit 0 only for a complete local PASS at the current HEAD. |

Exit codes for `run`: `0` pass, `1` command failure or drift, `2` refused
(nothing executed), `124` timeout.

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
- **No credential exposure.** The child environment drops variables whose names
  look like credentials (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*API_KEY*`,
  `*AUTH*`, …); only the count is reported. Stdin is closed. No network or
  GitHub write is performed by the runner itself.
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
(`pass`|`fail`|`timeout`|`drift`|`incomplete`), `scope: "local"`,
`hosted_checks: "not_evaluated"`, `claim`, `head`, `tree`, `expected_head`,
`final_head`, `final_tree`, `config_sha256`, `steps[]` (`index`, `command`,
`mode`, `status` = `pass`|`fail`|`timeout`|`drift`|`not_run`, `exit_code`,
`duration_seconds`, `reason`, `log`), `duration_seconds`, `evidence_dir`.

## What a local PASS means

It means the committed commands exited 0 on this machine at this exact tree,
and the tree was unchanged afterwards. It does **not** establish: required
GitHub checks, hosted-runner OS/tool differences, the wheel-smoke job unless
that command is in the contract, branch protection, or publication. The Director
still verifies exact-head hosted CI before merge ([final gate](runbooks/final-gate.md)).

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

## Limitations

- Linux/POSIX process-group semantics; Windows is unsupported.
- Commands that daemonize out of their process group can outlive a timeout.
- Evidence is local to one machine and user; it is not tamper-proof (a user
  with the same uid can edit it).
- The tree check detects visible Git changes; ignored files (e.g. `.venv`,
  caches) may change legitimately.
- No parallelism, matrix, caching, secrets, services or artifact upload.
