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
- One bounded observer per task; repeat calls reuse the same workspace.
- An observer ending, timing out or going quiet says nothing about the worker.
- Never claim an observer pane *is* the agent. Never type into or close panes
  you do not own; preserve human panes.
- Not used: PKC, DIL, callback markers, a DevXKit MCP server.

## Target layout (convention; grouping not implemented in v1.1.1)
- One native Herdr workspace per canonical repository.
- Inside it, one tab per task/session with a short label (`<task>: <agent>`).
- Human panes are preserved. Existing `DXK observe …` workspaces are not
  migrated without proof (exact ownership + label match) that it is safe.
- Moving observers into per-repo workspaces is a separate follow-up issue; this
  skill only fixes the convention so Directors label consistently.
