# Ecosystem snapshot (`devxkit ecosystem status`)

One bounded, **read-only**, typed snapshot of the repositories you listed in
the explicit inventory plus the host they run on. It reuses the typed payloads
DevXKit already owns and adds no registry, scan, task database, daemon, MCP or
second source of truth. It is the data contract a later renderer can consume;
it does not render a dashboard itself.

```bash
devxkit ecosystem status [--inventory PATH] [--repo NAME]... [--network] [--quota]
                         [--include-paths] [--timeout S] [--evidence-dir DIR]
                         [--ledger-dir DIR] [--route-state-dir DIR] [--json]
```

Repositories come only from the inventory
(`--inventory` > `$DEVXKIT_REPOS_FILE` > `${XDG_CONFIG_HOME:-~/.config}/devxkit/repos.toml`),
loaded by the existing `load_inventory`. Nothing is discovered.

Exit codes: `0` complete, `2` inventory or usage error (nothing collected),
`3` the snapshot was built but at least one source reported `error` (the other
sources are still present and valid).

## Offline by default

Without flags the command performs **no fetch, no network access, no model
turn, no service connection and no credential read**. Everything below is a
local `git`, file or `/proc` read with a per-call timeout and capped output.

| Opt-in | Adds | Mechanism reused |
|--------|------|------------------|
| `--network` | hosted check-runs for the exact local HEAD; release/tag state; open issue count | `gh api` GET via `tasks.github_source`; `delivery status --ci` |
| `--quota` | per-provider quota windows | `agent usage quota` native probes (no model turn, no credential read) |
| `--include-paths` | local paths, inventory file path, process ids | none; omitted otherwise |

## Shape

`schema_version: 1`, `generator`, `generated_at`, `options`, `inventory`,
`repos[]`, `host`, `coverage`, `complete`, `error_sources`.

Every fact lives in a **source envelope**:

```json
{"status": "ok|unknown|stale|error|skipped", "collected_at": "…Z", "detail": null, "data": {}}
```

| Status | Meaning |
|--------|---------|
| `ok` | observed now from the named source |
| `unknown` | the source answered without an answer (no ledger, no declared version) — never read as "fine" |
| `stale` | evidence exists but describes a different HEAD or an unfinished run |
| `error` | collection failed; `detail` is scrubbed; other sources are unaffected |
| `skipped` | not requested (opt-in off) or the repository is unavailable |

A failing source never erases another one; `coverage` counts statuses per
source across repositories so a renderer can show completeness at a glance.

### Per-repository sources (`repos[].sources`)

| Source | Facts | Reused owner |
|--------|-------|--------------|
| `identity` | inventory name, `[project].name`, GitHub `owner/repo` slug (credentials stripped), declared branch/upstream | `.project.toml`, inventory |
| `git` | exact HEAD, branch (or detached), dirty + changed-entry count, sync ahead/behind against the **local** remote-tracking ref | `git` (no fetch) |
| `version` | declared version (`pyproject.toml`/`package.json`), exact local tag `v<ver>`/`<ver>` (`at_head`/`elsewhere`/`absent`), installed version | manifests, `git tag`, `importlib.metadata` |
| `project` | adoption doctor result and counts | `project summary` |
| `delivery` | readiness, blockers, validation command count (static, `executed: false`), release plan only with `--network` | `delivery status` |
| `local_ci` | latest exact local evidence: result, state, HEAD, per-step status/exit/duration, `matches_current_head` | `ci` evidence |
| `hosted_checks` | GitHub check-run summary for the exact HEAD (`scope: hosted`) | `tasks.github_source` |
| `tasks` | open issue count only (readiness `not_evaluated`) | task engine |
| `ownership` | explicit worktree reservation (task, worker, provider, model, owner verdict, HEAD drift) | `route status` |
| `events` | ledger counts, source count, error-event count | `event status` |
| `toolchain` | tool count, statuses, mismatched/missing/unverifiable tools | `tools status` |
| `knowledge` | source count by kind, missing, oldest/newest age | `knowledge sources` |

Facts are kept distinct on purpose:

- **Local vs hosted CI.** `local_ci` is exact local evidence
  (`hosted_checks: "not_evaluated"`); `hosted_checks` is GitHub's answer for
  the same HEAD and is `skipped` offline. Neither fills in the other.
- **Declared vs tag vs installed.** The installed version is that of the
  Python environment *running this devxkit*, labeled as such. It says nothing
  about another environment or a Nix profile. A local tag does not prove a
  remote one; the remote release state appears only under `--network`.
- **Sync without fetch.** `sync.basis` states that the comparison uses the
  last-fetched remote-tracking ref; a stale ref yields a stale answer, never a
  network call.

### Host section (`host`)

Machine facts, deliberately separate from repository task ownership:

- `processes` — this user's agent processes by `/proc` identity, tagged with
  the inventory repo whose root contains their cwd. **Presence only**: not
  busy/idle, not quota, not ownership. An unreadable process table is
  `unknown`, not an empty list.
- `quota` — `skipped` unless `--quota`. Allowlisted window fields per provider;
  `unknown`/`stale`/`error` are carried through and never mean availability.
- `capabilities` — CLI presence (`PATH` lookup, nothing executed), declared
  (not connected) MCP ids, effective skill count.

Repository `ownership` answers "who reserved this worktree"; `host.processes`
answers "which agent processes exist". A missing reservation is reported as
`reservation: null` with the note that it does not prove no writer exists.

## Privacy and bounds

- No raw logs, command output, environment, `.project.toml`/config bodies,
  credential stores, or CI step commands are included. Every field is an
  allowlist of the owner's typed payload.
- Error text and blockers pass through a scrubber: URL credentials,
  `token/secret/password/api_key = …` assignments and bearer values are
  replaced; local paths become `<repo:name>` / `~` unless `--include-paths`.
- At most 100 repositories (the inventory limit); per-source lists are capped
  (blockers 10, processes 50, tools 50, steps 50, quota windows 4); every
  string is truncated at 200 characters. One repository is a few kilobytes of
  JSON.

## Limits

- A snapshot is a point-in-time observation, not a lock, reservation or
  availability promise, and local PASS is not a hosted check.
- Sync, tag and release facts are as fresh as the local refs unless
  `--network` is given.
- `installed` covers one Python environment; non-Python repositories report
  `unknown` rather than a guessed version.
- Event-ledger counts are historical observations ([events](events.md)).
- No rendering, history or trend: a consumer reads the JSON.
