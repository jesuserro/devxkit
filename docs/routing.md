# Agent routing and worktree ownership (`devxkit route`)

`devxkit route` answers two separate questions with evidence, and launches
nothing:

1. **Which declared provider/model should do this task?** (`route plan`, pure
   selection, read-only.)
2. **Who is the one writer of this worktree?** (`route claim`, `route handoff`,
   `route status`: an explicit, private, owner-only reservation.)

It is not an orchestrator: no daemon, no launcher, no watcher, no signal, no
process stop, no model call, no remote mutation, no second task authority.
GitHub issues stay the task authority; the event ledger ([events](events.md))
stays the evidence ledger.

## Declared policy (`[devxkit.routing]`)

Routing only considers what the project declares, in `.project.toml` (or a
file passed with `--policy`). There are no defaults: a missing table is a
refusal, and `subscription_only` must be an explicit boolean.

```toml
[devxkit.routing]
schema_version = 1
subscription_only = true

[[devxkit.routing.candidates]]
provider = "claude"            # codex | claude | opencode | cursor
model = "sonnet"               # the only model this entry allows
billing = "subscription"       # explicit: subscription | metered
capabilities = ["implement", "review"]
max_complexity = "high"        # low | medium | high
priority = 20                  # lower is preferred; default 100
allow_unverified_quota = true  # opt in to ranking on stale/unknown quota
# cost_authorized = true       # explicit cost policy; absent by default
```

Claude and OpenCode Go are routable by this declaration alone; they do not
need the legacy execution backend registry. That registry is consulted only as
**cost metadata**: a backend marked `manual_only` / high `cost_profile`
(Cursor) is excluded with `cost_policy_required` unless the candidate carries
an explicit `cost_authorized = true`. `metered` billing is excluded under
`subscription_only`, and otherwise also needs `cost_authorized`. No API-key
variable is read, there is no paid fallback, and Cursor is never launched or
opened (no IDE).

## `route plan`

```bash
devxkit route plan [--complexity low|medium|high] [--capability NAME]...
  [--policy PATH] [--worktree PATH] [--claude-log PATH] [--quota-file PATH]
  [--stale-after S] [--timeout S] [--json]
```

Evidence, all read-only and bounded:

- **Installed native CLI**: `PATH` lookup of `codex`, `claude`, `opencode`,
  `cursor-agent`. Nothing is executed to check.
- **Quota snapshot**: the existing `usage_quota` probes
  (`devxkit agent usage quota`), which run no model turn, read no credentials
  and scrape nothing; or a saved `usage quota --json` via `--quota-file`
  (regular file, 1 MiB, older than `--stale-after` counts as unknown).

Quota is judged per provider:

| State | Meaning | Effect |
|-------|---------|--------|
| `verified` | native snapshot, every numeric window fresh with capacity | eligible, ranked first |
| `exhausted` | a fresh window at 0 % remaining, a rejected status that has not provably reset, or `ordinary_usage_allowed=false` | excluded |
| `unverified` | stale, unknown or error evidence | never claimed available; eligible only with `allow_unverified_quota`, always ranked below verified |

Ranking is deterministic: `(verified before unverified, priority,
more headroom, provider, model)`. Every excluded candidate lists its reasons
(`quota_exhausted`, `quota_unverified`, `cost_policy_required`,
`paid_billing_not_allowed`, `complexity_above_ceiling`,
`capability_missing:X`, `cli_not_installed`). `selected` is `null` and
`fallback` is always `null` when nothing qualifies: there is no automatic or
paid fallback, and alternatives in `ranked` are for the Director's explicit
choice. The plan also reports `launch_plan.launched: false`; it creates no
reservation and no fake live owner. Exit `0` when a route exists, `1` when none.

## Ownership: claim, handoff, status

The reservation is one owner-only JSON file per `(canonical worktree, git
common dir)` under `${XDG_STATE_HOME:-~/.local/state}/devxkit/routing/<key>/`
(`0700` directories, `0600` file, refused if symlinked, foreign-owned,
group/other-accessible or inside the worktree). It is written atomically
(temp file, fsync, rename) under an exclusive `flock`, so concurrent attempts
serialize and exactly one wins. It binds the canonical worktree, repository,
task, HEAD and worker identity (`reservation_id`) and the owner's exact
process identity.

```bash
devxkit route claim   --task N --worker W --provider P --model M --pid PID [--expected-head SHA] [--confirm]
devxkit route handoff --to-worker W --to-provider P --to-model M --to-pid PID [--expected-head SHA]
                      [--allow-dirty] [--previous-receipt PATH] [--confirm]
devxkit route status  [--worktree PATH] [--json]
```

`claim` and `handoff` are **dry runs by default**: they report what would be
recorded and write nothing (not even a directory). Only `--confirm` writes.

A claim needs an already-running process, verified with `ProcFS`: the same
`pid` and `starttime`, provider classified from the real executable, and `cwd`
equal to the exact worktree root; the worktree must be the exact checkout root
on the exact `--expected-head`; the provider/model must be declared in the
policy; and no *other* agent process of this user may sit in the worktree
(descendants of the claimant are exempt). An existing reservation is never
overwritten: the identical claim is an idempotent replay, anything else is
`worktree_already_reserved`.

A handoff is refused unless the previous owner process is **proven gone**:

| Previous process | Verdict |
|------------------|---------|
| same pid + starttime present (even if its cwd or provider changed) | refused: `previous_writer_present` |
| pid missing, reused by a different starttime, zombie, or boot id changed | allowed |
| process table or entry unreadable, or reservation file unsafe/malformed | **HOLD** (exit `3`): `previous_process_unknown` |

A log that says "done", a stop event, or a self-reported receipt never makes a
live writer transferable. `--previous-receipt` (Event Runner receipt format,
parsed by the same owner-only validator) is recorded as evidence with
`authority: none`; it is not task PASS. Dirty worktrees need `--allow-dirty`
and the dirty status (entry list, status digest, diff digest) is preserved in
the handoff record; the command never resets, stashes, cleans or edits files.

`status` is read-only and shows the durable reservation and history, the
owner process verdict *now* (`present` / `gone:{missing,reused,zombie,
boot_changed}` / `unknown`), HEAD drift since the last recorded step, and all
agent processes whose cwd is the worktree.

Exit codes: `0` ok / dry run ok, `1` refused with explicit reasons, `3` HOLD
(unknown, nothing written), `2` usage error.

## Continuity (no background promise)

A chat Director cannot wake itself. Interrupted-chat recovery uses only
durable evidence: the private Director checkpoint (see the Director skill
reference), `route status`, process identity (`pid:starttime`), exact-head
local CI (`devxkit ci status`) and the event ledger (`devxkit event status`).
Nothing here promises that anything will watch, notify or resume.

## Limits

- The reservation is private local state for one machine and user; it is not
  tamper-proof against the same uid and does not stop an agent from writing
  without claiming. It makes duplicate writers *visible and refusable* for
  tools that follow it.
- The "other agent in the worktree" sweep covers this user's agent processes
  whose cwd is the worktree; a writer started from another cwd or user is not
  seen, and an agent whose recorded process cannot be read yields HOLD.
- Quota for Claude is status-only from an explicit stream-json log and cannot
  be `verified`; OpenCode Go and Cursor expose no credential-free quota source,
  so they stay `unverified`.
