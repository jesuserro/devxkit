# Agent runtime observability (`devxkit agent status`, `devxkit agent tail`)

Two read-only commands that answer "which agents are running here?" and "what
has this session said?" without a model, daemon, signal, prompt or spawned
process. They are a stdlib port of Dotfiles v1.0.73
`scripts/agent_observability.py` (blob `b2d6d0919d`) into
`src/devxkit/agent/observability.py`; arguments, output and exit codes are
unchanged so WorkstationKit can delegate:

```sh
# WorkstationKit wrappers, only after a published DevXKit release is pinned
exec devxkit agent status "$@"
exec devxkit agent tail "$@"
```

`devxkit agent inventory` (harness offerings) and WorkstationKit `make agents-status`
(CLI version/owner inventory, installation scope) are separate.

## Safety and portability contracts

- **No termination or orchestration:** the source and port contain no
  `os.kill`, `signal.`, `subprocess`, `input(` or stdin reads (asserted by
  tests). OpenCode is read in-process via SQLite `mode=ro` +
  `query_only`.
- **No secret leakage:** process discovery reads `stat`, `exe`, `cwd`, fd
  link targets and only the first three argv tokens for classification;
  raw argv and `/proc/*/environ` are never read into output. Tail emits only
  allowlisted assistant text. DevXKit extends best-effort redaction with GitLab
  `glpat-`, Google `AIza…`, npm `npm_…`, PEM private-key headers and
  `password|secret|token|api_key… = value` assignments.
- **Host assumptions:** Linux-style `/proc` is required for process
  discovery. DevXKit deviation: when the process table is unreadable,
  `status` reports `process_inspection: "unavailable"` and exits `3` instead
  of claiming "No agent processes found". Session sources honor `CODEX_HOME`,
  `CLAUDE_CONFIG_DIR`, `XDG_DATA_HOME` and explicit `--*-home` flags; no
  host path, WorkstationKit checkout or Nix wrapper is needed (`.claude-wrapped`
  and `.opencode-wrapped` are merely recognized executable names).

## `devxkit agent status [--json]`

Lists processes owned by the current user whose **real executable** is Codex,
Claude Code (`claude`/`.claude-wrapped`), `cursor-agent` or OpenCode. Shells,
`timeout`, `env`, `nix` and similar wrappers are never matched by their
command text. Interpreter-hosted agents (e.g. `node …/cursor-agent/…`) match
only when the script path names the agent. Zombies are skipped.

| Field | Meaning |
| --- | --- |
| `identity` | `pid:starttime_ticks`; a reused PID has a different identity |
| `duration_seconds` | now − (boot time + start ticks); null if boot time is unreadable |
| `project` / `repo_root` / `worktree` | nearest validated `.git` dir/`gitdir:` file above the process cwd |
| `mode` | fixed allowlist token only (`app-server`, `exec`, `print`, …), never raw argv |
| `state` | `RUNNING` (process present, not stopped) or `UNKNOWN` (e.g. stopped) |

`RUNNING` never means busy, idle or waiting for input; silence is not
inferred. Environment variables and raw command lines are never read into
output. Raced or unreadable entries are skipped, not guessed.

## `devxkit agent tail codex`

```text
devxkit agent tail codex [--latest | --pid PID | --session ID] [--lines N]
                 [--start-ticks TICKS] [--follow-log] [--no-follow]
                 [--timeout SECONDS] [--cwd DIR] [--codex-home DIR] [--exact-cwd]
```

Source: native Codex JSONL under `$CODEX_HOME/sessions` (default `~/.codex`),
`YYYY/MM/DD/rollout-*-<id>.jsonl`. Only `response_item` / `message` with
`role: assistant` and `output_text` parts are printed (best-effort secret
redaction and ANSI/control stripping). User/developer messages, tool
calls/outputs, reasoning, token/rate events and `session_meta` content are never
emitted. Native `session_meta.id` must match the filename, otherwise the file is
ignored.

Selection:

- **default** — the unique session of the current project/worktree that a live
  Codex process provably holds open; follows it. None → explains and suggests
  `--latest`; several → lists candidates and asks for `--session`.
- **`--latest`** — newest session whose recorded cwd equals the current cwd or
  resolves to the same validated repo root (worktrees are distinct roots).
  Works for terminated sessions; prints history and does **not** follow unless
  a live identity is proven. Identical newest timestamps fail closed.
- **`--session ID`** — exact id or unique prefix (≥ 8 chars).
- **`--follow-log`** (only with `--latest` or `--session ID`; rejected with
  `--pid`, default selection or `--no-follow`) — follows that exact rollout
  file by append, **without claiming any PID**. Use this when the writer
  appends and closes the file rather than keeping an open file descriptor. Timeout is mandatory: default 120 s, max 3600 s (exit 4). It ends on the
  first `task_complete` appended *after* the history was read (earlier events
  never stop it; the event is reported as a log event, not as success), on
  timeout, or if the file is replaced/truncated (inode/dev check, no
  re-binding). The timeout is checked every poll, so continuous writes cannot
  extend it. A record over 256 KiB is skipped up to its newline; its tail is
  never interpreted. Plain `--latest` is unchanged (historical, no follow).
- **`--pid PID`** — the PID must be a live Codex process of this user *and*
  hold exactly one rollout file open. A PID that merely shares a cwd is
  refused ("cannot prove binding"). Writers that append and close the rollout file cannot satisfy this binding;
  use `--latest --follow-log` / `--session ID --follow-log` instead.
- **`--exact-cwd`** — with `--session FULL_ID` and an explicit `--cwd`: refuse prefixes
  and require the rollout's native cwd to equal `--cwd` exactly (used by the explicit
  Herdr observer; other agents refuse the flag). `--start-ticks` is likewise refused
  by every agent but Codex, and `--pid` binds the same verified `pid:starttime` process.
- **`--start-ticks TICKS`** — only with `--pid`; additionally requires the exact
  `/proc/PID/stat` starttime observed by the caller, so a recycled PID fails
  closed. `devxkit herdr cockpit observe` always supplies this identity guard.

Bounds: ≤ 300 rollout files scanned newest-first, no symlinked directories or
files, real path must stay inside the sessions root, ≤ 256 KiB per JSON line
(longer lines skipped), history read from at most the last 8 MiB, unterminated
trailing lines buffered until complete, output lines capped at 2000 chars,
`--lines` 1..1000.

Live binding (default/`--pid`) requires the process's open fd to be the same
inode and device as the rollout file, plus `pid:starttime` identity re-checked
on every poll. Follow: polls the file (0.5 s), re-checks `pid:starttime` every poll, stops if
the log is replaced or truncated (no automatic re-binding). When the process is
gone it drains the log and reports "observed process … no longer present;
exit status unknown, and this does not by itself mean the task completed". It
never claims an exit code (not obtainable for a non-child PID) or task success
from silence or exit. Only explicit `task_started`/`task_complete` log events
are echoed, labelled as log events; a `codex app-server` may keep running
after `task_complete`, so that event does not end the follow. `--timeout`
bounds follow time (exit 4).

Exit codes: `0` ok / finished observed, `2` usage, `3` unresolved, ambiguous or
unproven binding, `4` follow timeout, `130` interrupted. Never reads stdin,
needs no TTY, sends no signals, spawns no processes. Diagnostics go to stderr
prefixed `[agent-tail]`; stdout is assistant text only.

## `devxkit agent tail claude` (historical read; explicit-session log-only follow)

```text
devxkit agent tail claude (--latest | --session UUID) [--lines N] [--cwd DIR] [--claude-home DIR]
devxkit agent tail claude --session FULL_UUID --cwd WORKTREE --follow-log --timeout SECONDS
```

Source: `$CLAUDE_CONFIG_DIR` (default `~/.claude`)`/projects/<cwd with every
non-alphanumeric char → "-">/<uuid>.jsonl`. The supported format has `type`, `isSidechain`, `cwd`, `sessionId`,
`message.{role,content[]}` with part types `text`/`thinking`/`tool_use`/
`tool_result`. Only main-thread (`isSidechain: false`) `type: assistant`
records' `text` parts are printed (redacted/sanitized as for Codex);
user records, thinking, tool use/results, sidechains, `<synthetic>` and
metadata never are. Fail closed unless: the project directory equals the
**exact** realpath of `--cwd` (no repo/subdir fuzzy match), the file is a
regular non-symlink file owned by the current user, and the first record
carrying `cwd`+`sessionId` matches the exact cwd and the filename UUID.
`--session` needs the full lowercase UUID (no prefix); `--latest` fails on identical
mtimes. `--pid` and the default (live) selection are refused: no exact
liveness evidence exists. Same bounds as Codex (≤ 300 files, 256 KiB lines,
last 8 MiB, `--lines` 1..1000).

### `--follow-log` (explicit session only)

Follows that exact file by append, **without claiming any PID or process
identity**. Accepted only with `--session FULL_UUID` (never `--latest`, `--pid`
or `--no-follow`; exit 2). Everything above still applies: exact `--cwd`
project directory, regular non-symlink current-user file, verified first
native record, and every appended record must itself carry the exact `cwd`,
`sessionId`, `isSidechain: false` and `type: assistant` (same text-only
allowlist and redaction).

- History is printed first (`--lines`), then appends are polled every 0.5 s
  from the end of the last *complete* line read; an unterminated trailing line
  is buffered until its newline arrives (never parsed early).
- `--timeout` is mandatory-bounded: default 120 s, max 3600 s (exit 2
  otherwise). It is checked every poll, so continuous writes cannot extend it.
  **Timeout (exit 4) is the normal end**: Claude logs have no native
  task-completion event DevXKit trusts, so no end of transcript, silence,
  `end_turn` or timeout is reported as completion or success.
- If the path is replaced (inode/device change), removed or truncated, the
  follow stops with exit 3 and does not re-bind.
- A record over 256 KiB is skipped up to its newline; its remainder is never
  interpreted.
- Exit codes: `4` timeout, `3` unresolved/rotated/unsafe, `2` usage, `130`
  interrupt, `0` only when the reader closed stdout (broken pipe) or no
  follow was requested.

**Director-launch integration contract** (for a later explicit hook, e.g.
the Herdr observer in #10): the director already knows the full session UUID
and worktree path at headless launch. It runs the command above as a
separate, bounded, read-only observer; stdout is assistant-visible text only,
stderr carries `[agent-tail]` diagnostics. Callers must not treat exit 4 or
stream end as success/failure of the agent, and must obtain process liveness
separately (`devxkit agent status`) if they need it.

Native-format evidence: checked read-only against a local Claude Code session
by key names/types only (no values): assistant records carry `type`,
`isSidechain`, `cwd`, `sessionId`, `message` and are appended one content
block per line. Tests use synthetic sessions only.

## `devxkit agent tail opencode` (historical read; explicit-session log-only `--watch`)

```text
devxkit agent tail opencode (--latest | --session ses_ID) [--lines N]
                 [--cwd DIR] [--opencode-db FILE]
                 [--activity | --activity-only]
                 [--watch [SECONDS] --timeout SECONDS]
```

Source: `$XDG_DATA_HOME/opencode/opencode.db` (default
`~/.local/share/opencode/opencode.db`), SQLite opened with URI `mode=ro` plus
`PRAGMA query_only=ON`. Version-aware schema support:

| Schema | Tables | Visible narrative |
| --- | --- | --- |
| **Native v2** (current OpenCode Go) | `session_v2`, `session_message`, optional `session_part` | `session_message.type='assistant'` content parts with `type=text` (or `session_part` rows when present for that session) |
| **Legacy** | `session`, `message`, `part` | `message.role=assistant` + `part.type=text` |

When both shapes exist, **v2 is preferred** for the exact cwd. Fail closed
unless the DB is a regular non-symlink file owned by the current user
(≤ 16 GiB), the session `directory` equals the **exact** realpath of `--cwd`,
`parent_id IS NULL` (top-level / main sessions only), and the id matches
`ses_[A-Za-z0-9]{10,64}` (`--session` needs the full id). Tool parts/results,
user text, reasoning, model and metadata are never printed on stdout. Bounds:
≤ 2000 rows, text ≤ 256 KiB per part (larger parts skipped), total ≤ 8 MiB,
5 s query deadline. `--latest` fails on identical `time_updated`. `--pid`,
`--follow-log` and live selection are refused. No signals are sent.

### Distinct outcomes (stderr notes; exit 3 unless noted)

| Outcome | Meaning |
| --- | --- |
| unsupported schema | DB lacks both v2 and legacy table sets |
| DB read / unexpected shape | supported table names present but query/shape fails (distinct from no session) |
| no verified session | exact cwd / top-level id not found (or unsafe DB) |
| ambiguous latest | two newest sessions share `time_updated` |
| empty visible text | session verified but no assistant `text` parts (exit **0**) |
| ok | assistant-visible lines on stdout (exit **0**) |

### Runtime vs activity vs narrative

These concerns stay separate on purpose:

- **Runtime** — `devxkit agent status`: process presence only (`RUNNING` ≠
  busy/idle/complete).
- **Activity** — `devxkit agent tail opencode … --activity` (or
  `--activity-only`): recent tool **names and counts** on stderr. Never
  arguments, results, reasoning, paths from tool state, or raw JSON.
- **Visible narrative** — default stdout: assistant-visible text only.

### Watch polling

`--watch [SECONDS]` (default interval 2s when the flag is present; range
0.5–60) requires `--timeout SECONDS`. It re-reads the historical DB
read-only, pins the initially verified session (so `--latest` cannot drift to
a newer session), prints newly observed visible lines using bounded
snapshot/overlap semantics (repeated lines are not dropped), and reports
activity changes even for tool-only/`empty_text` sessions. A watch timeout
exits `4`. **Silence, an idle gap, or a still-running OpenCode process never
means the task completed**; OpenCode historical DB has no `task_complete`
stop signal comparable to Codex follow-log.

Supported agent kinds for `tail`: `codex` (live/historical), `claude`
(historical plus explicit-session log-only `--follow-log`) and `opencode` (historical
plus bounded log-only `--watch`). Claude and OpenCode never prove a live process. **Cursor is not supported and fails closed (exit 2)**:
its transcripts (`role`/`message.content` keys) carry no exact cwd/session
metadata in their rows, so no strong mapping to a project exists; no support is
faked.

## Evidence and limits

- Tests: `tests/test_agent_observability.py` (ported suite plus DevXKit cases)
  use synthetic `/proc` trees and JSONL/SQLite sessions and run through
  `python -m devxkit.main agent …`. Public fixtures use synthetic session ids
  and paths only — never real local transcripts.
- Not proven: following a real live Codex process holding its rollout open,
  other agents' log formats, and consumer delegation (a WorkstationKit change after
  a published DevXKit release). Live OpenCode verification is optional and
  read-only; do not commit real session ids, paths or transcript text.

## Provider quota inventory (`devxkit agent usage quota`)

Read-only, versioned (`schema_version: 1`), JSON with `--json` and concise text
otherwise. Per provider it reports four separate facts: `quota` (provider windows),
`history` (observed tokens), `context` and `estimated_cost`. Nothing is converted
between them. It never runs a model turn, reads credential stores, scrapes a console,
calls a paid endpoint or uses an overage/fallback path.

| Provider | Quota source | History | Notes |
|----------|--------------|---------|-------|
| Codex | `codex app-server` stdio JSON-RPC: `initialize`, `initialized`, `account/rateLimits/read`; bounded by `--timeout`, child killed on every exit | `.agent-runs` | Allowlisted: `usedPercent`, `windowDurationMins`, `resetsAt`, `limitId`, `planType`, `rateLimitReachedType`, `ordinaryUsageAllowed`. Account ids, credits and reset-credit entries are dropped. Runs from a neutral temporary directory. |
| Claude | Explicit `--claude-statusline` snapshot of the documented status line stdin JSON (preferred), else `rate_limit_event` in an explicit `--claude-log` stream-json file (no discovery) | none | Statusline: allowlisted `rate_limits.five_hour` / `seven_day` `used_percentage` (0–100) and `resets_at` (epoch); all other fields ignored. Present only for Pro/Max/Ultra subscribers after the session's first response; windows vanish once reset. No capture timestamp exists, so freshness is `unknown` unless the reset passed or the file is older than `--stale-after`: routing never treats it as fresh. Stream-json log: allowlisted `status`, `resetsAt`, `rateLimitType`, `isUsingOverage`, `overageStatus`; no percentage. Log mtime is only a stale upper bound. |
| OpenCode | unknown (Go usage needs an explicit authorized credential; auth stores are never read) | `opencode stats --json --days N`, `.agent-runs` | `cost` is shown only as an estimate reported by OpenCode. |
| Cursor | unknown (no documented quota source; `agent about`/`status` report plan tier and auth only) | `.agent-runs` | An in-session usage display is not verified subscription quota. |

`percent_remaining` is derived only from a valid `usedPercent` (0–100); invalid windows
are dropped. A window is `stale` when its reset time has passed or the snapshot is older
than `--stale-after` seconds (default 1800), and `unknown` when it has no valid reset time.
`context` is `unknown` for all providers: no credential-free source is supported.

The Claude status line snapshot is an operator opt-in: the operator's own status
line command may save its stdin JSON to a private file (mode 0600), and that path is
passed explicitly. DevXKit never edits Claude settings, discovers snapshots, reads
transcripts or credentials, or runs a model turn to refresh quota.
Reads are bounded to 1 MiB even if the file grows during the read. A minimal
capture persists only the two allowlisted windows' `used_percentage` and
`resets_at`, atomically with mode 0600, never the full stdin (session, transcript
path, cwd, cost, spend limit). No live snapshot is assumed to exist: until an
operator enables such a status line, Claude quota stays `unknown`:

```sh
#!/bin/sh
# Claude Code status line command (operator-owned; DevXKit never installs it).
umask 077
dir="${XDG_STATE_HOME:-$HOME/.local/state}/claude-quota"
mkdir -p "$dir"
tmp=$(mktemp "$dir/.rate-limits.XXXXXX") || exit 0
jq -c 'def w: if type == "object" then {used_percentage, resets_at} else null end;
  {rate_limits: {five_hour: (.rate_limits.five_hour | w),
                 seven_day: (.rate_limits.seven_day | w)}}' > "$tmp" \
  && mv "$tmp" "$dir/rate-limits.json" || rm -f "$tmp"
printf 'quota snapshot saved\n'
```

Then: `devxkit agent usage quota --provider claude --claude-statusline
"${XDG_STATE_HOME:-$HOME/.local/state}/claude-quota/rate-limits.json"`. DevXKit does
not read third-party usage caches such as a Herdr agent-usage
`~/.claude/statusline/.usage-cache.json`; their schema and upstream source are not
documented here. OpenCode Go
subscription usage has no documented read-only CLI source (`opencode stats` is
historical tokens and an estimated cost, not quota), so it stays `unknown`
unless the operator opts in to quota-axi below.

### Optional quota-axi source (`--quota-axi`)

`devxkit agent usage quota --quota-axi` opts in to exactly one bounded call
(`--timeout`) to an already-installed `quota-axi` CLI:
`quota-axi --provider <list> --no-credential-refresh --json --max-age 90s`.
Without the flag quota-axi is never called and the output is unchanged. With
it, `effects` states that quota-axi delegates to existing vendor
authentication without credential refresh.
DevXKit never installs it and never passes `--allow-claude-inference`,
`--allow-keychain-prompt` or `--full`.

Authentication boundary: quota-axi is an external tool that delegates to the
existing vendor authentication of the CLIs it reports on (it may read their
local sessions). DevXKit itself reads no credentials or secrets, requests no
credential refresh and never forwards a `QUOTA_AXI_SNAPSHOT` fixture (the
variable is removed from the child environment), so a fixture is never read
as live data.

Precedence: native Codex `app-server` first (quota-axi only fills Codex when
the native probe is `unknown` or `error`; an explicit rejection such as
`ordinary_usage_allowed: false` or `rate_limit_reached_type` is never
replaced); explicit `--claude-statusline` or
`--claude-log` first for Claude; Cursor and OpenCode Go come from quota-axi.
A missing binary is `unknown`; a timeout, non-zero exit, oversized or non-JSON
output is `error`.

Normalization accepts only `schemaVersion` 5 and allowlisted windows
(`percentRemaining` 0–100 and `resetsAt` with an explicit offset):

| Provider | Windows |
|----------|---------|
| Claude | `five_hour` (300 min), `seven_day` (10080 min) |
| Codex | `five_hour` (300 min), `weekly` (10080 min) |
| Cursor | `included_usage`, `auto_usage`, `api_usage` (monthly; not equivalent, each carries its own `scope`) |
| OpenCode Go | `rolling` (duration not reported), `weekly`, `monthly` |

Cursor `spend_limit` and `grok_bot` are not implementation-model quota: they
appear only by id in `excluded_windows` and never change the routing cost
policy. `observed_at` is the document `generatedAt`, or the provider's
`state.refreshedAt` when the reading was reused (`state.reused: true`);
freshness is judged against the time after the call returns. Unsupported
schema, missing or offset-less timestamps, a future `generatedAt` or
`refreshedAt`, a reused reading without `refreshedAt`, several lanes for one
provider, `notSetUp`, and a missing, duplicated or malformed allowlisted
window make the provider `unknown`. A window is `fresh` only when quota-axi
reports the provider fresh, the observation is within `--stale-after` and the
reset is still in the future; otherwise `stale` or `unknown`. Account keys,
locators, plans, pace and spend amounts are never emitted.

When `route plan --quota-file` reads a saved inventory, an entry from this
source is also judged by its own `observed_at`: missing, malformed, future or
older than `--stale-after` makes it `unknown`, even if the file's
`generated_at` is fresh. Other sources and the cost policy are unchanged.

For routing, save the inventory and pass it explicitly:
`devxkit agent usage quota --quota-axi --json > quota.json` then
`devxkit route plan --quota-file quota.json`.
