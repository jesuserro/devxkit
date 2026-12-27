# DevXKit ownership boundary

DevXKit owns portable product code, packaged policy/catalog assets, project
templates, deterministic fixtures, and integrations whose behavior travels
with the CLI, including cross-project operations (GitNexus status/refresh
across an explicit repository inventory, per-index concurrency evidence, and
read-only agent runtime observability). WorkstationKit owns a person's machine
state: the Nix flake and Home Manager modules, shell profiles, editor and
agent client configuration, MCP registration, sops-nix secret publication,
package installation, authentication and host bootstrap. Chezmoi, global mise
and the DevXKit/DIL bootstrap are retired workstation owners (WorkstationKit
`docs/TOOL_OWNERSHIP.md`); they are absence invariants there, not a current
materialization path.

The boundary is intentionally asymmetric. DevXKit may discover the
WorkstationKit root for diagnostics, but does not source product assets or run
activation from it. Resolution is `WORKSTATIONKIT_ROOT`, then the
`DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT` bridge, then applicable generic
`DOTFILES_ROOT`, `DOTFILES_DIR`, or `DOTFILES_SOURCE`, then
`~/workstationkit`. There is no implicit `~/dotfiles` fallback.

The public `devxkit dotfiles` and `devxkit profile` names remain compatibility
groups. Their old scripts and Make targets are a separate backend validation:
the current WorkstationKit checkout intentionally fails that validation with
Nix/Home Manager guidance before any retired mutation flow runs. An explicit
legacy override preserves old behavior only when the required backend exists.

## Configuration ownership

DevXKit retains the historical DIL compatibility contract. It is frozen and
not required for ordinary work. The user owns any retained `~/.codex/dil.config.toml`.
DevXKit does not materialize it. The [current operating workflow](runbooks/operational-flow.md)
uses the authorized native agent CLI and project contracts.

## Herdr Engineering Cockpit

WorkstationKit owns the personal App profile, including layouts, Health, mod
selection and configuration, Windows paths, installation and recovery. Herdr
App, Core and upstream mods supply native features. DevXKit owns the portable
[native launch and observation commands](herdr-native-observation.md),
[CI observation](ci-observability.md), [delivery evidence](hosted-gates.md)
and packaged operational skills. The existing plugin source under
`integrations/herdr/jesuserro-cockpit/` and its read-only readiness checks
belong to the legacy TUI integration. Herdr owns its generated
`herdr-agent-state` files and integration hooks. Keep generated Herdr state
on the host.

Capacity is the task launch layout for the personal opt-in. The other views
are optional. Verify the dedicated task tab, the worker's exact Git identity
and genuine native agent status before edits. Record missing placement or
status as HOLD and obtain explicit operator approval for a headless fallback.

Views can display existing CI receipts and delivery evidence through the
read-only commands. Reuse those results when switching views or refreshing
the display. Run the full local gate once for the exact revision under
validation and let the ordinary PR trigger hosted CI. Verify required hosted
checks at the PR head and the sentinel at the merged SHA as described in the
[final gate](runbooks/final-gate.md).

## Project-local state

Project-local state belongs to the consumer repository: `.project.toml`,
`.agents/skills/`, `.agent-runs/`, `.serena/`, `.gitnexus/`, and generated
context output. DevXKit provides contracts and templates but does not silently
materialize workstation configuration.

Code-intelligence tools follow the same split. WorkstationKit owns
installation, pins, launchers and MCP client configuration for GitNexus,
Serena, Context7, `rg` and ast-grep. DevXKit owns portable policy, docs,
skills, the capability catalog and read-only status such as
`devxkit gitnexus status` and `devxkit serena status`. Declared catalog
intent, native client discovery and observed tool calls are separate
evidence. See [operational flow](runbooks/operational-flow.md#code-intelligence).

Reusable `devxkit-*` skill sources are package-owned under
`src/devxkit/assets/skills/devxkit/`. `devxkit skills install` copies them to the standard
user catalog only when explicitly invoked, while `devxkit skills export PATH`
supports configuration-manager materialization. The generated manifest scopes
updates and retirement cleanup to DevXKit-managed skills; unrelated and locally
modified entries are left untouched and diagnosed. These commands never read a
workstation skill copy or install editor, shell, credential, or other personal
configuration.

In the DevXKit repository itself, `.serena/project.yml` is versioned as the
portable Python workspace contract. `.serena/project.local.yml` and Serena's
cache remain local and ignored.

## Cross-project operations (Roadmap v0.9.6–v0.9.10)

Operations that act on more than one repository or observe agent processes
are product behavior and move to DevXKit: `devxkit gitnexus status --all`,
`devxkit gitnexus refresh --all | --repo NAME`, per-index busy evidence, and
`devxkit agent status` / `devxkit agent tail`. They never install, authenticate,
activate a profile, terminate a process or start a daemon. WorkstationKit keeps
the installation of the `gitnexus` binary, Node runtime, Home Manager
wrappers and any `~/.config/devxkit/repos.toml` it chooses to materialize.

The legacy `devxkit dotfiles` group still contains Chezmoi and mise paths
(`doctor` source alignment, `apply-scripts`, `windows-powershell`,
`mise-install`). They target the retired Dotfiles layout and are kept only
for CLI compatibility; redesign or removal stays deferred and requires a
separate decision. See the [compatibility guide](cutover-manifest.md) and
[reconciliation audit](workstationkit-reconciliation.md).
