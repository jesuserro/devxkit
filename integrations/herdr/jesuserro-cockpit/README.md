# Jesús Erro Cockpit — Herdr local plugin (registration only)

Since plugin version 0.4.0 this plugin is an **inert registration**. Its
manifest declares no `[[panes]]`, `[[actions]]`, `[[startup]]` or `[[events]]`,
so linking or enabling it can never launch a process.

The former entries were retired:

- `desktop-commander` (`🟢 DC`) ran an unpinned `npx ... remote` client. Desktop
  Commander is now provided by the workstation's own local service, so a second
  client is neither needed nor wanted.
- `dil-bridge` (`🌉 DIL`) ran the resident DIL bridge. DIL is frozen historical
  compatibility (see [legacy DIL](../../../docs/legacy-dil.md)).

Evidence, Herdr semantics and the reversible migration are in
[herdr-plugin-retirement.md](../../../docs/herdr-plugin-retirement.md).

## Ownership boundary

| Layer | Owns | Does not own |
|-------|------|--------------|
| **DevXKit** | This plugin source (`integrations/herdr/jesuserro-cockpit/`), docs, and read-only readiness probes | Herdr-generated agent integration hooks |
| **Herdr** | Native integrations (`herdr integration install …`), generated files such as `herdr-agent-state` scripts, and Herdr-managed hook JSON | Cockpit plugin source in this repo |

Herdr owns native generated integrations/hooks. Do **not** copy Herdr-generated
integration scripts (`herdr-agent-state`) or hook JSON into DevXKit or configuration templates.

Herdr has no per-tab color and no public `herdr tab move`; do not invent either.
Optional manual keybindings (`move_tab_previous = "alt+shift+left"`,
`move_tab_next = "alt+shift+right"`) are the only supported ordering aid.
Use `herdr tab rename <tab-id> "<label>"` directly if you want a custom label.

## Link / status

```bash
devxkit herdr cockpit status
devxkit herdr cockpit link --dry-run
devxkit herdr cockpit link        # wraps: herdr plugin link <resolved-source> --enabled
herdr plugin list --plugin jesuserro.cockpit --json
```

Repeating `link` reports `unchanged`; stale or wrong-source registrations are
relinked and verified. Linking only registers the plugin id `jesuserro.cockpit`.
