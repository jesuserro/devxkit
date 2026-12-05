# Host handoff: native agent visibility (DXK #60)

DevXKit owns the portable native App launch contract and the OSC 7501 codec.
WorkstationKit (WSK) owns connector provisioning, host-specific provider
integrations, the personal Capacity layout and private recovery. In the
personal setup, use HOME DC WSL for Linux project commands, including
DevXKit launch and observation from the registered WSL Core environment.
Use the separate HOME DC Windows connector for native host checks and recovery.
Keep connector configuration and credentials in the operator's private setup.

Under the personal Herdr-first opt-in, confirm the visible central terminal
in the Capacity task tab and separately verify actual native Agents status.
Match the App-reported agent and state to the same terminal. Null or unknown
status is HOLD even when placement is verified. Record the gap for WSK
recovery. A headless fallback requires explicit operator approval.

## Why DXK does not ship a status bridge that invents states

| Fact | Evidence |
| --- | --- |
| Official status protocol | Herdr Core skill: status comes from the program's **OSC 7501** reports (`idle`, `working`, `done`, `blocked`, `error`). Do not guess from screen text. |
| Installed Core | `hc` 0.1.23 has **no** `hc report` subcommand. |
| Hook TTY gap | [herdr-core#42](https://github.com/herdrdev/herdr-core/issues/42): many agent hooks run without a controlling TTY, so OSC written from the hook never reaches the pane. |
| Legacy integrations | Installed Cursor/Codex/Pi Herdr scripts speak the **legacy TUI** `pane.report_agent*` socket API and require `HERDR_ENV` / `HERDR_SOCKET_PATH` / `HERDR_PANE_ID`. Native App tabs expose `HC_TERMINAL_ID` / `HC_TERMINAL_SOCKET` instead, so those hooks are no-ops in App. |
| This worker's dogfood | App space `DXK`, tab `cursor #60`, Core `t19` live with cwd in the managed worktree; App `reported_agent` / `reported_state` were **null/unknown** while the Cursor Agent process was present. |

A portable DXK “bridge” that marked terminals `working` without OSC/`hc report`
would fabricate native state. DXK therefore ships only:

- `devxkit herdr native-launch` — explicit App `tab.new` with space/folder/argv
- `devxkit herdr osc7501 encode|decode|contract` — codec with **no TTY writes**
- documentation that keeps process presence, native labels and task verdict apart

## Minimal WSK host work (proposal)

1. **Do not** install or rewrite global hooks from a DXK PR. Keep Capacity,
   DXK/WSK/JEC spaces and human tabs untouched unless a scoped WSK task says so.
2. Prefer upstream `hc report` when Core ships it ([herdr-core#42](https://github.com/herdrdev/herdr-core/issues/42)).
3. Until then, add **host-specific** OSC 7501 hooks only where the hook can
   actually deliver bytes to the pane (verify with App `ls`, never assume).
   Encode with the public form also available from DXK:

   ```bash
   devxkit herdr osc7501 encode --app cursor-agent --state idle --json
   ```

4. Map provider events honestly:
   - session start / idle prompt → `idle` (not `working`)
   - confirmed in-flight turn → `working`
   - stop / session end → `idle` or clear per Core rules
   - never emit `working` to “look busy”
5. Keep legacy TUI `HERDR_*` integrations out of the native App path; do not
   dual-write conflicting state.
6. Validate with synthetic fixtures plus one real App tab per provider; record
   HOLD when App still shows `app: null` / `status: null`.

## DXK commands WSK can call

```bash
# Plan only (default): no layout mutation
devxkit herdr native-launch \
  --app-exe "$APP_EXE" --machine wsl \
  --space "$SPACE_ID" --folder "$WORKTREE" \
  --argv '["claude"]' --name "claude #N"

# Apply only after Director/operator authorization
devxkit herdr native-launch ... --core-socket "$CORE_PROFILE_SOCKET" --apply

# Observe placement; process and task_result stay null/unknown here
devxkit herdr native-observe --app-exe "$APP_EXE" --machine wsl \
  --terminal tN --core-socket "$CORE_SOCKET"
```

Related: [native observation](../herdr-native-observation.md), DXK issue #60,
Captain request from WSK #15 (visibility), herdr-app#98 (Cursor OSC gap).
