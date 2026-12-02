# Herdr cockpit discovery (v1.1, issue #9)

Evidence-based decision for observing agents launched by DevXKit or an authorized
headless director. Evidence is synthetic: deterministic shell fixtures, fake
secrets, throwaway paths. No raw logs, no model calls, no paid fallback.

## Baseline verified locally (WSL)

| Item | Observed |
| --- | --- |
| Herdr client | 0.9.5, channel stable, protocol 22 (Nix store binary) |
| Herdr server (default socket) | not running; never started, stopped or touched |
| Registered `jesuserro.cockpit` | **stale**: points at a removed legacy `devx` uv-tool path |
| Canonical source | the installed `devxkit` wheel's `assets/herdr/jesuserro-cockpit` |
| Upstream | `herdrdev/herdr` v0.9.5 (2026-10-14), Apache-2.0 |

**Reconciliation.** The stale record is not a code defect: `devxkit herdr cockpit link`
already classifies it as `stale` and relinks to the canonical wheel source (use
`--dry-run` first). `status` is read-only and now also reports `next_action`. Applying
the link is an operator action on the default Herdr config; this slice did not run it.
Note the registration is a filesystem path inside a uv tool environment, so it must be
re-linked after any tool reinstall (the old `devx` tool removal is exactly this failure).

## Isolation method

`HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `HERDR_SOCKET_PATH` pointed at a temp
directory (verified: `plugin list` is empty there; default `~/.config/herdr` mtimes
unchanged). Seed an empty `.zshrc` in the temp HOME or zsh's first-run wizard swallows
the first command. `herdr server` was started with `setsid`, stopped only by its own
socket afterwards. Named `--session` is the lighter alternative when sharing a HOME.

## Experiments

| Scenario | Result |
| --- | --- |
| Two workspaces, two git worktrees, concurrent fixtures | Both streamed independently; `pane list` gives exact `cwd` per pane |
| Live output | `pane wait-output --match` and `pane read --source recent-unwrapped` returned live lines |
| Interactive TUI client on a pty | Attached and rendered both workspaces |
| Detach (client killed twice) | Server and both workloads kept running; second client reattached to the same state |
| Pane/workspace close | Ends only that pane's process (the pane owns it) |
| Non-agent pane state | `agent_status: unknown`, `agent: null`; no completion inferred |
| `herdr pane read` content | **Raw**: a fake token appeared unredacted |
| `pane list` agent fields | `agent`, `agent_status` (`idle/working/blocked/done/unknown`) and `agent_session {kind: id\|path, value}` |

Not tested: real Codex/Claude/Cursor/OpenCode panes (would need model calls; deferred to
the next slice). Detach independence applies to Herdr-hosted processes; an agent started
*outside* Herdr is outside its lifecycle and visible only through `devxkit agent status`.

## Comparison

| Option | Evidence | Verdict |
| --- | --- | --- |
| **Native Herdr 0.9.5** | Apache-2.0, active, has all capabilities needed above, already the WSK-pinned runtime | **Use** |
| "Herdr Tower" | *Not an upstream product.* GitHub has unrelated community repos of that name: `orascope/herdr-tower` (Apache-2.0, Rust sidebar), `rubenmarcus/herdr-tower` (MIT, checkout leases), `qingfengzxr/herdr-tower` (MIT, Claude skill), `hasangilak/herdr-tower` (no license file, orchestrator). All 0 stars, weeks old | Not adopted; the orchestrator/lease variants contradict the no-orchestrator rule, and the unlicensed one cannot be reused |
| Orca (`stablyai/orca`) | MIT, Electron desktop IDE with worktree fan-out; Linux AppImage/deb exist. A GUI IDE that launches agents | Different product class (launcher/IDE); not needed for observation; unverified under WSL GUI |
| tmux 3.8 | ISC, ubiquitous, 3.4 installed locally | Valid headless fallback and used here only as a pty host; no agent-state awareness |

Licenses stay separate: DevXKit is Apache-2.0, Herdr is Apache-2.0 and invoked as an
external binary, Orca MIT and tmux ISC are not bundled, and no third-party code was copied.

## Decision

Keep native Herdr. *Historical (#9) wording: this said to reuse the plugin for a
Desktop Commander (DC) pane. That pane was retired and the plugin (#12) is inert: it
declares no panes, actions or hooks, so nothing here depends on it.* Add one thin,
read-only adapter instead of a new dashboard or launcher:

```bash
devxkit herdr cockpit panes [--session NAME] [--read N] [--json]
```

It lists live panes with exact `cwd` → repo root / worktree, Herdr's state verbatim
(anything unrecognised is `unknown`), a session reference when Herdr reports an `id`
(never a transcript path), and a **suggested** `devxkit agent tail ...` command only for
agents whose tail contract exists (Codex, Claude, OpenCode; never Cursor). `--read N`
(≤ 200) passes Herdr output through the existing tail sanitiser (ANSI/control stripping
and secret redaction). It never starts a server (exit 3 when none), sends input, closes
panes or mutates configuration.

## Issue #10 follow-up: external observer

Issue #10 adds the bounded command proposed by this discovery:

```bash
devxkit herdr cockpit observe --cwd /srv/worktrees/example-api
```

It discovers an externally launched Codex session only when `/proc` proves the
exact PID plus start ticks and the process holds the exact native rollout
inode/device open. The native session cwd must exactly equal the process cwd.
It creates or reuses an ordinary `DXK observe …` Herdr workspace that owns only a
bounded, sanitized `devxkit agent tail`; it never reports the pane as the external
agent, sends input, closes the worker, or starts a server. Repeat the command for
an explicit sync after timeout or observer closure. Claude/OpenCode live mappings and
Cursor session mapping remain explicit unknowns for automatic discovery;
append/close Codex writers are covered by the explicit hook below.

Isolated WSL proof used Herdr 0.9.5 with temporary HOME/XDG/socket state, two
synthetic Git projects, two external process identities, and two distinct native
rollout inodes. Both panes streamed appended assistant output, redacted a fake
token, and displayed native `task_complete` as log evidence only. Killing and
reattaching the TUI client retained output. Closing one observer removed only its
workspace while both external processes remained present; the next sync recreated
it, and another sync reused it without duplication. No model call or default
Herdr configuration was used.

The operator may still run `devxkit herdr cockpit link --dry-run` followed by
`link` to reconcile the stale plugin record described above. Observation itself
does not require a new plugin hook, daemon, launcher, or WorkstationKit change.

## Issue #15: explicit launch evidence and integration audit

`observe --agent codex|claude|opencode --agent-session FULL_ID --cwd EXACT_WORKTREE`
(see [herdr-cockpit.md](herdr-cockpit.md)) lets a director that already knows the
provider session id create a log-only observer without a PID claim. It reuses #13's
Claude follow, Codex `--follow-log` and OpenCode `--watch`, after verifying the exact
id and cwd against native files/DB; Cursor stays unsupported.

Integration audit of the combined #10/#13 tree found and fixed:

- `--start-ticks` was silently ignored by Claude/OpenCode/Cursor tails; it is now a
  usage error outside `codex --pid`.
- `--pid` binding compared a bare PID with open-rollout evidence; it now compares the
  verified `pid:starttime` identity of the same attached process.
- The observer reported a busy, label-matched workspace as "observer already active";
  it now says the pane is busy, untouched and not verified as this observer.
- Codex `--session` never checked cwd; the explicit hook adds `--exact-cwd` (full id and
  exact native cwd, fail closed) without changing default `tail` behavior.

Live evidence (isolated Herdr 0.9.5; temp HOME/XDG/`HERDR_SOCKET_PATH`, empty plugin
registry verified, default `~/.config/herdr` listing unchanged afterwards): the real
native session of the implementing Claude Code process was observed read-only via
`--agent claude`; the pane streamed its sanitized assistant text with
"log-file follow only, no process identity claimed", a repeat call reused the single
workspace, and a wrong cwd failed closed (exit 3). Codex and OpenCode paths are covered
by synthetic fixtures only; no extra model was run. The director performs the live
default-Herdr gate.

## Issue #26: native repository-family layout

The installed Herdr 0.9.5 (protocol 22) was inspected through its own CLI and
bundled API schema on an isolated server (temp `HOME`, `XDG_CONFIG_HOME`,
`XDG_DATA_HOME`, `XDG_STATE_HOME` and a unique explicit `HERDR_SOCKET_PATH`;
`plugin list` proven empty before any write; no `HERDR_HOME`). Native facts
that shaped the adapter:

- `workspace create --cwd --label --no-focus` returns `.result.workspace`,
  `.result.tab` (auto tab, labelled by number) and `.result.root_pane`; the
  root pane cwd is the exact `--cwd`. `--no-focus` is honoured: a second
  workspace stays unfocused while the first keeps focus.
- `tab create --workspace --cwd --label --no-focus` returns `.result.tab` and
  `.result.root_pane`; `tab list --workspace` gives `tab_id`/`label`;
  `tab rename` retitles a tab.
- Herdr **allows duplicate workspace labels and duplicate tab labels**, so the
  adapter must detect and refuse them; a busy `pane run` is silently queued,
  so availability is always checked first.
- `workspace|pane report-metadata --source <id> --token k=v` exposes native
  display tokens in `workspace list`/`pane list`. Tokens do **not** survive a
  server restart, while workspaces, tabs and pane cwds do; closed ids are not
  reused. Reuse after a restart therefore degrades to the exact pane cwds
  resolved through the canonical common dir for the space only. An existing
  tab without its observer token is left untouched, without duplication.
- `herdr status server` exits 0 even when no server runs, so liveness checks
  must match its text, not its exit code.

Isolated live proof (`tests/standalone/herdr_layout_check.sh`, real Git
fixtures): the main checkout, a linked worktree and a detached worktree of one
repository shared one `DXK repo example-api <identity>` space with one tab per
session and the exact worktree as each pane cwd; a second local repository
with the same basename stayed a separate space; a busy tab was reused untouched
and unclaimed; a fake secret stayed redacted in pane output; closing one tab
ended only that observer; after a server restart the same spaces were retained
without duplicates or unverified pane takeover. Unit fixtures cover duplicate/conflicting labels, foreign
claims, legacy v1.1 reuse first, unsupported tab APIs, standalone directories
and identical session-prefix labels kept distinct by their deterministic key.


## Issue #42 follow-up: identity loss, explicit repair, legacy retirement

Recorded root cause of the #41 owned-observer cleanup refusal: Herdr's native
display tokens do not survive a server restart or session restoration, while
labels do. Observation kept working through its exact-pane-cwd fallback, but
ownership-verified operations stayed fail-closed — with the workspace family
token missing, cleanup refused `the workspace is not token-verified`. The
operator's recorded cause of that specific token loss was never verified;
unknown stays unknown, never pass. The conservative recovery is explicit, not
automatic:

- `devxkit herdr cockpit repair --workspace ID [--expect-cwd PATH] [--apply]`
  re-attaches one missing family token only after independent proof: every
  readable pane cwd resolved through the canonical Git common dir into one
  family, at least one native `devxkit_observer` token, and a matching label
  shape. A purely human workspace never acquires a token (it would let later
  syncs claim that space); token conflicts, ambiguity and missing Git proof
  are refused (HOLD). After repair the same cleanup dry-run verifies, and
  later syncs reuse the one canonical workspace without duplicates.
- `devxkit herdr cockpit retire --legacy-workspace ID --verified-complete
  [--apply]` retires one provably completed legacy v1.1 observer workspace:
  single tab, single pane, native observer token equal to the label key, idle
  shell, director completion authorization. Unknown token ownership, busy
  panes, second tabs, human and family workspaces are HOLD — reported and
  never a deletion target.

Isolated live proof (`tests/standalone/herdr_repair_check.sh`, real Herdr
0.9.5 on a private socket with temporary HOME/XDG state, empty plugin
registry verified first): the #41 evidence state was reproduced exactly (a
family workspace missing its token while its pane kept the observer token);
cleanup refused fail-closed with the repair hint; repair dry-run wrote
nothing and apply re-attached the token; the same cleanup dry-run then
verified; an observe sync reused the single canonical workspace; a human
workspace was refused; a completed legacy workspace was retired dry-run-first
(closing its only tab removed it) while an unknown-token legacy workspace
stayed HOLD with its tab intact. Unit fixtures cover every refusal branch
and the one-workspace/new-tab-per-worker invariant.

## WSK handoff (not edited here)

None required for these slices. Optionally, after a DevXKit release is pinned, WSK
materialization may call `devxkit herdr cockpit status --json` and act on
`next_action`; it must not supply its own plugin path.
