# Jesús Erro Cockpit — Herdr local plugin

DevXKit-owned Herdr plugin that exposes managed cockpit tabs:

- **Desktop Commander** (`🟢 DC`)
- **Historical DIL dispatch bridge** (`🌉 DIL`) — retained for explicit v0.9.1
  diagnostics, not automatic startup or workspace reconciliation

## Ownership boundary

| Layer | Owns | Does not own |
|-------|------|--------------|
| **DevXKit** | This plugin source (`integrations/herdr/jesuserro-cockpit/`), docs, and read-only readiness probes | Herdr-generated agent integration hooks |
| **Herdr** | Native integrations (`herdr integration install …`), generated files such as `~/.codex/herdr-agent-state.sh`, `~/.cursor/herdr-agent-state.sh`, and Herdr-managed hook JSON | Cockpit plugin source in this repo |

Herdr owns native generated integrations/hooks. Do **not** copy Herdr-generated
integration scripts (`herdr-agent-state`) or hook JSON into DevXKit or configuration templates.

Herdr 0.9.1 does **not** expose custom per-tab colors. The green signal is the emoji in the pane/tab label (`🟢 DC`) only — no fake tab-color capability.

## Link / status / open

The supported workstation path works from an installed DevXKit package or a DevXKit
checkout:

```bash
# Diagnose the registered source without mutation, then reconcile it.
devxkit herdr cockpit status
devxkit herdr cockpit link --dry-run
devxkit herdr cockpit link

# Confirm registration
herdr plugin list
herdr plugin list --plugin jesuserro.cockpit --json

# Open the operator-facing pane. The plugin does not automatically start or
# repair the historical DIL bridge.
herdr plugin pane open --plugin jesuserro.cockpit --entrypoint desktop-commander
```

The DevXKit command wraps
`herdr plugin link <resolved-devxkit-source> --enabled`. Repeating it reports
`unchanged`; disabled, stale, and wrong-source registrations are relinked and
verified. A link/relink only registers the plugin panes. Dotfiles bootstrap should invoke this command after installing DevXKit,
not carry or link a compatibility copy of the plugin.

Optional status checks (read-only; also covered by `devxkit agent doctor` when Herdr is installed):

```bash
herdr --version
herdr integration status
command -v cursor-agent
devxkit agent dispatch status
devxkit agent dispatch bridge-health --json
```

## Manifest contract (plugin v1)

- Plugin id: `jesuserro.cockpit`
- Pane `desktop-commander`: title `🟢 DC`, placement `tab`,
  command `bash bin/desktop-commander-tab.sh`
- Pane `dil-bridge`: title `🌉 DIL`, placement `tab`,
  command `bash bin/dil-bridge.sh` (requires real `HERDR_ENV=1`; refuses to spoof)

### Automatic tab rename

Launchers best-effort rename via `herdr tab rename "$HERDR_TAB_ID" "<label>"`
using `HERDR_BIN_PATH` when present. Rename failures do not block the workload.

### Historical DIL bridge behavior

The manifest deliberately has no `[[startup]]` or `workspace.created` bridge
hook. Issue 2 retired DevXKit-owned orchestration, so the installed plugin never
infers a repository from its `site-packages` path and never touches absent or
unrelated workspaces. If explicitly opened for historical diagnostics, the
resident pane runs `devxkit agent dispatch bridge`, which consumes versioned
requests under `.agent-runs/*/dispatch/herdr/request.json` and bounded closure
requests under `.agent-runs/*/closure/request.json`. It validates repo /
issue / branch / HEAD / adapter / backend identity, submits once to an explicit
Herdr agent (or creates `dil-<issue>` in a sibling pane), and persists lifecycle
evidence. Pane metadata exposes workspace/repository identity and a TTL poll
heartbeat; health additionally verifies exact foreground process argv/cwd.
Manual fallback: `devxkit agent dispatch consume <issue>`.

For a validated worker whose sandbox cannot write `.git`, the same bridge is
the Git-writable mechanical closure actor. Plain `devxkit agent validate <issue>`
automatically detects that condition and binds the closure request to exact PASS
evidence from its single suite run and the changed-file snapshot. The bridge
resumes commit, non-force push/upstream, Draft PR, and
exact-HEAD Delivery Pack checkpoints without rerunning validation. Any changed
workspace/branch/diff/evidence or moved remote HEAD is recorded as an error and
refused. This lane cannot mark Ready, merge, release, or deploy.

`bridge --once` remains a manual historical diagnostic fallback only. Herdr
native generated integration hooks remain Herdr-owned.

### Tab order (leftmost) — unsupported automatically

Herdr 0.9.1 has **no** public `herdr tab move`. Optional keybindings:

```toml
move_tab_previous = "alt+shift+left"
move_tab_next = "alt+shift+right"
```

See [Herdr integration](../../../docs/herdr-cockpit.md) and [ownership boundary](../../../docs/ownership.md).
