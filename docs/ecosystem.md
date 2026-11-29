# Ecosystem snapshot (`devxkit ecosystem status`)

One bounded, **read-only**, typed snapshot of the repositories you listed in
the explicit inventory plus the host they run on. It reuses the typed payloads
DevXKit already owns and adds no registry, scan, task database, daemon, MCP or
second source of truth. It is the data contract a later renderer can consume;
the operational HTML renderer that consumes it is
[`devxkit dashboard build`](dashboard.md), which adds no data source of its own.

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
| `stale` | evidence exists but does not describe the current worktree (other HEAD/tree/config, dirty or blocked checkout, unfinished run) |
| `error` | collection failed; `detail` is scrubbed; other sources are unaffected |
| `skipped` | not requested (opt-in off) or the repository is unavailable |

A failing source never erases another one; `coverage` counts statuses per
source across repositories so a renderer can show completeness at a glance.

### Per-repository sources (`repos[].sources`)

| Source | Facts | Reused owner |
|--------|-------|--------------|
| `identity` | inventory name, `[project].name`, GitHub `owner/repo` slug (credentials stripped), declared branch/upstream | `.project.toml`, inventory |
| `git` | exact HEAD, branch (or detached), dirty + changed-entry count, sync ahead/behind against the **local** remote-tracking ref | `git` (no fetch) |
| `version` | declared version (`pyproject.toml` > `package.json` > plain `VERSION`), exact local tag `v<ver>`/`<ver>` (`at_head`/`elsewhere`/`absent`), installed version, independently observed version-shaped tags at HEAD (`head_tags`), nearest reachable version tag (`nearest_reachable`, historical once HEAD moved past it), declared-vs-HEAD-tag comparison | manifests, `git tag`, `importlib.metadata` |
| `project` | adoption doctor result and counts | `project summary` |
| `delivery` | readiness, blockers, validation command count (static, `executed: false`), release observation and creation readiness only with `--network` | `delivery status` |
| `local_ci` | latest local evidence **verified by the event source's strict verifier** (`events.sources.local_ci_outcome`): `current`, result, HEAD, per-step status/exit/duration; unverified runs only under `historical` | `ci` evidence + event verifier |
| `hosted_checks` | GitHub check-run summary for the exact HEAD (`scope: hosted`) | `tasks.github_source` |
| `tasks` | `--network` only: open count, readiness counts, bounded waves, unschedulable, problems, truncation | `tasks.graph` classifier / `plan_waves` |
| `ownership` | explicit worktree reservation (task, worker, provider, model, owner verdict, HEAD drift) | `route status` |
| `events` | ledger counts, source count, error-event count | `event status` |
| `toolchain` | tool count, statuses, declared/locked/effective versions, mismatched/missing/unverifiable tools | `tools status` rows |
| `knowledge` | source count by kind, missing, oldest/newest age | `knowledge sources` |

Facts are kept distinct on purpose:

- **Local vs hosted CI.** `local_ci` is exact local evidence
  (`hosted_checks: "not_evaluated"`); `hosted_checks` is GitHub's answer for
  the same HEAD and is `skipped` offline. Neither fills in the other.
- **Declared vs tag vs installed.** The installed version is that of the
  Python environment *running this devxkit*, labeled as such. It says nothing
  about another environment or a Nix profile. A local tag does not prove a
  remote one; the remote release state appears only under `--network`.
- **Declared vs observed HEAD tags.** A consumer can declare `0.0.1` in
  `package.json` while its checkout HEAD is tagged `v0.144.1`. The envelope
  therefore carries *independently observed* version-shaped local tags at HEAD
  (`head_tags`, from `git tag --points-at HEAD`, filtered to version shapes),
  the nearest reachable version tag (`nearest_reachable`, with
  `commits_behind_head`; historical once HEAD moved past it) and a
  `declared_matches_head_tag` comparison, all separate from the declared
  version and from each other. No fetch, no guessed remote latest and no
  consumer mutation is involved. With `--network`, remote release
  verification comes from the existing `delivery` source (`release_plan`),
  which actually queries the release state; a local tag is never inferred as a
  remote release. Its observational `status` is `published`, `missing`,
  `not_applicable`, `unknown`, or `error`; `can_create` remains a separate
  release-plan decision. An already-published release is therefore not
  presented as readiness to create another.
- **Sync without fetch.** `sync.basis` states that the comparison uses the
  last-fetched remote-tracking ref; a stale ref yields a stale answer, never a
  network call.

### Local CI is current only when verified

`local_ci` does not re-implement verification. It calls
`events.sources.local_ci_outcome`, which requires the same worktree, current
HEAD and tree, the current validation-config digest, a clean unblocked
checkout and the full committed step list (every step `pass`, exit 0).

| Outcome | `status` | Shown as |
|---------|----------|----------|
| verified | `ok` | `data.current: true`, `result`, `steps` |
| other HEAD/tree/config, dirty/blocked checkout, unfinished run | `stale` | `data.current: false`, last run only under `data.historical` (labelled historical, never a PASS now) |
| tampered/partial steps, malformed or conflicting evidence, unreadable | `error` | explicit `detail` |
| no evidence | `unknown` | — |

The checkout fingerprint (HEAD, tree, config digest, blockers) is taken before
and after verification and the evidence run id is re-checked; a change during
the read yields `error` ("retry") rather than a mixed answer.

### Declared version (`VERSION`)

Precedence: `pyproject.toml` > `package.json` > a plain `VERSION` file. One
shared read-only helper bounds each structured manifest to 1 MiB and
`VERSION` to 256 bytes; malformed higher manifests fall through. `VERSION` must be a regular
(non-symlink) file of at most 256 bytes holding exactly one line `X.Y[.Z[.W]]`
with optional `v` prefix and short `-`/`+` suffix; anything else is reported in
`detail` and the version stays `unknown`. It declares the repository release
only; the `installed` fact stays `unknown` (no package name) and is never
inferred as a system or Nix generation.

### Tasks (`--network`)

Uses the native task collector, `classify` and `plan_waves`; GitHub stays the
authority. Bounded to 200 open issues and 50 dependency calls. `data` carries
`counts` (ready/blocked/unknown/closed), up to 5 `waves` of at most 10
`{ref, title}` each (titles scrubbed, 80 characters), `unschedulable`, `cycles`,
problem codes and `truncated`. If anything is truncated, unreadable, cyclic or
over budget, `graph_complete` is `false`, status is `unknown`, `counts.ready` is
`0`, waves are empty and the withheld number is `unverified_ready`: an
incomplete graph never reports ready work. Offline it stays `skipped`.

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
- Every string derived from untrusted sources (errors, blockers, branch/tag/
  project/task/worker names, versions, titles, tool names) passes the one
  scrubber: URL credentials, `token/secret/password/api_key = …` assignments,
  bearer values and bare known credential formats (GitHub, GitLab, OpenAI/
  Anthropic-style keys, AWS, Slack, npm, Google, JWT) are replaced; repository
  paths become `<repo:name>` and any `/home/<user>`, `/Users/<user>`, `/root`
  becomes `~` unless `--include-paths`. Host and project sources are separate
  sections and never merged.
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
  `unknown` rather than a guessed version. Toolchain versions are the ones
  the existing `tools status` rows supply; the snapshot starts no new tool.
- Event-ledger counts are historical observations ([events](events.md)).
- No history or trend: a snapshot is one point in time. The dashboard
  renders one snapshot; it does not compare, store or replay them.
