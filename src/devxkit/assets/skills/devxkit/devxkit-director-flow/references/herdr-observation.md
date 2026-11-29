# Herdr observation for Directors

Herdr is the native cockpit. DevXKit adds read-only/bounded helpers only; it
does not own Herdr, start a server, or run agents. See `docs/herdr-cockpit.md`.

## Use
- `devxkit herdr cockpit panes --read 20` — sanitized view of live panes.
- `devxkit herdr cockpit observe --cwd EXACT_WORKTREE` — Codex process
  observer, proven by exact `pid:starttime` plus the open rollout.
- `devxkit herdr cockpit observe --agent codex|claude|opencode --agent-session
  FULL_ID --cwd EXACT_WORKTREE` — **log-only** bounded tail (no PID or liveness).
- Cursor is unsupported. No server running → the command prints a next step;
  start Herdr yourself only if the user asked.

## Rules
- One bounded observer per task, normally 3600 seconds (the default and
  maximum). Repeat the same observe command after expiry to reuse the
  verified idle tab; do not duplicate or automatically restart observers.
- An observer ending, timing out or going quiet says nothing about the worker.
- Never claim an observer pane *is* the agent. Never type into or close panes
  you do not own; preserve human panes.
- Not used: PKC, DIL, callback markers, a DevXKit MCP server.

## Native layout (v1.2+)
- One native Herdr workspace per canonical repository.
- Inside it, one tab per observed session: `DXK <agent> [#issue] <id8> <key6>`.
  Pass `--issue` for context; it never changes the session identity.
- Human panes are preserved. Existing `DXK observe …` workspaces are not
  migrated without proof (exact ownership + label match) that it is safe.
- Existing tabs without verified observer ownership (including after a Herdr
  restart) are left untouched and not duplicated. Close a known stale observer
  yourself before explicitly requesting a fresh one; never close human panes.
