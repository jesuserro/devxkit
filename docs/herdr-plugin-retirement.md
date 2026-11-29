# Herdr cockpit plugin: retired pane entries (v1.1)

Plugin `jesuserro.cockpit` 0.4.0 declares **no executable entries**. This note
records why and how to migrate. Paths and names below are synthetic examples.

## What changed

| Former entry | Problem | Now |
|--------------|---------|-----|
| pane `desktop-commander` (`🟢 DC`) | `exec npx @wonderwhy-er/desktop-commander@latest remote`: unpinned package, and a second, paid Remote client next to the workstation's local Desktop Commander service | Removed |
| pane `dil-bridge` (`🌉 DIL`) | Launched the resident DIL bridge; DIL is frozen ([legacy-dil.md](legacy-dil.md)) | Removed |
| `bin/*.sh` launchers (including the unreferenced autostart script) | Only existed for the panes above | Deleted (kept in Git history) |

The plugin id, name and the `devxkit herdr cockpit status|link` contract are
unchanged, so existing registrations stay valid and `link` keeps reporting
`unchanged` / `relinked` as before.

## Herdr 0.9.5 semantics (verified in an isolated sandbox)

- `herdr plugin link <path> --enabled` only records the manifest in the plugin
  registry. It runs nothing; it works with no Herdr server running.
- A manifest with no `[[panes]]`/`[[actions]]`/`[[startup]]`/`[[events]]` links,
  enables and lists cleanly (`plugin_list` shows no pane, action or startup keys).
- Processes start only through `herdr plugin pane open|focus`, plugin actions,
  `[[startup]]` or `[[events]]` hooks, and all of those need a running server and
  a declared entry. With none declared, nothing can be launched by the plugin.
- Pane `command` runs relative to the plugin root; the packaged wheel ships the
  plugin under `devxkit/assets/herdr/jesuserro-cockpit` (see `pyproject.toml`).

Note: `HERDR_HOME` does **not** isolate Herdr's registry on 0.9.5. Sandbox with
`HOME` and the `XDG_*` variables pointing at a temporary directory, and confirm
with a read-only `herdr plugin list` before any `link`.

## Operator migration (reversible)

1. Upgrade DevXKit, then reconcile the registration:
   ```bash
   devxkit herdr cockpit status
   devxkit herdr cockpit link --dry-run
   devxkit herdr cockpit link
   ```
2. Close any tab you previously opened from the old panes yourself
   (`herdr plugin pane close <pane-id>` or the UI). Nothing is deleted
   automatically; Herdr config and sessions are untouched.
3. Use the workstation's local Desktop Commander service for DC; use native
   Herdr tabs/panes for everything else.

Optional full retirement (no plugin at all): `herdr plugin unlink jesuserro.cockpit`.
Reverse it with `devxkit herdr cockpit link`.

To get the old panes back for historical reproduction, check out the 0.3.0
manifest and scripts from Git history and `herdr plugin link` that directory.
This is not recommended for current work.

## Handoffs (not changed here)

- `src/devxkit/agent/bridge.py` still names entrypoint `dil-bridge`; with the pane
  gone, the frozen `dispatch bridge-ensure` path fails closed with a Herdr
  error. Removing that dead code belongs to a DIL-retirement change.
- `docs/herdr-cockpit-discovery.md` (evidence record for #9) still describes the
  DC pane as the thing to reuse; treat it as historical for the pane decision.
