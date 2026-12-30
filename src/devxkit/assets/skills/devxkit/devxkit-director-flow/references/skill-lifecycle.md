# Creating, reviewing and distributing a skill

No external skill-creator tool is required.

## Create
1. One directory `<skill-id>/` (kebab-case) with `SKILL.md`; optional
   `references/` for on-demand detail. Frontmatter: `name` equal to the
   directory, one-line `description` saying when to use it.
2. Keep `SKILL.md` compact and procedural; push examples and checklists into
   `references/`. Reuse existing skills by name instead of copying them.
3. Portable and private-safe: no personal identifiers, absolute home paths,
   tokens, or consumer-specific rules.

## Review
- Does every claim map to a verified command or doc? Unknown stays unknown.
- Does it add authority the repo or user did not grant? Remove it.
- Do tests cover frontmatter, required sections, references and distribution?
- Follow the repository's validation policy and run a clean-HOME install/export smoke.

## Distribute
- Source of truth: the packaged tree under `src/devxkit/assets/skills/devxkit/`.
- `devxkit skills install --dry-run`, then `devxkit skills install --target PATH`
  or `devxkit skills export PATH` (flat `<skill-id>/SKILL.md`, content-hash
  manifest, conflicts reported, never overwritten).
- Install only when requested.

## Claude Code user catalog
Claude Code reads its native user catalog at `~/.claude/skills`. After the
normal `devxkit skills install` into the default `~/.agents/skills` catalog,
reconcile that Claude catalog from the same packaged source:

```bash
devxkit skills install --target ~/.claude/skills --dry-run
devxkit skills install --target ~/.claude/skills
```

Dry-run first. If the preview reports conflicts, refuse apply and resolve the
locally modified or unmanaged entries. A conflict-free repeat is idempotent
(`unchanged`). The shared `~/.agents/skills` catalog alone was insufficient
for native discovery in tested Claude Code 2.1.358. After install, verify in
Claude Code itself with `/skills`; `devxkit skills show` is not proof the
harness loaded the copy. Dogfood `/skills` listed all nine packaged DXK skills
after this reconciliation. Keep packaged DXK assets as the single source.

## Discovery: native vs ChatGPT project instructions
- **Native discovery** (Codex, Claude Code, OpenCode): the harness reads its own
  skill catalog. Installing/exporting is not proof it loaded the skill; verify
  in the actual harness.
- **ChatGPT as Director** does not read a local skill catalog. Put a short
  pointer in the ChatGPT project instructions: "At task start run
  `devxkit skills show devxkit-director-flow` (and the references you need)
  through the authorized CLI and follow it." Do not paste the whole skill; the
  packaged version stays the single source.
