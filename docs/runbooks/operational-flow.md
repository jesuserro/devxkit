# Current multi-agent operating workflow

Current workflow for the public DevXKit release. Authority: repository `AGENTS.md`.
Portable worker procedure: `devxkit skills show devxkit-agent-flow`.
Portable Director procedure: `devxkit skills show devxkit-director-flow`.

## Director

ChatGPT directs through Desktop Commander or authorized native tools. Select
Codex, Claude Code, OpenCode Go or Cursor CLI by task complexity, available
quota and existing assignments. Do not infer model quota from process state.
Do not open Cursor IDE without an explicit request. No paid fallback.
Use one writer in an isolated worktree; parallel tasks must not share it.
Record issue/scope, base SHA, branch, worktree and agent assignment.

## Worker

Read repository instructions and validate workspace identity. Implement only
assigned scope; use native tests from `.project.toml` or the project contract.
Use `devxkit delivery preflight --github --json` when GitHub reads are in
scope to check redacted identity and delivery prerequisites. Record unknown
evidence explicitly.
Return exact HEAD, diff, test counts, skips, failures and limitations. The
Director may relay to a different available worker after verifying the prior
writer stopped. Do not require a fixed agent or protocol.

## Observe

When the operator explicitly opts in, require native Windows Herdr App
visibility for every implementation. Use the approved Capacity layout by
default, the existing repository space and a dedicated task tab. Plan the
tab with `devxkit herdr native-launch` (dry-run default; `--apply` only when
authorized), verify placement with `devxkit herdr native-observe`, and
independently verify the worker's Git identity. Treat App `reported_agent` /
`reported_state` as labels only; process presence and task verdict need their
own evidence. If visibility is unavailable, report HOLD. Proceed with a
direct CLI fallback only with explicit operator approval and record the gap.
See [native observation](../herdr-native-observation.md) and the
[host visibility handoff](native-agent-visibility-host-handoff.md).

Use `devxkit agent status` and `devxkit agent tail ... --help`. RUNNING means process
presence, not productive activity. Codex tail can follow a live session; Claude
(`--follow-log`) and OpenCode (`--watch`) explicit tails are bounded **log-only**
observation of one exact native session: no liveness, exit status or success.
Automatic live mapping for Claude/OpenCode is unproven and fails closed.
For an explicitly captured OpenCode JSONL log, inspect event metadata with:

```bash
tail -n 20 -F "$LOG" | jq --unbuffered -r '
  if .type == "tool_use" then "[TOOL] \(.part.tool) — \(.part.state.status)"
  elif .type == "step_finish" then "[STEP] \(.part.reason)"
  elif .type == "step_start" then "[STEP] started"
  elif .type == "error" then "[ERROR] inspect safely"
  else empty end'
```

Stop observation with Ctrl+C; it does not stop the implementer. A stop event
alone is not PASS. Confirm process exit, actual result and Git/test evidence.
Never print raw tool payloads or credentials.

## Publish

Follow [final gate](final-gate.md). DIL, PKC, callback markers, Delivery Pack
and Herdr bridge are not prerequisites. DIL interfaces retained for historical
compatibility are frozen; see [historical reference](../legacy-dil.md).
