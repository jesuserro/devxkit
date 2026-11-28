# Migrating from DevX to DevXKit 0.9.15

DevXKit 0.9.15 is the first public version at `jesuserro/devxkit`. This guide
is for consumers of earlier private DevX versions. New users should start
with the [README](../README.md). Migration is explicit; inspection does not
install tools, activate host configuration or change repository settings.

## One implementation

| Surface | Canonical v0.9.15 | Temporary bridge / disposition |
| --- | --- | --- |
| Distribution, wheel, version metadata | `devxkit`, `0.9.15` | No second `devx` distribution is built. |
| Python namespace | `devxkit` | No old module shim. Update imports before switching environments. |
| CLI | `devxkit` | `devx` points to the same `devxkit.main:app`; output identifies `devxkit`. |
| Product table | `[devxkit.agent]`, `[devxkit.skills]` | Read `[devx.*]` only if the entire canonical table is absent. Never merge authorities. |
| Workstation root | `WORKSTATIONKIT_ROOT`, default `~/workstationkit` | Then `DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT`, then applicable `DOTFILES_ROOT`, `DOTFILES_DIR`, or `DOTFILES_SOURCE`. Never defaults to the removed `~/dotfiles`. |
| Other public environment variables | `DEVXKIT_REPOS_FILE`, `DEVXKIT_WORKSPACE_DOGFOOD` | Old `DEVX_*` aliases are read only when the canonical variable is absent. |
| GitNexus inventory | `${XDG_CONFIG_HOME:-~/.config}/devxkit/repos.toml` | Read the old `devx/repos.toml` only if the new path is absent. No implicit copy, rewrite or index refresh. Explicit `--inventory` still wins. |
| Packaged assets and skills | `src/devxkit/assets/skills/devxkit/devxkit-*` | Seven known former product skill IDs resolve to their canonical skill when no exact old record exists. Custom IDs are unchanged. |
| Skill ownership manifest | `.devxkit-skills-manifest.json`, owner `devxkit` | Explicit install/export can consume `.devx-skills-manifest.json`, owner `devx`; digest-verified, unmodified old skills retire only on a conflict-free apply. Both manifests together are refused. |
| Make templates and includes | `mk/devxkit-project.mk`, `Makefile.devxkit.snippet`, `DEVXKIT`, `devxkit-doctor` | Update consumers; no old Make implementation is kept. |
| Generated slice/context data | Same directories, schemas and DIL markers | Existing data stays in place. Old skill requirements and context-pack headings remain readable. Review stored validation command strings before reuse. |

Canonical empty or malformed settings never cause a fallback to old values at
the same selection layer. Malformed canonical inventory fails closed. Reads
never migrate files. No reader renames the checkout, changes remotes or moves
user configuration. Internal helper variables now use the canonical prefix;
they are not a separate supported public configuration interface.

Before an explicitly approved data migration, preserve a local backup. For
inventory relocation, resolve each relative `path` against the resolved OLD file's
directory before moving the file; simply copying relative paths changes their
meaning. The read-only fallback deliberately preserves the original base.
Use `devxkit skills install --dry-run` or `skills export PATH --dry-run` before
an explicit apply. Resolve modified/unmanaged collisions manually. A conflict
blocks the entire planned apply. Skill tree replacement is atomic per tree,
not a multi-directory transaction; retain the backup for I/O-failure recovery.

The executable alias does **not** satisfy old wrappers that require the exact
`devx 0.9.10` version string. Do not install the new wheel under live old
Dotfiles delegators and assume they will continue working. Current
WorkstationKit does not provide the retired Chezmoi/mise/profile/update backend;
the retained command names fail closed instead of translating to invented
WorkstationKit operations.

Keep bridges until all identified consumers and user-level skill catalogs
have completed a verified cutover. Removing bridges requires a separate
compatibility decision; no removal or v0.9.16 work is scheduled here.
Earlier [release notes](../releases/README.md) retain historical DevX command
names. They describe private development, not current launchers or public tags.

## Consumer migration checklist

1. Inventory active imports, CLI wrappers, `.project.toml` tables, environment
   overrides, Make includes, configured inventory paths and managed skills in
   each consumer. Keep historical articles and archived evidence intact.
2. Prepare consumer changes in isolation and run consumer-native tests. Replace
   exact-version guards as well as executable names: the alias prints
   `devxkit 0.9.15`, not an old DevX version string.
3. Back up configuration and managed skills. Resolve inventory-relative paths
   against their old base before relocating the file. Preview skill migration
   and resolve every conflict before applying it.
4. During an explicitly approved maintenance window, switch the intended tool
   environment and dependent wrappers together. Avoid two distributions claiming
   the same executable. Use the reviewed DevXKit artifact or published tag;
   do not assume private tags exist in the public repository.
5. Verify version, project doctor, catalog, skills and consumer tests. Check
   GitNexus status using the intended inventory; path re-registration or index
   refresh is a separate explicit action. Retain backups until verification.

The public launch repository has a new Git history. Private issue numbers,
commit IDs and PRs do not map to this repository. Consumers that pin a source
revision must select a reviewed public revision or tag after publication.
No repository rename, remote rewrite or workstation activation is required
merely to read this guide.

For delegation of older workstation helpers, see the
[compatibility guide](cutover-manifest.md). Workstation configuration and
installation remain consumer-owned; see [ownership](ownership.md).
