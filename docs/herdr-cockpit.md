# Herdr cockpit integration

DevXKit owns the plugin source at `integrations/herdr/jesuserro-cockpit/` and
includes that source in installed packages. Herdr owns native integrations and
generated `herdr-agent-state` files; do not copy Herdr-generated state into
DevXKit.

Use the DevXKit wrapper for normal setup and upgrades:

```bash
devxkit herdr cockpit status
devxkit herdr cockpit link --dry-run
devxkit herdr cockpit link
herdr plugin pane open --plugin jesuserro.cockpit --entrypoint desktop-commander
```

`devxkit herdr cockpit link` resolves its source from the installed or checked-out
DevXKit product, then wraps `herdr plugin link <resolved-source> --enabled`. It
queries `herdr plugin list --plugin jesuserro.cockpit --json` before mutation.
An already-current link reports `unchanged`; missing links report `linked`;
disabled, stale, or wrong-source links report `relinked`. The command verifies
the final source and enabled state. `status --json` exposes the same resolved
and registered source paths for automation.

Link status is independent of the historical DIL bridge. The plugin deliberately
registers no `startup` or `workspace.created` bridge hook: automatic DIL orchestration was retired during private
development, and an installed wheel is not a repository workspace.
Linking the plugin only registers its panes; it does not inspect, create, or
repair bridges in absent or unrelated DevXKit workspaces. Herdr continues to own
its official generated integration hooks. Use `devxkit agent dispatch bridge-health`
only for explicit historical diagnostics.

### Bootstrap or adopt from WorkstationKit

Once the public v0.9.15 tag is published, install standalone DevXKit, then
reconcile the link:

```bash
uv tool install "git+https://github.com/jesuserro/devxkit.git@v0.9.15"
devxkit herdr cockpit link
devxkit herdr cockpit status
```

WorkstationKit may invoke those DevXKit commands during workstation materialization. It
must not supply a WorkstationKit plugin path. After every managed workstation reports
the DevXKit-owned source, the temporary
`herdr/plugins/jesuserro-cockpit/` compatibility copy can be removed after consumer tests pass. Rerun `devxkit herdr cockpit link` after a DevXKit upgrade
if the installed package path changes.

Read-only pane identity and redacted output (never starts a server):

```bash
devxkit herdr cockpit panes --read 20
```

### Observe a headless external Codex worker

After an authorized director launches Codex outside Herdr, run one bounded sync
from that worktree. No session ID or transcript path is needed:

```bash
devxkit herdr cockpit observe --cwd /srv/worktrees/example-api
```

The command discovers the current user's process through `/proc`, requires the
exact `pid:starttime` identity, exact process/session cwd, and an open native
rollout file with matching inode/device. It then creates or reuses a workspace
labelled `DXK observe codex …` and runs only `devxkit agent tail` there. Repeating
the command reuses an active observer; after its bounded timeout or after the
observer is closed, repeat it to sync again. To sync every verifiable Codex
worktree in one explicit invocation, use `--all`.

For a named Herdr server, both sides name the same session:

```bash
# Operator starts or attaches the isolated Herdr session first
herdr --session engineering

# Director, after launching the external worker, runs a bounded sync
devxkit herdr cockpit observe --session engineering --cwd /srv/worktrees/example-api
```

`observe` never starts a Herdr server. Closing/detaching its ordinary observer
pane stops only the bounded tail; it has no PTY, ownership, signal, input, or
cancellation relationship with the external worker. The pane shows only the
existing sanitized DevXKit tail. Process exit, silence, a Herdr pane state, and
even a native `task_complete` log event are evidence, not a claim that validation
or the task succeeded; an externally launched process's exit code is unknown.

Automatic live mapping currently fails closed for:

- Codex processes that append and close their rollout instead of holding it open.
- Claude and OpenCode, whose historical stores do not prove a live PID/session
  binding.
- Cursor, whose transcript format does not prove a project/session mapping.

Those cases are printed as `unknown`; no observer pane is created by guessing.
Historical `devxkit agent tail` commands remain available when an operator has
separate, explicit session evidence. No WorkstationKit change is required.

Evidence and decision: [herdr-cockpit-discovery.md](herdr-cockpit-discovery.md).

For low-level Herdr diagnostics, the wrapped commands remain available:

```bash
herdr plugin link "$(pwd)/integrations/herdr/jesuserro-cockpit" --enabled
herdr plugin list --plugin jesuserro.cockpit --json
```

The `desktop-commander` pane uses the `🟢 DC` label and best-effort
`herdr tab rename`. Rename failure does not block the workload. Herdr currently
has no supported per-tab color or automatic `herdr tab move`; do not invent
either capability. Optional manual keybindings may use `move_tab_previous`.

`devxkit herdr cockpit status` and `devxkit agent doctor` are read-only. A missing
Herdr binary, integration, or plugin is a WARN in `agent doctor` and does not
require a live Herdr server in CI. `agent doctor` resolves the same canonical
installed-package or DevXKit-checkout cockpit source as `cockpit status`; consumer
repositories do not need their own `integrations/herdr/jesuserro-cockpit`
manifest. The link command never sets `HERDR_ENV`, installs Herdr-generated
integrations, or changes Codex trust policy.

### Historical DIL bridge

The `dil-bridge` pane remains from the private v0.9.1 milestone for historical reproduction
and explicit diagnostics, but it is not automatically opened or repaired. The
legacy bridge was the bounded Git-writable closure actor for workers whose
managed sandbox could edit source but could not write `.git`.
After completing the ignored `pr-body.md`, the worker uses plain
`devxkit agent validate <issue>` as its one final validation command. The wrapper
runs the configured suite once, then probes Git metadata. When metadata is
read-only/unavailable, DevXKit persists PASS evidence and the exact changed-file
snapshot under `.agent-runs/<issue>/`, without changing Git metadata, and
automatically requests closure.

On its next poll, the bridge verifies repository, workspace, issue, expected
branch, base HEAD, configured validation commands, evidence digest, and file
hashes. It then checkpoints an idempotent commit → non-force push/upstream →
Draft PR → exact-HEAD Delivery Pack sequence. A retry adopts only the exact
expected interrupted commit and reuses the existing Draft PR and canonical
Delivery Pack. It does not rerun validation and cannot mark Ready, merge,
release, or deploy. Any unexpected branch/worktree/evidence or moved remote
HEAD fails closed in the closure request.

`dispatch bridge --once`, `dispatch consume`, and validation's explicit
`--request-closure` are manual diagnostic/fallback surfaces only. They are not
the documented normal managed-worker topology; the resident bridge remains
available after a per-request wait timeout and can consume later closure.

This is historical distribution-closure behavior retained for compatibility.
For ordinary work, use the [current workflow](runbooks/operational-flow.md).
