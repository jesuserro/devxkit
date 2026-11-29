# Operational dashboard (`devxkit dashboard build`)

A CLI-first, **read-only** renderer over the typed ecosystem snapshot
([ecosystem](ecosystem.md)). It answers "what did my projects, CI, agents,
quota, tooling and events look like at collection time" with one private
standalone HTML file — no web server, no framework, no new data source, no
daemon and no browser opened automatically.

```bash
devxkit dashboard build [--output PATH] [--inventory PATH] [--repo NAME]...
                        [--network] [--quota] [--timeout S] [--evidence-dir DIR]
                        [--ledger-dir DIR] [--route-state-dir DIR]
```

The dashboard consumes exactly one input: the #23 snapshot
(`ecosystem.snapshot.build_snapshot`). There is no dashboard-side collector,
registry, scan or cache. Collection is offline by default; `--network` and
`--quota` are the same explicit opt-ins as `ecosystem status`, and
`--include-paths` is deliberately **not offered**: local paths are never
collected for the page.

Exit codes: `0` complete, `2` inventory or output error (nothing written),
`3` the page was written but at least one source reported an error — the page
labels those sources explicitly instead of hiding them.

## Output contract

- **Owner-only.** The file is created with mode `0o600` through a fresh
  temporary file in the destination directory and moved into place with one
  atomic rename. The default target is
  `${XDG_STATE_HOME:-~/.local/state}/devxkit/dashboard.html`; pass
  `--output PATH` for an explicit location.
- **Fail-closed targets.** A symlink at the target, a symlinked directory
  component on the way, or an existing non-regular file (directory, device)
  is refused with exit 2; nothing is written through them. An existing
  regular file is replaced atomically.
- **Self-contained page.** Inline CSS and one inline script only: no external
  font, CDN, image, stylesheet, script, link or tracking reference, and the
  page issues no network requests of any kind.
- **Static by construction.** The page embeds `generated_at`, the generator
  and a refresh command hint (with network/quota flags). The CLI prints the
  exact repeatable command with the original inventory, scope, output and options;
  paths are not embedded in the HTML. The page states that
  it is a point-in-time observation and never refreshes itself.

## What the page shows

| Section | Content | Kept distinct from |
|---------|---------|-------------------|
| Snapshot | `generated_at`, repository count, collection options, per-source coverage chips, completeness, refresh command | nothing else runs at view time |
| Repositories | project/doctor, version, git, local CI, hosted CI, task waves, ownership, agent presence, delivery, toolchain, events, knowledge | host facts below |
| Host | agent process presence, quota windows, CLI/MCP/skill capabilities | repository task ownership |

Facts the page deliberately separates:

- **Declared vs observed vs installed.** The declared manifest version
  (`pyproject.toml` > `package.json` > `VERSION`), independently observed
  version-shaped local tags at HEAD (`head_tags`), the nearest reachable
  version tag labelled historical once HEAD moved past it
  (`nearest_reachable`), and the installed version (scope: the devxkit
  environment only) are separate facts. A declared/tag mismatch is shown
  with an explicit `declared != head tag` chip instead of preferring either
  side. A local tag is never presented as a remote release: with `--network`
  the remote-verified release state comes from the existing `delivery` source,
  not from tag inference. The row labels remote state (`published`, `missing`,
  `not applicable`, `unknown`, or `error`) separately from whether the native
  release plan is ready to create a release; an already-published release is
  not shown as another creation opportunity.
- **Local vs hosted CI.** Exact local evidence (verified by the event source's
  strict verifier) and GitHub check-runs for the same HEAD are separate rows;
  neither fills the other, and a stale local PASS is labelled historical,
  never current.
- **Ownership vs presence.** The explicit worktree reservation (worker,
  provider, model, task, owner-process verdict, HEAD drift) is separate from
  host process presence, which is labelled "presence only; not busy/idle, not
  quota, not ownership". A missing reservation is shown with the note that it
  does not prove no writer exists.
- **Task waves.** Waves come from the native classifier via the snapshot;
  an incomplete graph never reports ready work and the withheld count is shown
  as `unverified ready`.
- **Quota.** Provider windows with percent remaining, reset time and
  freshness; `unknown`/`stale`/`error` states are carried through and never
  read as availability.

Every source status word (`ok`/`unknown`/`stale`/`error`/`skipped`) appears
as text, not just a color.

## Privacy and safety

- The page is built only from the snapshot's allowlisted, scrubbed fields; the
  renderer HTML-escapes every value again rather than trusting the caller.
- No local paths, inventory paths, process ids, credentials, raw logs, CI step
  commands or secret-like values are collected for the page (the snapshot's
  scrubber runs with `include_paths=False`).
- Treat the file as private: it is owner-only on disk, and repository or
  worker names it contains are whatever your inventory declared.

## Limits

- A static snapshot, not live monitoring: freshness is `generated_at` and the
  per-source `collected_at` at collection time; nothing is re-checked when the
  page is opened.
- Everything in [ecosystem limits](ecosystem.md#limits) applies unchanged:
  sync/tag facts are as fresh as local refs, local PASS is not a hosted check,
  quota facts are never availability, and event counts are historical.
- Structural verification (one `h1`, labelled sections, no external
  references, escaped fields) is pinned by `tests/test_dashboard.py`; the real
  generated page against an explicit inventory is dogfood evidence, kept out
  of the repository.
