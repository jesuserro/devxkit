# HANDOFF — devxkit agent slice (compact)

version: 1.0
agent: any
mode: BUILD
purpose: devxkit agent slice issue / prepare / validate

Use this template with `devxkit agent slice issue --handoff <path>`. It matches the compact parser shipped by DevXKit.

Copy, fill placeholders, and keep one delimiter per section. Canonical markers are shown below (`[TECHNICAL BRIEF]`, …). Also accepted (same titles only): case-insensitive brackets (`[technical brief]`) and Markdown headings levels 2–6 (`## TECHNICAL BRIEF`, `### technical brief`). Do not mix two delimiters for the same section. Do not use fuzzy aliases (`## Brief`).

---

Title: [Short issue title — or pass --title on CLI]

[TECHNICAL BRIEF]

[What problem this slice solves and the expected outcome. One or two paragraphs.]

Required skills:
- devxkit-agent-flow
- devxkit-safe-stash

Optional: declare slice-specific skills here. Omit the whole block when no skills apply.

Rules for the block:

- Title line must be exactly `Required skills:` (case-sensitive, trailing colon).
- One skill id per line, prefixed with `- ` (hyphen + space).
- Use kebab-case ids that resolve via `devxkit skills list`.
- Do not wrap ids in backticks in this block.

[DIRECTOR CONTRACT]

[Scope boundaries for the director/human: what is in, what is explicitly out.]

[IMPLEMENTER HANDOFF]

## Base branch

main

## Required work

- [Concrete tasks for the implementer agent]

## References

- README.md
- docs/ownership.md

[ACCEPTANCE CRITERIA]

- [ ] [Verifiable criterion 1]
- [ ] [Verifiable criterion 2]
- [ ] `devxkit agent validate <issue>` passes on the feature branch

[STOP CONDITIONS]

- Stop if [condition that blocks safe progress]

---

## Required skills merge (reference)

When this handoff is used with devxkit agent, effective skills are merged in order:

1. `[devxkit.skills].enabled` from `.project.toml` (project defaults)
2. `Required skills:` block in this handoff (or issue body)
3. `--skills` on `devxkit agent slice issue` / `slice prepare` (CLI)

Duplicates are removed; first occurrence wins. Unknown ids fail at issue/prepare time.

The effective list is persisted in `.agent-runs/<issue>/metadata.toml`, rendered in `karpathy/context-pack.md`, and checked by `devxkit agent validate`.

Commands:

    devxkit agent slice issue --handoff handoff.md --skills devxkit-pr-reporting
    devxkit agent slice prepare <issue>
    devxkit agent validate <issue>
    devxkit skills show devxkit-agent-flow

See also: `devxkit skills show devxkit-agent-flow`
