# Native Herdr App and Core observation

`devxkit herdr native-observe` reads a running Windows Herdr App's published
`ls` output. This increment was developed against App 0.1.18 and WSL Core
0.1.23. Use an absolute App executable path and the exact App machine name.

```bash
devxkit herdr native-observe --app-exe "$APP_EXE" --machine wsl
devxkit herdr native-observe --app-exe "$APP_EXE" --machine wsl \
  --terminal t7 --core-socket "$CORE_PROFILE_SOCKET"
```

The first command returns terminal placements and App-reported agent and
status labels. The second selects a single terminal and an explicit, already
running local Core profile by absolute Unix socket path. Supply the socket
for the same machine and profile yourself. The link uses the App's qualified
terminal address and the selected Core's local address. Terminal IDs can
repeat on different profiles, so the machine-to-socket association is an
operator assertion. No profile discovery or remote connections are performed.
The adapter calls Core's [public terminal.list API][core], which avoids the
auto-start path in `hc`. Use the Windows App's machine column to select the
machine. The separate Windows `hc.exe machine ls` and App `status` commands
are outside this snapshot.

Core contributes its terminal cwd, with canonical local Git worktree root,
common dir, linked worktree flag, branch and HEAD where resolvable. The
App's space folder can be the project checkout while the worker is in an
isolated managed worktree. Core can also report the project checkout for that
terminal. Confirm the worker's actual cwd and Git identity from the worker.
A terminal status, including idle or done, carries no task verdict. Missing
or ambiguous selections and unavailable or malformed native replies exit 3
with HOLD. Optional fields without evidence are null or unknown. The JSON
includes local paths and layout names. Use it locally and redact before sharing.

Use existing project spaces with a visible task tab and one authorized worker
per isolated managed worktree. Use the native agent CLI directly when App
observation is unavailable. Legacy `devxkit herdr cockpit` commands retain
their separate TUI session selection. WorkstationKit owns provisioning.

Quota stays unknown in the Herdr snapshot. Use the existing
`devxkit agent usage quota` inventory for supported provider evidence and
retain its per-window timestamps, sources and unknown or stale status. An
opt-in exchange needs a stable, documented, versioned snapshot contract and
an explicit producer and freshness policy. Track provider coverage under
[#37]. This increment reads no credential stores, browser tokens or private
Herdr shared state and makes no model requests.

[core]: https://github.com/herdrdev/herdr-core/blob/v0.1.23/schema/README.md
[#37]: https://github.com/jesuserro/devxkit/issues/37
