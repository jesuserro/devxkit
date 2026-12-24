---
name: devxkit-release
description: Plan and publish reviewed releases through the governed devxkit git + gh workflow.
scope: global
devxkit_commands:
  - devxkit release plan
  - devxkit release create
---

# devxkit release

## When to use

- A release commit has been prepared, reviewed, and merged to `main`
- Version source, `CHANGELOG.md`, and `releases/vX.Y.Z.md` are already committed
- A human wants a read-only readiness plan or explicitly authorizes publication

GitHub MCP is not the release publisher. `devxkit release` governs the bounded
`git + gh` publication sequence.

## Human workflow

1. Prepare source/version changes.
2. Prepare `releases/vX.Y.Z.md` and `CHANGELOG.md`.
3. Review and merge the final preparation commit to `main`.
4. Update local `main` so `HEAD == origin/main` and keep the tree clean.
5. Run `devxkit release plan --version X.Y.Z`.
6. Review blockers, warnings, tag state, tagger identity, notes, and planned
   operations.
7. Run `devxkit release create --version X.Y.Z --dry-run`.
8. Obtain explicit human approval for real publication, unless the operator or
   Director assignment names the authorization flags for this repository and
   version.
9. Run `devxkit release create --version X.Y.Z --yes`.
10. Verify with `gh release view vX.Y.Z` and confirm the tag's tagger is the
    account's noreply address.
11. Perform branch cleanup separately after release verification.

## Safety contract

- `plan` and `create --dry-run` are read-only.
- Real publication requires `--yes`; agents must not pass it autonomously.
- Publication is allowed only from clean, synchronized `main` with reviewed notes.
- The mutator creates an annotated tag, pushes only that exact tag object as one
  explicit refspec, then uses `gh release create --verify-tag`, which checks only
  that the tag exists. Origin must have exactly one effective fetch and push URL
  for the same github.com repository.
- Existing tags at another commit block publication; tags are never forced or
  deleted automatically.
- If the remote tag is already at the expected HEAD and the GitHub Release is
  missing, rerun safely: only the GitHub Release is created.
- The command does not edit or commit version files, release notes, or changelog.

## Tagger identity

An annotated tag carries its own tagger. GitHub rejects a push that would
publish a private address (GH007), so the plan verifies the tagger against the
authenticated GitHub account and reports a typed verdict without printing any
address.

- A tagger that is not the account's noreply address holds the release.
- `--tagger-noreply` signs the tag with the account's noreply address for that
  one command. Git configuration is not modified. The created tag is verified
  with or without it.
- `HEAD` must equal the live remote main, and `create` revalidates live state
  against the reviewed plan before each mutation. The tag is pushed as the exact
  created object, never forced.
- `REJECTED_LOCAL_TAG` means a local tag at HEAD is absent from the remote and
  has a non-noreply tagger. `--recover-rejected-tag OBJECT` authorizes replacing
  only that inspected object, by compare-and-swap, once. Another account's tag
  or an unverifiable account is never replaceable. A tag on the remote is never
  deleted or rewritten. A GH007 rejection stops with a HOLD; it is not retried.
- A `HOLD [<code>]` message is a typed stop. Report it; do not work around it.

## Commands

```bash
devxkit release plan --version 0.3.0
devxkit release create --version 0.3.0 --dry-run
# Human-only after explicit approval:
devxkit release create --version 0.3.0 --yes
# Only when the assignment names these flags and the inspected object:
devxkit release create --version 0.3.0 --yes --tagger-noreply --recover-rejected-tag OBJECT
gh release view v0.3.0
```

## Locked runtime installation (informational)

This section documents how a human consumer can install a released version
pinned to the repository lockfile. It is guidance only: it adds no agent
authorization, and agents must not install or reconfigure global runtime as
part of the release flow. `plan` and `create` remain the only release
commands and their boundaries are unchanged.

From the released source checkout (the exact tag), export the locked runtime
constraints and install the tool against them:

```bash
# From the released tag checkout; read-only, no dev groups, no project wheel:
uv export --locked --no-dev --no-emit-project --no-hashes -o constraints.txt
uv tool install --constraints constraints.txt .
```

- `--locked` guarantees the export matches `uv.lock` exactly (it fails rather
  than resolving anew).
- `--no-dev --no-emit-project` yields runtime-only dependencies; the package is built from the verified released source checkout.
- `--constraints` pins every transitive dependency to the tested versions
  without adding them as requirements.
- Verification stays human-owned: `devxkit --version`, a read-only
  `devxkit project doctor`, and the consumer's own validation. Uninstall or
  upgrade decisions belong to the consumer, not to the release publisher.

## Stop conditions

- Stop on any blocker, tag conflict or typed HOLD.
- Do not bypass the `main`, clean-tree, origin parity, or reviewed-notes guards.
- Do not use GitHub MCP, force-push, delete or rewrite a published tag, or
  create follow-up commits after tagging. The only deletion is the authorized
  compare-and-swap replacement of one unpublished rejected local tag.

## Verify a public promotion

For a deployment promotion authorized by the project, use the provider's
native promotion command, such as Vercel's. After it reports success, run the
bounded public identity and checksum procedure in the
[final gate runbook](https://github.com/jesuserro/devxkit/blob/main/docs/runbooks/final-gate.md#public-promotion-verification).
An HTTP 200 can still serve the old artifact. Once the canonical identity
matches, verify exact public key-route checksums and run one targeted browser
check, waiting for the expected loaded DOM. Use public read-only probes and
the project's existing test-analytics suppression. A failed budget is HOLD.
Keep the provider success evidence and the observed identities for review,
and issue no repeat promotion based on propagation delay.
