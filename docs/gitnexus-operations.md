# GitNexus cross-project operations

DevXKit owns portable GitNexus operations. WorkstationKit (Nix/Home Manager) installs
the `gitnexus` binary and Node runtime; DevXKit never installs, authenticates,
starts a watcher, terminates a process or removes a lock.

## Explicit repository inventory

Multi-repository commands read a user-owned TOML file. Repositories are never
discovered (no scan, no GitNexus registry scope) and DevXKit ships no host paths.

Resolution: `--inventory PATH` > `$DEVXKIT_REPOS_FILE` >
`${XDG_CONFIG_HOME:-~/.config}/devxkit/repos.toml`. A missing or invalid file is
a usage error (exit 2). Pass `--inventory PATH` when the default file is not
the intended inventory.

```toml
schema_version = 1

[[repos]]
name = "devxkit"            # [A-Za-z0-9][A-Za-z0-9_.-]{0,63}, unique
path = "~/src/devxkit"      # "~" expanded; relative to this file otherwise; unique

[[repos]]
name = "workstationkit"
path = "~/workstationkit"
branch = "main"          # optional: refresh refuses another current branch
upstream = "origin/main" # optional: refresh requires HEAD == this LOCAL ref
```

`upstream` is resolved locally with `git rev-parse --verify <ref>^{commit}`;
DevXKit never fetches. Use the full `refs/remotes/origin/main` form to avoid
DWIM resolution; an ambiguous ref is refused. `branch` plus `upstream`
reproduces the WorkstationKit canonical "main synchronized with fetched
origin/main" guard without duplicating it: the human fetches, DevXKit verifies.

Unknown keys are rejected so typos never widen scope. `--all` uses declared
order; repeated `--repo NAME` uses request order (duplicates collapse).

## Status (read-only)

```bash
devxkit gitnexus status                    # current repository (unchanged)
devxkit gitnexus status --all [--json]
devxkit gitnexus status --repo devxkit --repo workstationkit
```

Each entry combines the existing freshness classification (`CURRENT`,
`STALE_VS_HEAD`, `BRANCH_MISMATCH`, `POTENTIALLY_STALE`, `MISSING`, `UNKNOWN`,
plus `MISSING_PATH` / `NOT_A_REPO`) with the per-index preflight
(`ok|busy|unknown|sidecar`) when an index exists. Status never analyzes.

## Explicit refresh

```bash
devxkit gitnexus refresh --repo devxkit [--dry-run] [--timeout 180] [--json]
devxkit gitnexus refresh --all
```

Repositories are processed sequentially. Guards are checked in this order,
and each probe runs only when it can change the outcome:

1. path exists, is a Git checkout, is not a linked worktree;
2. an index exists (`NO_INDEX` otherwise; see below);
3. metadata `repoPath` exists and resolves to the inventory path (copied or
   foreign indexes fail closed; read-only `status` exposes the
   provenance separately from its historical freshness classification);
4. a named branch is checked out (detached HEAD is refused), equal to the
   inventory `branch` if set; working tree clean;
5. HEAD equals the local `upstream` ref if set (no fetch);
6. drift: commit/branch drift from metadata, or, when metadata is
   commit-current, a bounded native `gitnexus status` (60 s) run through the
   packaged runtime. `up-to-date` is `FRESH`; `stale` is `RUNNER_DRIFT`
   (analyzer/dependency identity changed); any failure, timeout or
   unrecognized output is `UNKNOWN` (no refresh);
7. per-index preflight (BUSY / UNKNOWN / STALE_LOCK);
8. staged full rebuild (`gitnexus_analyze_here --force --skip-agents-md
   --skip-skills`), unless `--dry-run`;
9. exact verification: same HEAD and branch, clean tree, metadata
   `lastCommit` = HEAD, metadata `branch` = current branch exactly, `repoPath`
   = inventory path, `upstream` unchanged, analyzer process group exited.

| Outcome | Meaning |
|---|---|
| `FRESH` | commit-current and native status up-to-date; no preflight, no analyze |
| `REFRESHED` | drift + free index; rebuilt and exactly verified (step 9) |
| `WOULD_REFRESH` | `--dry-run` only (`drift` = `STALE_VS_HEAD`, `BRANCH_MISMATCH` or `RUNNER_DRIFT`); never analyzes |
| `NO_INDEX` | no existing index; initial indexing is `devxkit gitnexus analyze` in that repo |
| `MISSING_PATH` / `NOT_A_REPO` | inventory entry unusable |
| `REFUSED_WORKTREE` | linked worktree; refresh the primary checkout |
| `REFUSED_REPO_PATH` | metadata `repoPath` missing, unreadable or not the inventory path |
| `REFUSED_BRANCH` | detached HEAD, or inventory `branch` differs |
| `REFUSED_DIRTY` | working tree dirty |
| `REFUSED_UPSTREAM` | local `upstream` ref missing, ambiguous or not equal to HEAD |
| `BUSY` | exact holder or a writer targeting this repository |
| `UNKNOWN` | inspection or native status incomplete; fail closed |
| `STALE_LOCK` | recovery sidecar (`lbug.lock`, `lbug.wal`, …) without holder; manual recovery |
| `REFRESH_FAILED` | analyzer non-zero exit or timeout; no deletion or retry |
| `REFRESH_UNVERIFIED` | analyzer succeeded but step 9 failed |

Exit codes: `0` all fresh/refreshed, `1` any refresh failure, `2`
usage/inventory, `3` any refusal or blocked index.

**Missing index policy:** refresh never initializes an index. Historical
Dotfiles `gnx-refresh-if-stale.sh` behavior rebuilt a missing index; DevXKit
requires a separate, explicit `devxkit gitnexus analyze` in the selected
repository (or a future documented opt-in, not implemented). Initial indexing
of a newly inventoried canonical checkout is a separate authorized task.

GitNexus graph navigation is useful after exact canonical freshness for the
assigned base. It is not sole completeness evidence: an exact index can omit
callers, including tests. Confirm callers and edit risk with `rg` and focused
tests. See [operational flow](runbooks/operational-flow.md#code-intelligence).

### Timeout and process safety

The analyzer and the native status run in a new session/process group with
output in a private temporary file, not a pipe, so a descendant that keeps
stdout open cannot hang DevXKit. On timeout DevXKit sends SIGTERM, waits up to 5 s,
then SIGKILL, **only to the process group it created**, and only while that
group's leader is still unreaped, so the group id cannot have been reused.
The JSON `analyzer` object records `pgid`, `timed_out`,
`signals_sent_to_own_group` and `group_exited`. The report then states that
only those groups were signalled. On a normal exit, remaining members of the
group are observed but never signalled; the result is `REFRESH_UNVERIFIED`.
No pre-existing process is ever signalled, and no lock or index file is
removed.

A busy index never blocks another repository: per-index evidence (exact
`lsof` holders of the DB family, repo-scoped `analyze`/`wiki` writers) is
evaluated independently; unrelated MCP servers are ignored. A preflight is
a snapshot, not a reader lock; the native GitNexus writer lock stays
authoritative.

`devxkit gitnexus refresh-pending` (current repository, pending marker) uses the
same per-index preflight and keeps the marker on BUSY/UNKNOWN/STALE_LOCK.

## Agents in linked worktrees

From the assigned worktree root, collect the checkout identity and the
registered canonical index report separately:

```bash
devxkit agent preflight --local-only --json
devxkit gitnexus status --json
devxkit gitnexus status --repo devxkit --json
```

Use the actual inventory name. Verify the registered alias with `gitnexus list`
and match its path to the canonical entry. From the worker root, compare the
two absolute common directories using that verified path:

```bash
git rev-parse --path-format=absolute --git-common-dir
git -C "$CANONICAL_PATH" rev-parse --path-format=absolute --git-common-dir
```

Record the assigned full base SHA separately from the worker's current HEAD,
branch and dirty state. With matching common directories, a CURRENT canonical
entry, `repo_path_matches: true`, `evidence_scope: checkout_freshness` and
`indexed_head` equal to the assigned base, label the graph **baseline only**.
It covers the base, even after the worker commits. Worker freshness, changed
scope and risk remain unverified by that graph. A mismatch leaves even the
base unverified.
The inventory entry describes its own checkout, not the worker. Even a
CURRENT main index may be behind a feature worktree. `linked_worktree` and
`evidence_scope` in status expose local context: `checkout_freshness` describes
a current primary checkout with matching metadata `repoPath`, `baseline_only`
signals own-path indexed metadata with limited applicability, and
`unverified` indicates foreign or missing `repoPath`, absent commit or
incomplete checkout identity evidence. `repo_path_matches` is true, false or null. Linked status
compares Git directory and common directory; a .git file alone is insufficient.
A linked worktree's local metadata is at most baseline evidence, even if its
commit matches; copied index provenance is not established by commit freshness alone.

If MCP is unavailable, the canonical CLI can supply navigation hints using
the explicitly registered repository alias (verify with `gitnexus list`):

```bash
gitnexus query --repo REGISTERED_ALIAS "search concept"
gitnexus context --repo REGISTERED_ALIAS SYMBOL
gitnexus impact --repo REGISTERED_ALIAS SYMBOL --direction upstream
gitnexus detect-changes --repo REGISTERED_ALIAS --scope compare --base-ref BASE_SHA
```

The last command operates against the selected repository's Git/diff context.
Do not treat its output as the linked worktree diff without verifying that
context. A differing SHA, branch mismatch, dirty tree, missing metadata or
incomplete graph is baseline/unverified evidence; never infer LOW risk.
Use `git diff <assigned-base> HEAD`, `git diff HEAD`, `rg` in the actual worktree,
and focused tests to establish actual callers, changed paths and behavior.

After the final gate, the Director/operator may preview guarded refresh on the inventory's canonical main
checkout with `devxkit gitnexus refresh --repo devxkit --dry-run --json`, then,
with authority and after reviewing the guards, execute
`devxkit gitnexus refresh --repo devxkit --json`. A linked worktree remains
ineligible. Its stale or incomplete index evidence leaves worker risk UNKNOWN. Keep existing locks and index files in place; no copying,
watchers or discovery scans. WorkstationKit owns binary provisioning and host
launchers; its documentation may link here.
