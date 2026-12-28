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
# transport = "cursor-acp"     # opt-in; only cursor / auto / subscription
```

Claude and OpenCode Go are routable by this declaration alone; they do not
need the legacy execution backend registry. That registry is consulted only as
**cost metadata**: a backend marked `manual_only` / high `cost_profile`
(Cursor) is excluded with `cost_policy_required` unless the candidate carries
an explicit `cost_authorized = true`. `metered` billing is excluded under
`subscription_only`, and otherwise also needs `cost_authorized`. No API-key
variable is read, there is no paid fallback, and Cursor is never launched or
opened (no IDE).

## Opt-in Cursor ACP transport

A candidate may declare `transport = "cursor-acp"` only for
`provider = "cursor"`, `model = "auto"` and `billing = "subscription"`. Any
other combination is a policy refusal. Candidates without `transport` keep the
previous plan: `cursor-agent` PATH lookup only, no ACP metadata, and ordinary
selection is unchanged.

Declared `auto` is mapped in read-only plan metadata to ACP model
`default[]` (label Auto). The plan still launches nothing, interpolates no
shell, and executes no provider command. PATH checks cover `acpx`,
`wsk-cursor-agent` and `cursor-agent` by lookup only; a missing tool excludes
the candidate with `acpx_not_installed`, `wsk_cursor_agent_not_installed` or
`cli_not_installed`. PATH lookup is not process identity. Cursor still
requires explicit `cost_authorized = true`.
ACP ranking requires a fresh verified quota snapshot; stale or unknown quota
is `quota_unverified` even if `allow_unverified_quota` is set, and an
exhausted fresh window is `quota_exhausted`. `fallback` stays `null`.
Cursor subscription billing remains the costly/manual backend; there is no
paid or metered fallback.

When an ACP candidate is selected **and** `launch_plan.recommendation` is
`launch`, `operator_next` is bounded operator metadata, not a command
DevXKit runs. If the recommendation is `do_not_launch` (reservation, live
other agent, unreadable process evidence, or a path that is not the exact
worktree root), the plan keeps `selected`, `ranked` and transport evidence
and omits `operator_next` entirely.

1. `devxkit agent preflight --local-only --json` in the exact worktree, then
   `wsk-cursor-agent --check` must report PASS before any launch. See the
   WorkstationKit runbook
   [herdr-native-agents.md](https://github.com/jesuserro/workstationkit/blob/main/docs/runbooks/herdr-native-agents.md).
2. Native `acpx` session new/status in that worktree, confirming the actual
   `agentCommand` (`wsk-cursor-agent acp --trust`) and explicit model Auto
   (`default[]`). With acpx 0.19.4, to delegate zero MCP servers, pass
   `--mcp-config "$EMPTY_MCP_CONFIG"` before the subcommand. Use a private
   JSON file containing `{"mcpServers":[]}`. An empty object fails validation.
   The array controls ACP delegation only. The agent may have its own servers.
3. Native `acpx` prompt, status and close. Session JSON is local ACP
   evidence, not native Herdr status and not process identity.
4. The same worker-receipt ledger: `devxkit event wait-receipt` after an
   atomic owner-only receipt.

`route claim` is unchanged. Ownership still needs a live ProcFS claimant
classified from the real executable, with cwd equal to the worktree. ACP
session JSON, a fabricated process or a textual `codex` label cannot prove
the claimant. If the real claimant cannot be proven, the outcome is HOLD
and the existing process evidence is shown; there is no parallel claim path.

## Observed provider rejection

A fresh quota-axi snapshot can show 63% remaining when a Cursor ACP prompt
returns an `agent_message_chunk` with `RetriableError: [resource_exhausted]`.
Keep the snapshot and record the prompt rejection separately. A successful
`session/new`, `stopReason: end_turn` and exit 0 only establish that the
session opened and the turn ended. Without a valid receipt, completion is
unconfirmed. Verify the previous writer stopped and inspect Git before handoff.

For a confirmed `resource_exhausted`, pass the observation explicitly for the
task. This example uses a synthetic deadline. Set it to a verified reset or
an operator-chosen review time when the reset is unknown.

```bash
devxkit route plan --task 108 --capability implement --quota-file "$SNAPSHOT" \
  --resource-exhausted 'cursor,auto,attempt-1,2026-12-28T15:40:00Z,2026-12-28T16:40:00Z' --json
```

The repeatable option takes the declared provider and model (`auto` for ACP
`default[]`), an attempt ID of 1–100 ASCII letters, digits, dots, underscores
or hyphens starting with a letter or digit, and two UTC timestamps in
`YYYY-MM-DDTHH:MM:SSZ` format. A missing task, undeclared pair, malformed
input, future observation or deadline at or before observation rejects the
plan. Use this only for an observed resource rejection. Investigate login
errors and generic transient failures separately.

Pass the same evidence on each plan for that task. While active, the exact
pair is excluded with `observed_resource_exhausted` and its quota judgement
is still visible. At the deadline the normal policy and freshness checks
apply again. If a reset is independently confirmed earlier, use that time
as the deadline. The JSON `observed_rejections` list and text output retain
expired observations. The plan stores nothing and launches no retry.

## `route plan`

```bash
devxkit route plan [--complexity low|medium|high] [--capability NAME]...
  [--policy PATH] [--worktree PATH] [--claude-log PATH] [--quota-file PATH]
  [--task N --resource-exhausted PROVIDER,MODEL,ATTEMPT,OBSERVED_AT,UNTIL]...
  [--stale-after S] [--timeout S] [--json]
```

Evidence, all read-only and bounded:

- **Installed native CLI**: `PATH` lookup of `codex`, `claude`, `opencode`,
  `cursor-agent`. An opt-in `transport = "cursor-acp"` candidate also looks
  up `acpx` and `wsk-cursor-agent`. Nothing is executed to check.
- **Quota snapshot**: the existing `usage_quota` probes
  (`devxkit agent usage quota`), which run no model turn, read no credentials
  and scrape nothing; or a saved `usage quota --json` via `--quota-file`
  (including an opt-in `usage quota --quota-axi --json`; `route plan` itself
  never calls quota-axi)
  (regular file, 1 MiB). A saved file is evidence, so it is validated at read
  time: malformed data is an explicit usage error, a `generated_at` in the
  future is rejected, a missing or invalid `generated_at` and files older
  than `--stale-after` count as unknown, and a window marked `fresh` is
  re-evaluated against its own reset epoch — once that epoch has passed, the
  window is stale and can never stay fresh. A percentage only counts when it
  is a finite number in `0..100`; booleans, `NaN`, `inf` and out-of-range
  values make the whole snapshot `unverified`, never `verified`.

Quota is judged per provider:

| State | Meaning | Effect |
|-------|---------|--------|
| `verified` | native snapshot, every numeric window fresh with capacity | eligible, ranked first |
| `exhausted` | a fresh window at 0 % remaining, a rejected status that has not provably reset, or `ordinary_usage_allowed=false` | excluded |
| `unverified` | stale, unknown, malformed or error evidence | never claimed available; eligible only with `allow_unverified_quota`, always ranked below verified |

Ranking is deterministic: `(verified before unverified, priority,
more headroom, provider, model)`. Every excluded candidate lists its reasons
(`quota_exhausted`, `quota_unverified`, `cost_policy_required`,
`paid_billing_not_allowed`, `complexity_above_ceiling`,
`capability_missing:X`, `cli_not_installed`, and for the opt-in Cursor ACP
transport `acpx_not_installed` / `wsk_cursor_agent_not_installed`).
`selected` is `null` and `fallback` is always `null` when nothing qualifies:
there is no automatic or paid fallback, and alternatives in `ranked` are for
the Director's explicit choice. Exit `0` when a route exists, `1` when none.

`launch_plan` keeps selection and ownership separate: it reports
`launched: false`, `reservation_created: false`, an explicit
`recommendation` and a `selection_vs_ownership` note. The recommendation is
`do_not_launch` — never merely a softer hint — whenever a reservation
already owns the worktree (`worktree_already_reserved`), the process table
is unreadable so process evidence is unknown (`process_evidence_unknown`),
another agent process of this user is already in the worktree
(`agent_process_present`), the ownership state itself cannot be read
(`ownership_unknown`), or no candidate qualifies (`no_route`). Only with no
blockers does it say `launch` and name the next step: start the chosen
worker explicitly, then `devxkit route claim --pid PID --confirm`.

## Ownership: claim, handoff, status

The reservation is one owner-only JSON file per `(canonical worktree, git
common dir)` under `${XDG_STATE_HOME:-~/.local/state}/devxkit/routing/<key>/`
(`0700` directories, `0600` file, refused if symlinked, foreign-owned,
group/other-accessible or inside the worktree; the `lock` file is held to
the same ownership/mode rules, and an unsafe lock is a HOLD, never a write).
It is a **cooperative** single-writer reservation: it serializes `devxkit
route` users through an exclusive `flock` transaction and records who owns
the worktree, but it is not an operating-system write prevention — a process
that ignores it can still touch the worktree; the reservation makes
duplicate writers visible and refusable. The file is written atomically
(unique `O_EXCL` temp file, fsync, rename). It binds the canonical
worktree, repository, task, HEAD and worker identity (`reservation_id`) and
the owner's exact process identity. A stored record is structurally
validated on every read: a damaged, truncated or hand-edited record is an
explicit **HOLD** (`reservation_malformed`), never a traceback and never a
silent overwrite.

```bash
devxkit route claim   --task N --worker W --provider P --model M --pid PID [--expected-head SHA] [--confirm]
devxkit route handoff --to-worker W --to-provider P --to-model M --to-pid PID [--expected-head SHA]
                      [--allow-dirty] [--previous-receipt PATH] [--confirm]
devxkit route status  [--worktree PATH] [--json]
```

`claim` and `handoff` are **dry runs by default**: they report what would be
recorded and write nothing (not even a directory). Only `--confirm` writes.

A claim needs an already-running process **owned by this user**, verified
with `ProcFS`: the same `pid` and `starttime`, provider classified from the
real executable, and `cwd` equal to the exact worktree root; the worktree
must be the exact checkout root on the exact `--expected-head`; the
provider/model must be declared in the policy **and** pass the same
subscription/cost rules as the plan (`paid_billing_not_allowed` under
`subscription_only`, `cost_policy_required` for metered or costly/manual
backends without an explicit `cost_authorized`); and no *other* agent
process of this user may sit in the worktree (descendants of the claimant
are exempt). A claimant whose process entry cannot be read is a HOLD
(`process_unreadable`): unknown, not refused. An existing reservation is
never overwritten: only the **exact replay** — same task, worker, provider,
model, pid and expected HEAD, with the checkout still on that HEAD — is an
idempotent no-op; anything else is `worktree_already_reserved`.

`--confirm` writes nothing on the say-so of the earlier checks alone: the
worktree identity, HEAD, claimant process and other-agent evidence are all
re-verified under the lock, immediately before the atomic write.

A handoff is refused unless the previous owner process is **proven gone**:

| Previous process | Verdict |
|------------------|---------|
| same pid + starttime present (even if its cwd or provider changed) | refused: `previous_writer_present` |
| pid missing, reused by a different starttime, zombie, or boot id changed | allowed |
| process table or entry unreadable, or reservation file unsafe/malformed | **HOLD** (exit `3`): `previous_process_unknown` / `reservation_malformed` |

`--confirm` on a handoff re-runs the whole verification under the lock
against the record actually on disk — the previous writer must still be
proven gone, the record must still be the same revision and identity
(`reservation_changed_during_handoff` otherwise), and the new claimant,
HEAD and other-agent evidence must still hold.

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

An authorized scheduled check can wake a Director early or late. Recovery uses
durable evidence: the private Director checkpoint (see the Director skill
reference), `route status`, process identity (`pid:starttime`), exact-head
local CI (`devxkit ci status`) and the event ledger (`devxkit event status`).
Re-read the current state against the recorded deadline before resuming the
exact gate. Preserve any active waiter, worker, CI run or artifact.

## Limits

- The reservation is private local state for one machine and user; it is not
  tamper-proof against the same uid and does not stop an agent from writing
  without claiming. It makes duplicate writers *visible and refusable* for
  tools that follow it.
- The "other agent in the worktree" sweep covers this user's agent processes
  whose cwd is the worktree; a writer started from another cwd or user is not
  seen, and an agent whose recorded process cannot be read yields HOLD.
- Quota for Claude is status-only from an explicit stream-json log and cannot
  be `verified`. Native probes still leave OpenCode Go and Cursor `unverified`
  without another source. Issue [#37](https://github.com/jesuserro/devxkit/issues/37)
  is now an opt-in: `devxkit agent usage quota --quota-axi` can supply those
  windows, and `route plan --quota-file` can consume the saved inventory.
  `route plan` itself never calls quota-axi. Without that opt-in, OpenCode Go
  and Cursor stay `unverified`. Cursor ACP ranking still requires a fresh
  verified snapshot.
