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
Linking the plugin only registers it (it declares no panes, actions, startup or event hooks since 0.4.0; see [herdr-plugin-retirement.md](herdr-plugin-retirement.md)); it does not inspect, create, or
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
rollout file with matching inode/device. Observers use Herdr's own hierarchy:
one workspace per canonical local repository family, labelled with its
configured alias or else `DXK repo <name> <identity>`, and one tab per
task/provider session, labelled `codex [#issue] <key6>`, with the exact worktree as the tab pane's
cwd. The family is the real path of the canonical Git common dir
(`git rev-parse --path-format=absolute --git-common-dir`), so the main
checkout, linked worktrees and detached worktrees share one space, while a
different local repository family — even one with the same directory name —
stays separate through its collision-resistant identity. Each sync runs only
`devxkit agent tail` in its tab. Repeating the command reuses the active
observer tab. The default observer lifetime is one hour (3600 seconds);
use --timeout for a shorter explicit bound. After expiry or closure, repeat
the same observe command to reuse the verified idle observer. Expiry never
proves worker completion. To sync every verifiable Codex worktree in one
explicit invocation, use `--all`. Pass `--issue N` to make the tab labels
carry the issue number (labels only; identity never depends on them).

### One canonical Herdr server

Every `panes`, `observe`, `reconcile` and `cleanup` call targets exactly one
server. Resolution order (first match wins):

1. `--session NAME` on the command line (`--session default` selects the
   unnamed default server explicitly);
2. `$DEVXKIT_HERDR_SESSION`;
3. `[herdr] session` in the local preference file (below);
4. the default socket, only when unambiguous.

Without a selection DevXKit asks Herdr (`herdr session list --json`, read-only;
the native top-level `{"sessions": [...]}` and a socket `result` envelope are
both understood) which servers run. A running named server, an unreadable or
unrecognized answer, or an unavailable configured server is a refusal (exit 3)
that names the fix; DevXKit never silently falls back to the default socket and
never starts a server. A running named server alone never selects itself.

```bash
# Operator starts or attaches the chosen server first (placeholder name)
herdr --session NAME
devxkit herdr cockpit observe --session NAME --cwd /srv/worktrees/example-api
```

### Local preferences (`herdr.toml`)

One bounded, user-owned file holds the session and display aliases; it is not
tracked and DevXKit ships no personal defaults. Location:
`$DEVXKIT_HERDR_CONFIG`, else `${XDG_CONFIG_HOME:-~/.config}/devxkit/herdr.toml`
(an explicitly requested file must exist; the absent default location is fine).
It must be a regular file of at most 64 KiB with strict types:

```toml
schema_version = 1

[herdr]
session = "NAME"                 # optional; "default" is valid

[[space]]
path  = "~/src/example-api"      # absolute or ~; the canonical checkout
label = "API"                    # <=24 chars of [A-Za-z0-9_.-]; unique
```

An alias binds to the exact canonical Git family (the `path` must be the
family's canonical checkout — not a linked worktree, branch name or guessed
remote). The family workspace is then labelled with exactly that alias, so the
sidebar leads with it; the identity hash stays in native tokens. Without an
alias the generic `DXK repo <name> <identity>` label remains.

### Reconcile and cleanup

`devxkit herdr cockpit reconcile` (dry-run; `--apply` to act) renames an
existing family workspace to its alias. A candidate is found by native token or
known label, must hold at least one pane that resolves to the configured
family, may hold only deleted-cwd panes that carry an observer token, and is
refused on any pane of another family, an ambiguous match or a label
collision; each rename is re-verified immediately before it runs. Tabs, panes
and processes are never touched; human and legacy `DXK observe …` workspaces
are reported untouched.

`devxkit herdr cockpit cleanup (--pane ID | --key FULL_KEY) --verified-complete
[--apply]` closes exactly one finished observer tab. It requires the observer
token and a token-verified family workspace, a tab holding only that pane, an
idle shell, at least one other tab in the workspace, and the director's
`--verified-complete` assertion (made only after verified task closure; a timeout
or observer exit never counts). Dry-run is the default and `--apply` re-checks
everything before the single close. Unknown, busy, unverified and legacy
targets are refused. Logs, checkpoints and CI evidence are outside Herdr and
untouched.

### Identity loss after a restart, and explicit repair

Herdr's native display tokens (`devxkit_family` on workspaces,
`devxkit_observer` on panes) do not survive a server restart or session
restoration, while labels do. Observation keeps working through the
exact-pane-cwd fallback, but ownership-verified operations stay fail-closed:
with the workspace family token missing, a cleanup dry-run refuses with
`the workspace is not token-verified` — this is exactly the refusal an
owned-observer cleanup hit after a session restoration (the recorded cause of
that specific token loss was never verified; unknown is treated as unknown,
never as pass).

`devxkit herdr cockpit repair --workspace ID [--expect-cwd PATH] [--apply]`
re-attaches the one missing family token, conservatively. Repair proceeds
only with **independent evidence**, never the label alone:

- every readable pane cwd is resolved through the canonical Git common dir,
  all resolvable panes must agree on one family, and at least one must
  resolve (unresolvable historic panes are tolerated only with a native
  observer token);
- at least one pane carries a native `devxkit_observer` token, so a purely
  human workspace can never acquire a family token (a token would let later
  syncs claim that space as the family workspace);
- the workspace label still matches one of that family's known label shapes
  (generic or configured alias) — supporting consistency, never identity;
- `--expect-cwd`, when given, must resolve to the same family.

A workspace that already carries a different family token is refused, and
anything ambiguous or unproven is refused (HOLD), never guessed. Dry-run is
the default; `--apply` re-verifies every condition immediately before the
single `workspace report-metadata` call and verifies the token afterwards.
After a repair, the same cleanup dry-run verifies again and later syncs reuse
the one canonical workspace without duplicates. No tab, pane, process or
server state moves, and native logs are untouched.

### Retiring a provably completed legacy observer workspace

A legacy v1.1 observer workspace (label `DXK observe <agent> <key16>`) keeps
working forever; after its task is verified complete, the operator may retire
the duplicate space explicitly:

```bash
devxkit herdr cockpit retire --legacy-workspace ID --verified-complete [--apply]
```

Retirement closes exactly one legacy workspace — the single tab whose one
pane carries the native observer token matching the label key, with an idle
shell and the director's `--verified-complete` assertion. Closing the only tab
retires the observer-only workspace; the report records whether Herdr removed
it outright. A lost pane token, a busy pane, a second tab, a human or family
workspace, or anything unreadable is **HOLD**: reported and refused, never a
deletion target. Family workspaces, active/unknown/human panes and native
logs are never touched. Dry-run is the default and `--apply` re-checks
everything before the single `tab close`.

The isolated live proof of both lifecycles on a real Herdr 0.9.5 (private
socket, temporary HOME/XDG state) is
`tests/standalone/herdr_repair_check.sh`.

`observe` never starts a Herdr server. Closing/detaching its ordinary observer
pane stops only the bounded tail; it has no PTY, ownership, signal, input, or
cancellation relationship with the external worker. The pane shows only the
existing sanitized DevXKit tail. Process exit, silence, a Herdr pane state, and
even a native `task_complete` log event are evidence, not a claim that validation
or the task succeeded; an externally launched process's exit code is unknown.

### Observe a director-launched session from its explicit id

An authorized director normally learns the exact provider session id when it
launches the worker (Codex/Claude/OpenCode headless output or its own `--session-id`).
Right after launch, with no human typing and no `tail` command, the director
may call the explicit hook. `--agent-session` is the provider session id;
`--session` still names only a Herdr server session:

```bash
devxkit herdr cockpit observe --agent codex    --agent-session FULL_UUID --cwd /srv/worktrees/example-api
devxkit herdr cockpit observe --agent claude   --agent-session FULL_UUID --cwd /srv/worktrees/example-api
devxkit herdr cockpit observe --agent opencode --agent-session ses_...  --cwd /srv/worktrees/example-api
```

Before any pane is created the command verifies native evidence for that
**exact** id and **exact** `--cwd`: Codex rollout metadata, the Claude project
file header, or the OpenCode database row. Prefixes, `--latest`, a different
cwd, symlinked or foreign-owned files, missing or partial metadata, Cursor and
unknown providers all fail closed (exit 3, nothing created). If the native file
is not written yet, retry in a moment. Optional `--codex-home`, `--claude-home`
and `--opencode-db` select non-default native stores.

The resulting observer tab (in the same family
space, labelled `<agent> [<#issue>] <key6>`; historical `DXK <agent> …` tabs
are still recognized) runs
only the existing bounded, sanitized tail: Codex `--follow-log` (also for
append-and-close writers; ends at a new `task_complete`, rotation or timeout),
Claude explicit `--follow-log`, or OpenCode bounded `--watch`. It is log-only:
no PID, process identity, liveness or success is claimed, and it is separate
from the automatically proven Codex process observer above. The key is a hash of
agent, id and exact cwd, so repeating the call reuses the same tab; a
labelled tab whose pane is busy is left untouched and reported as
`reused` without claiming that its process is this observer. Prompts, tool
arguments/results, reasoning, secrets and transcript paths are never shown.

Labels are never trusted alone. A family space is claimed only when Herdr's
native workspace token matches the family identity, or — after a server
restart, which drops those display tokens — when every pane cwd in the
candidate resolves to the same canonical common dir. A labelled tab is claimed
only when it holds exactly one pane at the exact worktree with the native
observer token matching the full session key. If the token is lost on restart,
a matching tab is left untouched and no duplicate is created. The optional
issue label is display metadata, not session identity. Duplicate
family-workspace labels, duplicate tab labels, foreign pane cwds and
unsupported tab APIs are refused fail-closed; nothing is renamed, moved,
migrated or closed, and human workspaces stay untouched. Exact v1.1
single-session workspaces (`DXK observe …`) keep working and are matched and
reused unchanged before any new-layout creation; no automatic migration
exists. Closing an observer tab or pane ends only that bounded tail; the
external worker is outside Herdr's lifecycle.

A directory that is not inside a Git repository keeps deterministic
per-directory grouping (`DXK dir <name> <identity>`), so explicit log-only
observation still has a stable, readable space there.

The full isolated proof (real Herdr 0.9.5 on a private unique socket with a
temporary HOME/XDG state, empty plugin registry verified first) is
`tests/standalone/herdr_layout_check.sh`.

If no Herdr server is running the command prints a next step and exits 3; it
never starts one. The human attaches with the native client:

```bash
herdr                      # default server
herdr --session NAME       # or the named server, using --session NAME above
```

Automatic live mapping (no id supplied) fails closed for:

- Codex processes that append and close their rollout instead of holding it open
  (use the explicit hook above).
- Claude and OpenCode, whose stores do not prove a live PID/session binding
  (use the explicit hook above for log-only observation).
- Cursor, whose transcript format does not prove a project/session mapping; it
  stays unsupported even with an explicit id.

Those cases are printed as `unknown`; no observer pane is created by guessing.
`devxkit agent tail --start-ticks` is accepted only with `codex --pid` and binds
the same attached process; other providers refuse it. No WorkstationKit change is required.

Evidence and decision: [herdr-cockpit-discovery.md](herdr-cockpit-discovery.md).

For low-level Herdr diagnostics, the wrapped commands remain available:

```bash
herdr plugin link "$(pwd)/integrations/herdr/jesuserro-cockpit" --enabled
herdr plugin list --plugin jesuserro.cockpit --json
```

The former `desktop-commander` (`🟢 DC`) pane was retired; use `herdr tab rename`
directly for labels. Herdr currently has no supported per-tab color or automatic
`herdr tab move` (see `move_tab_previous` for a manual keybinding); do not invent
either capability.

`devxkit herdr cockpit status` and `devxkit agent doctor` are read-only. A missing
Herdr binary, integration, or plugin is a WARN in `agent doctor` and does not
require a live Herdr server in CI. `agent doctor` resolves the same canonical
installed-package or DevXKit-checkout cockpit source as `cockpit status`; consumer
repositories do not need their own `integrations/herdr/jesuserro-cockpit`
manifest. The link command never sets `HERDR_ENV`, installs Herdr-generated
integrations, or changes Codex trust policy.

### Historical DIL bridge

The `dil-bridge` pane was removed in plugin 0.4.0 and is no longer launchable; this section is
historical documentation of the private v0.9.1 milestone. The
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
