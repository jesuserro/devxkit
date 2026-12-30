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

## Evidence for a worker handoff

| Evidence | What it establishes |
| --- | --- |
| App space, tab, and terminal IDs | Where the terminal is visible. The space folder and tab title are launch context and UI metadata. |
| Core `cwd` and `git` | Git identity at the terminal's reported cwd. Core can report the launch checkout even while the worker is in a linked worktree. |
| Worker-reported Git evidence | Exact cwd, worktree root, Git common dir, branch or detached state, assigned base SHA, observed starting HEAD, and current HEAD. Verify against the assignment before edits and check the final Git state at handoff. |
| App `reported_agent` and `reported_state` | Native labels. `idle` and `done` describe reported activity. |
| Process identity | Requires independent evidence tying the worker session to a process, such as a verified PID and start time. App labels and terminal IDs carry no such proof. |
| Task verdict | Requires verified worker closure, the scoped diff and native validation for the exact HEAD, plus exact-SHA hosted checks when required. |

During #45 dogfood, App located the visible task tab and Core reported the
canonical main checkout for its terminal. The worker independently verified
its own cwd inside a managed linked worktree. The observer publishes terminal
Git evidence under `core.git` and leaves `agent_process` null and
`task_result` unknown. Missing or ambiguous selections and unavailable or
malformed native replies exit 3 with HOLD. The JSON includes local paths and
layout names. Use it locally and redact before sharing.

## Explicit personal policy

With a personal Herdr-first opt-in, launch every implementer through
DevXKit 1.19's `devxkit herdr native-launch`. Use the approved Capacity layout,
reuse the repository's existing space, and give each task a dedicated tab
with a visible central terminal and one writer in an isolated managed worktree.
Use HOME DC WSL for Linux project commands, including launch and observation
from the registered WSL Core environment. Use the separate HOME DC Windows
connector for native host checks and recovery. WorkstationKit owns connector
and host provisioning, the personal layout and private recovery.

Before edits, confirm `layout: capacity` with `"$APP_EXE" status` and verify
the central terminal in the task tab. Record the machine, space, tab and
terminal IDs with the worker's independently verified Git identity. Separately
confirm the native Agents panel shows the assigned implementer and its actual
reported state. Use `native-observe` to record `reported_agent` and
`reported_state` for the same terminal. Null or unknown is unverified. Record
provider-reported status without fabricating a state.

If placement or native Agents status cannot be verified, report HOLD before
implementation. A headless fallback requires explicit operator approval and
a record of the missing evidence and fallback used. DevXKit's portable public
defaults apply outside this opt-in.

At handoff, report native placement, reported status, process evidence and
task verdict separately. After verified task closure, close only the task
terminal you own. Leave it open when closure or ownership is uncertain.

## Native launch contract (`tab.new`)

When the personal opt-in is active, Directors plan launches with the portable
App command surface — not the legacy TUI cockpit observer path:

Check `devxkit delivery preflight --json` in the assigned worktree before
launch. The worker repeats it in the actual terminal before editing and
committing. The App launch checks the checkout and placement. Git author
and committer overrides in the Director's shell may differ from the worker's.
See [delivery preflight](delivery-preflight.md) for the recorded history
check before push.

```bash
# Dry-run (default): validates Capacity, space, folder Git identity, argv and
# duplicate Core cwd writers when a Core socket is supplied; prints redacted JSON; does not mutate layout.
devxkit herdr native-launch \
  --app-exe "$APP_EXE" --machine wsl \
  --space "$SPACE_ID" --folder "$WORKTREE" \
  --argv '["claude"]' --name "claude #60"

# Apply only with explicit authorization. No silent CLI/IDE fallback.
devxkit herdr native-launch ... --core-socket "$CORE_PROFILE_SOCKET" --apply
```

When the scoped instructions are long, keep `--argv` short and point at the
complete private task file. Write the full assignment to an owner-only file
outside the public tree, then launch with a short argument that tells the
provider to read that file:

```bash
devxkit herdr native-launch \
  --app-exe "$APP_EXE" --machine wsl \
  --space "$SPACE_ID" --folder "$WORKTREE" \
  --argv '["claude","Read and follow the complete scoped task in /private/<task>/task.md"]' \
  --name "claude #<issue>"
```

Dry-run first. A long argv entry is refused with `HOLD: argv entries are invalid`.
A short task-file argument passed dry-run and applied with the existing
placement and duplicate-writer checks. Preserve that guard; do not raise the
limit or add another launcher.

`native-launch` calls App `do tab.new` with explicit `space`, `folder`, `argv`,
`name` and `focus` (default false). It refuses Cursor IDE / editor GUI argv,
requires an exact linked worktree in the selected space Git family and an explicit Core profile socket on apply; refuses a second tab at that folder cwd and checks the new terminal against App and Core evidence,
and keeps `layers.process` null and `layers.task_result` unknown until
independent evidence exists. Shared JSON redacts paths to `$HOME…` and argv
past the provider basename unless `--include-local` is set for a private
operator transcript.

### Check placement after App adoption

Use the running Windows App's `ls` to match the repository space ID and
registered machine. Select that machine's Core profile socket explicitly.
The legacy `herdr` TUI and `hc machine ls` address separate inventories.
For a new task, prefer the explicit `native-launch` above. A live terminal
at the worktree cwd blocks a second launch. Inspect the existing tab first.

On App 0.1.21 and Core 0.1.23, a synthetic shell launched with `tab.new`
kept the requested space and tab name after 13 seconds. Core showed
`herdr.space` with the space ID and `where` with the space and tab names.
Use `native-observe` and `hc get` on the same Core profile to recheck the
returned terminal after 10–20 seconds. Confirm the App tab, Core cwd and
labels separately. This placement test used a shell without a provider.

With `hc run --bg`, App adoption can put a terminal under `work / 1` even
when `herdr.space` contains the repository name. If the App is unavailable,
record placement as unknown. For an explicitly authorized fallback, check
the exact owned terminal with `hc get "$TERMINAL"` after adoption. If needed,
correct the display label with `hc label "$TERMINAL" "where=$SPACE_NAME / $TAB_NAME"`
and recheck it. This label alone cannot verify App placement. If placement
or native provider status is required and unverified, report HOLD. A shell
running Cursor ACP without a reporting TTY can leave status unknown.

## Official status protocol vs installed hooks

Core documents status as the program's **OSC 7501** reports. Encode or decode
sequences without writing a TTY:

```bash
devxkit herdr osc7501 contract
devxkit herdr osc7501 encode --app cursor-agent --state idle --json
```

Installed Core 0.1.23 has no `hc report`. Observed host integrations for
Cursor (`sessionStart` → `herdr-agent-state.sh`), Codex and Pi still target the
legacy TUI `HERDR_*` socket API and are **not** App-compatible. Claude and
OpenCode had no Herdr status hooks in this dogfood. DXK does not install global
hooks or fabricate `working`. Host-specific OSC/`hc report` wiring is a
WorkstationKit handoff:
[native-agent-visibility-host-handoff.md](runbooks/native-agent-visibility-host-handoff.md).

## Operator-owned launch profile

Use the existing project space, one visible task tab and one authorized writer
per isolated managed worktree. Initial interactive launches in the #45 dogfood
prompted because their approval policy at launch was interactive. The operator
subsequently chose an autonomous profile for future launches in this environment.
Set that choice explicitly at launch. DevXKit's public defaults stay the same.

For the installed Codex CLI 0.170.0, `codex --version` and `codex --help`
confirmed `--cd`, `--sandbox workspace-write`, and
`--ask-for-approval never` for interactive launch. For an already assigned
managed worktree, the operator can use:

```bash
codex --cd "$WORKTREE" --sandbox workspace-write --ask-for-approval never
```

The same help lists `--worktree` for allocating a new managed worktree and
`--profile NAME` for layering an operator's named client configuration. Use
`--worktree` only when assigning a newly allocated worktree. Verify the
installed client and entry point before using flags. In 0.170.0,
`codex exec --help` does not list the interactive approval flag. The example
was verified against installed help without launching a worker.

The example above is the bounded workspace-only option. An operator may instead
explicitly select a personal full-access profile (Codex 0.170.0:
`--sandbox danger-full-access -a never`), as in the WorkstationKit personal
launcher. This grants access with the operating-system privileges of that
user; it is not the public default. Use the operator-owned selection, not an
implicit escalation. Denied operations remain failures. Keep one writer per worktree, repository
governance and exact-SHA gates. Escalation, implicit paid fallback and Cursor
IDE are outside this profile. A permission blocker goes to the operator as
HOLD. The operator owns the selection and WorkstationKit owns personal client
configuration and provisioning. Follow the explicit personal policy above
when native observation is required.

Quota stays unknown in the Herdr snapshot. Use the existing
`devxkit agent usage quota` inventory for supported provider evidence and
retain its per-window timestamps, sources and unknown or stale status. An
opt-in exchange needs a stable, documented, versioned snapshot contract and
an explicit producer and freshness policy. Pi is a client whose quota
evidence comes from its configured provider or account. Keep unknown or stale
provider evidence as reported. Track provider coverage under [#37]. This
increment reads no credential stores, browser tokens or private Herdr shared
state and makes no model requests.

[core]: https://github.com/herdrdev/herdr-core/blob/v0.1.23/schema/README.md
[#37]: https://github.com/jesuserro/devxkit/issues/37
