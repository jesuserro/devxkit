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
the assigned scope. For routine public DevXKit PRs, run focused native checks
from the project contract and complete any applicable local-only validation
obligations. Run exhaustive local validation when explicitly requested or
when a specific local obligation requires it.
Use `devxkit delivery preflight --github --json` when GitHub reads are in
scope to check redacted identity and delivery prerequisites. Record unknown
evidence explicitly.
Return exact HEAD, diff, test counts, skips, failures and limitations. The
Director may relay to a different available worker after verifying the prior
writer stopped. Do not require a fixed agent or protocol.

## Observe

The public workflow supports portable direct work. With a personal Herdr-first
opt-in, launch every implementer, including replacement workers, through DevXKit
1.19's `devxkit herdr native-launch` in the approved native Windows Herdr App
Capacity layout. Reuse the repository space and give the task a dedicated tab
with a visible central terminal. Dry-run first and use `--apply` only when
authorized.

Use HOME DC WSL for Linux project commands, including DevXKit launch and
observation from the registered WSL Core environment. Use the separate
HOME DC Windows connector for native host checks and recovery. WorkstationKit
owns connector and host provisioning, the personal layout and private recovery.

Before edits, record the machine, space, tab and terminal IDs with
`devxkit herdr native-observe` and confirm central terminal placement in the App.
Separately verify that the native Agents panel shows the assigned implementer
and its actual reported state. Record `reported_agent` and `reported_state`
for the same terminal. Null or unknown is unverified. Use genuine provider
status, never a synthesized state. The worker independently verifies Git
identity. Process presence and task verdict require their own evidence.
Missing placement or status is HOLD. A headless fallback requires explicit
operator approval and a record of the gap and fallback.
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
