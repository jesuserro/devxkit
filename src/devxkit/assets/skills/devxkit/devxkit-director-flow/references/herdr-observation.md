# Native Herdr observation for Directors

This procedure applies when the operator explicitly opts into native Windows
Herdr App visibility for implementation. WorkstationKit owns the approved
Capacity layout, provisioning and private restore. Use the existing repository
space and a dedicated task tab. Assign one authoritative writer to an isolated
managed worktree.

## Launch (opt-in): App `tab.new`, not silent fallback

With the personal opt-in active, launch every implementer through the
DevXKit 1.19 native launch contract before the worker edits. Use HOME DC WSL
for Linux project commands, including launch and observation from the registered
WSL Core environment. Use the separate HOME DC Windows connector for native
host checks and recovery. WorkstationKit owns provisioning.

```bash
devxkit herdr native-launch \
  --app-exe "$APP_EXE" --machine wsl \
  --space "$SPACE_ID" --folder "$WORKTREE" \
  --argv '["<provider>"]' --name "<provider> #<issue>"
```

Dry-run is the default. Apply requires the explicit Core profile socket for
the selected machine. Use `--apply` only after the plan is HOLD-free and
authorized. Pass explicit App space id, absolute managed-worktree folder and
JSON argv. When the assignment is long, keep argv short and reference the
complete private scoped task file; a long argv entry is refused with
`HOLD: argv entries are invalid`. Preserve that guard. See
`docs/herdr-native-observation.md`. Do not open Cursor IDE, do not start a
second writer, and do not silently fall back to Desktop Commander or a bare
CLI when App launch fails — report HOLD (or an explicitly approved fallback
with the gap recorded).

Supported argv providers for this contract include `codex`, `claude`,
`cursor-agent` / `agent`, `opencode` and `pi`. Verify the installed binary
before apply.

## Verify placement and native Agents status

Before proceeding, verify Capacity through the App (`"$APP_EXE" status` →
`layout: capacity`) and use `devxkit herdr native-observe` to verify native
task placement. Confirm the assigned tab displays the central terminal.
Record the machine, space, tab and terminal IDs. Separately verify the
native Agents panel shows the assigned implementer and its actual reported
state for that terminal. Have the worker independently verify its worktree
and starting Git identity before edits. Core's terminal cwd can refer to the launch checkout.

Keep these claims separate:

| Layer | Evidence |
| --- | --- |
| Native App labels | `reported_agent` / `reported_state` from App `ls` (OSC 7501). Null or unknown is unverified and requires HOLD under the opt-in. |
| Process presence | Independent `pid:starttime` (for example `devxkit agent status`). Never inferred from a tab title. |
| Task verdict | Exit evidence + scoped diff + native validation (+ exact-SHA CI when required). |

Installed Core 0.1.23 has no `hc report`. Host OSC / provider hooks are a
WorkstationKit concern; see
`docs/runbooks/native-agent-visibility-host-handoff.md`. Do not use the legacy
TUI `pane.report_agent*` path for native App visibility, and do not fabricate
`working`.

If placement or native Agents status cannot be verified, report HOLD with the
missing evidence. Proceed via a headless fallback only with explicit
operator approval and record the visibility gap and fallback. The public
workflow keeps its ordinary launch defaults.

After verified task closure, close only the owned task terminal. Leave it
open if ownership or closure is uncertain. For command examples and evidence
fields, see `docs/herdr-native-observation.md` in the DevXKit repository.

## Legacy TUI observation only by explicit opt-in

The following procedures apply only when the operator explicitly selects
legacy TUI observation for a task outside the native Windows App policy.
They use a separate Herdr server session. See `docs/herdr-cockpit.md` for
local setup and command details.

### Required at preflight: one canonical Herdr server
Resolve the user's one canonical Herdr server before launching any worker and
record it in the private checkpoint (see `continuity.md`). Precedence:
`--session NAME` > `$DEVXKIT_HERDR_SESSION` > `[herdr] session` in the local
`herdr.toml` (user-owned, never tracked) > the default socket. `--session
default` selects the default server explicitly. Named servers running with no
selection, an unavailable configured server, or unreadable session state are
refusals (exit 3), never a silent default; never start Herdr unless the user
asked. Use the same session for every `panes`, `observe`, `reconcile` and
`cleanup` call. Pass `--session` explicitly when the record and the
environment could disagree.

### At launch: bind each supported worker
Immediately after launching a headless Codex, Claude or OpenCode worker, run
`devxkit herdr cockpit observe --agent codex|claude|opencode --agent-session
FULL_ID --cwd EXACT_WORKTREE [--issue N]` (**log-only** bounded tail: no PID,
liveness or success). Use the exact provider session id and the exact
worktree. Read the returned workspace and tab (`--json`) and record them with
the worker identity; a refusal or `unresolved` result is reported as a
failure. Do not hand the human a `devxkit agent tail` command, except as an
explicitly reported fallback when the hook failed or the provider is
unsupported (for example Cursor). `observe --cwd EXACT_WORKTREE` without an id
covers the proven live Codex process case.

Layout invariant: **one canonical workspace per repository family, and every
launched worker gets its own new tab in it** — tabs are keyed by the
deterministic (agent, session-key) identity, so a second worker never reuses
or interrupts the first worker's tab, and a repeat of the same binding reuses
the same tab instead of duplicating it.

### Rules
- One bounded observer per task, normally 3600 seconds (the default and
  maximum). Repeat the same command after expiry to reuse the verified idle
  tab; do not duplicate or automatically restart observers.
- An observer ending, timing out or going quiet says nothing about the worker
  or the task. Never claim an observer pane *is* the agent.
- Never type into or close panes you do not own; preserve human panes.
- Not used: PKC, DIL, callback markers, a DevXKit MCP server.

### Labels
Workspace = one per canonical Git family; label is the user's configured
compact alias when one is bound to that exact canonical checkout, else a
generic `DXK repo <name> <identity>`. Tab = `<agent>[ #issue] <key6>`. Labels
are display only; identity is native tokens plus verified cwd.
`cockpit reconcile` (dry-run by default) renames an identity-verified family
workspace to its alias after collision checks; it never touches human or
legacy `DXK observe …` workspaces. Existing tabs without verified ownership
(for example after a Herdr restart) are left untouched, never duplicated.

### Lifecycle at the final gate
Close observers only after task closure is verified (exit evidence, native
gate, exact-head CI, merge/closure as applicable). The verified procedure:

1. `cockpit panes` — list live panes; record workspace/tab/pane ids.
2. `cockpit cleanup --pane ID|--key KEY --verified-complete` (dry-run),
   review the checks, repeat with `--apply`. Cleanup closes one owned, idle
   observer tab, never a real agent, human terminal, the last tab of a
   workspace or the server, and leaves native logs, checkpoints and CI
   evidence alone.
3. If the dry-run refuses `the workspace is not token-verified` (Herdr
   drops display tokens on server restart/session restoration while labels
   survive), recover the canonical identity explicitly:
   `cockpit repair --workspace ID [--expect-cwd CANONICAL_CHECKOUT]`
   (dry-run first, then `--apply`). Repair re-attaches the family token only
   after independent proof: every pane cwd resolved through the Git common
   dir into one family, at least one native observer token, and a matching
   label shape; a purely human workspace never acquires a token. Then re-run
   the cleanup dry-run, which now verifies.
4. Legacy v1.1 `DXK observe …` duplicate workspaces are never touched by
   cleanup. After verified completion, retire one explicitly:
   `cockpit retire --legacy-workspace ID --verified-complete` (dry-run,
   review, `--apply`). A lost pane token, a busy pane, a second tab or
   anything unproven stays **HOLD** — reported, never a deletion target.

A timeout or observer exit is never completion evidence. Unknown ownership
is always HOLD, never a deletion target; keep this bounded and never weaken
the ownership checks to make cleanup pass.
