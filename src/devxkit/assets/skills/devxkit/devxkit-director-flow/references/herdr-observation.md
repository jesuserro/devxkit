# Herdr observation for Directors

Herdr is the native cockpit. DevXKit adds read-only/bounded helpers only; it
does not own Herdr, start a server, or run agents. Details, precedence and
local setup: `docs/herdr-cockpit.md`.

## Required at preflight: one canonical Herdr server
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

## At launch: bind each supported worker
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

## Rules
- One bounded observer per task, normally 3600 seconds (the default and
  maximum). Repeat the same command after expiry to reuse the verified idle
  tab; do not duplicate or automatically restart observers.
- An observer ending, timing out or going quiet says nothing about the worker
  or the task. Never claim an observer pane *is* the agent.
- Never type into or close panes you do not own; preserve human panes.
- Not used: PKC, DIL, callback markers, a DevXKit MCP server.

## Labels
Workspace = one per canonical Git family; label is the user's configured
compact alias when one is bound to that exact canonical checkout, else a
generic `DXK repo <name> <identity>`. Tab = `<agent>[ #issue] <key6>`. Labels
are display only; identity is native tokens plus verified cwd.
`cockpit reconcile` (dry-run by default) renames an identity-verified family
workspace to its alias after collision checks; it never touches human or
legacy `DXK observe …` workspaces. Existing tabs without verified ownership
(for example after a Herdr restart) are left untouched, never duplicated.

## Lifecycle at the final gate
Close observers only after task closure is verified (exit evidence, native
gate, exact-head CI, merge/closure as applicable): list with `cockpit panes`,
then `cockpit cleanup --pane ID|--key KEY --verified-complete` (dry-run), review,
repeat with `--apply`. Cleanup closes one owned, idle observer tab, never a
real agent, human terminal, the last tab of a workspace or the server, and
leaves native logs, checkpoints and CI evidence alone. Legacy, busy or
unverified observers are reported, never closed; handle them manually only
after verifying them. A timeout or observer exit is never completion evidence.
