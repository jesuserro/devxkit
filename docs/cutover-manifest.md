# Workstation helper compatibility

These interfaces were developed during private DevX milestones and are included
in the first public DevXKit version, 0.9.15. Consumers can delegate reusable
operations while retaining workstation installation and configuration.

## Commands

| Legacy (Dotfiles) | DevXKit 0.9.15 | Compatibility |
|---|---|---|
| `agent-status [--json]` | `devxkit agent status [--json]` | same argv, output, exit codes; additive JSON `process_inspection`; unreadable `/proc` → exit 3 instead of "no agents" |
| `agent-tail codex\|claude\|opencode …` | `devxkit agent tail …` | same argv, output, exit codes `0/2/3/4/130` |
| `scripts/gnx-mcp-status.sh` | `devxkit gitnexus mcp-status` | Legacy parity (launcher identity, no raw argv) |
| `scripts/gnx-mcp-dedupe.sh` | `devxkit gitnexus mcp-dedupe` | Legacy parity: never suggests termination |
| `scripts/gnx-refresh-pending.sh` | `devxkit gitnexus refresh-pending` | stricter: per-index gate instead of any live MCP; stale-lock sidecars refused |
| `scripts/gnx-refresh-if-stale.sh` (historical Dotfiles main only) | `devxkit gitnexus refresh --repo workstationkit` with `branch = "main"`, `upstream = "refs/remotes/origin/main"` | parity: linked-worktree, branch, clean, local-upstream, `repoPath`, native runner drift (`RUNNER_DRIFT`), preflight, sidecar refusal, staged `--force` rebuild, 180 s bound, exact post-verification. **Difference:** a missing index is `NO_INDEX` (never initialized); the historical wrapper rebuilt it |
| `scripts/lib/gitnexus_runtime.sh` per-index inspection | packaged `assets/gitnexus/lib/gitnexus_runtime.sh` + `gnx-index-preflight.sh` | same evidence model and test seams (`GNX_PROC_ROOT`, `GNX_LSOF_BIN`) |
| — | `devxkit gitnexus status --all \| --repo` | new, read-only |

Unchanged DevXKit interfaces: `devxkit gitnexus status` (no scope) text and JSON
schema v1, `devxkit gitnexus analyze`, the explicit
`DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT` override for legacy GitNexus
helpers, and every other command group. `WORKSTATIONKIT_ROOT` does not redirect
packaged GitNexus helpers through WorkstationKit.

Behavior change in DevXKit itself: packaged `mcp-status`, `mcp-dedupe` and
`refresh-pending` now run in the caller's repository. Previously they ran in
the installed asset directory, so `refresh-pending` failed outside a Dotfiles
override. The override keeps its old working directory.

## v1.10.0 additive compatibility

- `devxkit ci plan|run` gain the opt-in `--selective --base <full-sha>` pair.
  Plain runs are unchanged: same commands, same refusal rules, same evidence
  shape plus an additive `mode: "full"`. A selective request without a
  committed `[devxkit.agent.validation.selective]` contract, or with a
  malformed one, refuses (exit 2) and never breaks a plain full run.
- Local CI evidence gains the additive fields `mode`
  (`full`|`selective`; absent means a legacy full run) and, when requested,
  `selection`. `devxkit ci status` exits 0 only for a full-gate PASS; a
  selective PASS exits 1. `devxkit workers` judges a `mode: "selective"`
  receipt as `unknown`, never PASS.
- Local CI and worker-transport child environments additionally drop
  conventional credential-bearing connection-string *names* (`DATABASE_URL`,
  `*_DSN`, `*_DB_URL`, `*_DATABASE_URL`, `*_CONNECTION_STRING`, documented
  provider connection variables). Values are never inspected or printed; the
  rule is documented name-based defense-in-depth, not a completeness claim.
  Projects needing connection configuration inside a gate command load a
  project-local dotenv in the committed command itself.

## Consumer delegation (WorkstationKit, after publication)

```sh
# nix/modules/workstation.nix wrappers
exec devxkit agent status "$@"
exec devxkit agent tail "$@"
```

Optional: materialize `~/.config/devxkit/repos.toml` from Home Manager to use
`devxkit gitnexus status --all`. WorkstationKit keeps the `gitnexus` installation,
Node runtime, post-commit hook, `make gitnexus-status` workstation
diagnostics, `agents_status.py` and `agent_runtime_health.py`.

## Before removing a consumer copy

- Select a reviewed public release with passing CI and clean-HOME wheel smoke.
- Pin the selected version or revision and test delegated arguments, output
  and exit codes against the consumer's own contracts.
- Keep canonical-branch, clean-tree and upstream checks in consumer wrappers
  that need them. GitNexus inventory and index initialization are explicit.
- Remove duplicate implementations only after delegated consumer tests pass.
  Installation and activation require separate authorization.

See [standalone validation](validation.md), [GitNexus operations](gitnexus-operations.md)
and the [DevX migration guide](devxkit-migration.md).
