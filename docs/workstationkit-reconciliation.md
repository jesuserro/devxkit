# WorkstationKit reconciliation

WorkstationKit is the canonical public workstation configuration at
[`jesuserro/workstationkit`](https://github.com/jesuserro/workstationkit). Its
conventional checkout is `~/workstationkit`. DevXKit remains a standalone
project-operations product: it does not install, activate, mutate, or import
implementation assets from WorkstationKit.

## Root discovery and compatibility

Shared workstation root discovery uses this precedence:

1. `WORKSTATIONKIT_ROOT`;
2. `DEVXKIT_DOTFILES_ROOT`, then its `DEVX_DOTFILES_ROOT` product bridge;
3. applicable generic compatibility inputs in the order `DOTFILES_ROOT`,
   `DOTFILES_DIR`, `DOTFILES_SOURCE`;
4. `~/workstationkit`.

There is no implicit `~/dotfiles` fallback. The generic inputs remain useful to
third-party dotfiles layouts and old explicit integrations; their names do not
make the retired DevX/Dotfiles repository canonical.

The public Python names `resolve_dotfiles_root`, `maybe_dotfiles_root`, and
`DotfilesRootError`, the CLI group `devxkit dotfiles`, the `devxkit profile`
group, and schema-v1 `dotfiles_root` JSON keys are retained compatibility
identifiers. Renaming them would be a separate breaking API decision.

## Retired backend boundary

WorkstationKit uses Nix/Home Manager. It does not provide the retired
`scripts/profile-current.sh`, `bin/dotfiles-update`, Chezmoi application flow,
global mise flow, or the old `update-check` and `mise-install` targets. Target
names that may exist independently in WorkstationKit are not treated as proof
of the retired backend.

Root discovery therefore does not imply backend validity. Compatibility
commands validate the old script boundary separately and fail closed with
WorkstationKit guidance before running `make`, Git synchronization, Chezmoi, or
the legacy update launcher. An explicit compatibility root may retain the old
behavior when its required backend is present. Scoped Git pull target
validation accepts only HTTPS or SSH URLs for `jesuserro/workstationkit` on
GitHub, either as `origin` or as the `upstream` of a fork. The retired
`jesuserro/dotfiles` origin and unrelated origins are refused.

DevXKit does not translate retired operations into guessed WorkstationKit
commands. Workstation changes follow WorkstationKit's own documentation and
authorization boundary.

## Independent portable assets

Packaged GitNexus helpers, the MCP manifest, and packaged `devxkit-*` skills
resolve from the installed DevXKit distribution. `WORKSTATIONKIT_ROOT` does not
redirect them through WorkstationKit. The explicit
`DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT` GitNexus helper bridge remains
only for documented legacy consumers. Repository inventory remains an
operator-owned TOML file; DevXKit neither overwrites it nor discovers or
refreshes indexes implicitly.

The canonical inventory self entry is conventionally:

```toml
[[repos]]
name = "workstationkit"
path = "~/workstationkit"
branch = "main"
upstream = "refs/remotes/origin/main"
```

This is an example, not a file DevXKit materializes.

## Audit classification

- **Active references:** WorkstationKit repository identity, root discovery,
  ownership, current inventory examples, current consumer delegation, help,
  diagnostics, and origin validation use `workstationkit` semantics.
- **Compatibility references:** public `dotfiles` command/Python/JSON names,
  `DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT`, applicable generic
  `DOTFILES_*` variables, old backend target constants, and synthetic tests
  remain deliberately named and are guarded as described above.
- **Generic references:** lower-case “dotfiles” may describe any user's
  configuration files or a third-party repository and is not rewritten when
  it does not identify the retired product.
- **Historical references:** earlier release notes, frozen DIL documentation,
  source-provenance notes, old command tables, and regression fixtures retain
  their original names when changing them would falsify history. Current
  guidance beside those records identifies WorkstationKit where needed.

All committed tests and examples use synthetic paths and repository URLs. Live
checkout identity, origin checks, GitNexus status, and refresh dry-run are
read-only operator evidence and are not embedded in the repository.
