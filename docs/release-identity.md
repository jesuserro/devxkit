# Release identity and GH007 recovery

`devxkit release plan` and `devxkit release create` verify the identity that
signs an annotated release tag before anything is pushed. An annotated tag
carries its own tagger, which is the effective Git committer identity at tag
creation, not the commit author. GitHub rejects a push that would publish a
private address (GH007), which leaves an unpublished local tag behind.

The exact-main, clean-tree and release-notes gates remain. This page adds the
tagger gate, live remote verification and the bound recovery of one rejected tag.

## Read-only preflight

Both commands inspect the tagger whenever a tag object would be created or
pushed. Nothing is written.

| Situation | What is inspected |
| --- | --- |
| No local tag | The effective tagger from `git var GIT_COMMITTER_IDENT` |
| Unpublished local tag at HEAD | The tagger stored in that tag object |

The address is compared with the authenticated GitHub account (`gh api user`):

- A GitHub noreply address of that account passes (`ID+login@users.noreply.github.com`
  with a known, equal ID, or the older `login@users.noreply.github.com`).
- Any other address, a noreply address of another account, or an account that
  cannot be verified holds the release.

Environment overrides such as `GIT_COMMITTER_EMAIL` take precedence over
configuration, so the preflight follows the effective value. The plan reports
only a verdict, a typed reason and the names of the influencing sources. It
never prints an address, a name or any subprocess output.

## Live state and binding

`HEAD` must equal the live `refs/heads/main` read from `origin` with
`git ls-remote`; the cached `origin/main` ref is never trusted. A failed,
missing or malformed answer blocks the release. `origin` must be a `github.com`
repository, and `gh repo view` must resolve it to the same `owner/repo`; every
`gh release` call is pinned to it with `--repo`.

The origin check uses the effective destinations, not the raw `remote.origin.url`:
`git remote get-url --all origin` (fetch) and `git remote get-url --push --all
origin` (push), which already apply `insteadOf`, `pushInsteadOf` and `pushurl`.
There must be exactly one of each and both must name the same `github.com`
repository; zero, several, or different repositories block the release, and the
check is repeated before every mutation.

The plan records the exact `HEAD`, the SHA-256 of the reviewed notes, the
inspected local tag object and the authorization. Before any mutation, and
again before the push and before the GitHub Release, `create` revalidates the
branch (`main`), a clean tree, `HEAD`, the live remote main, the notes digest,
the local tag object and the remote tag state. Any difference is
`HOLD [release_state_changed]` and nothing is modified.

The tag is pushed as the exact object, never as a name resolved later, as one
explicit refspec without force: `git -c remote.origin.mirror=false push
--no-follow-tags origin <object>:refs/tags/vX.Y.Z`. Mirror, follow-tags and
configured push refs cannot add other refs. After the push, and on a resume, the
remote tag object itself must equal that object and peel to the reviewed `HEAD`.
`ls-remote` rows that are malformed, duplicated or not requested fail closed. After creating a
tag, the command reads it back and requires an annotated tag at the exact
`HEAD` whose tagger is the authenticated account's noreply address. That check
runs with or without `--tagger-noreply`.

## Authorization

| Flag | Meaning |
| --- | --- |
| `--yes` | Human approval to publish. Unchanged; agents must not pass it on their own. |
| `--tagger-noreply` | Sign the tag with the authenticated account's `ID+login` noreply address. It is passed to the single `git tag` command through its environment. No Git configuration is modified. It needs a verified account with a positive ID. |
| `--recover-rejected-tag OBJECT` | Authorize replacing exactly one inspected unpublished local tag, named by its full object name. |

A modern `ID+login` address passes only when the account ID is known and equal;
an unknown ID never validates an arbitrary one.

A release is autonomous only when the operator or Director assignment explicitly
names these flags, and for `--recover-rejected-tag` the inspected object, for
one repository and version. Without that, each release keeps its human
approval, and a rejected tag is reported with the proposed command instead of
being replaced.

## Recovery of a rejected local tag

When a local annotated tag points at the exact HEAD, is absent from the remote
and its tagger is a real non-noreply address (`tagger_email_is_not_github_noreply`),
the plan reports `REJECTED_LOCAL_TAG` and names its object. Inspect that object
(`git cat-file -p <object>`), then authorize that exact object:

1. `create` deletes the local tag only if it still is the authorized object
   (`git update-ref -d refs/tags/vX.Y.Z <object>`). A different object, in the
   plan or at execution, is refused and nothing else runs.
2. It creates the annotated tag again and verifies it as described above.
3. It pushes that created object without force and creates the GitHub Release.

A tag whose tagger belongs to another account, or whose account cannot be
verified, is never replaceable by this command. A tag on the remote is never
deleted or rewritten.

A GH007 rejection stops with `HOLD [gh007_push_rejected]`, names the attempted
object and leaves it in place. There is no automatic retry: the rejected push
used an object whose tagger was already verified, so replacing it would not
change the outcome. After inspecting the cause, run `release plan` again.

A rerun after any stop is safe. A published tag without a release resumes with
the GitHub Release only, and a finished release performs no operations.

## Procedure

```bash
devxkit release plan --version X.Y.Z
devxkit release create --version X.Y.Z --dry-run --tagger-noreply
# Only for a reported REJECTED_LOCAL_TAG, after inspecting its object:
devxkit release create --version X.Y.Z --dry-run --tagger-noreply --recover-rejected-tag OBJECT
# Human approval, or an assignment that names these flags and object:
devxkit release create --version X.Y.Z --yes --tagger-noreply --recover-rejected-tag OBJECT
```

Before approving, confirm in the plan: `origin/main (live)` equals `HEAD`,
`Main synchronized: YES`, `Release notes present: YES`, `Can create: YES`, and
for a recovery that the first planned operation is the compare-and-swap
deletion of the inspected object.

Afterwards verify the published result:

```bash
git ls-remote --tags origin refs/tags/vX.Y.Z
git for-each-ref --format='%(taggeremail)' refs/tags/vX.Y.Z
gh release view vX.Y.Z
```

The tagger must be the account's noreply address.

## Typed stops

`create` prints `HOLD [<code>]: ...` on stderr and exits 1. Messages never
contain an address, a credential or raw subprocess output.

| Code | Meaning |
| --- | --- |
| `release_state_changed` | Live state differs from the reviewed plan; nothing was modified |
| `gh007_push_rejected` | GitHub rejected the push; the attempted object was left in place |
| `local_tag_changed` | The authorized tag object changed; the deletion was refused |
| `tag_creation_failed` | The tag was not created, is not at HEAD, or lacks the account's noreply tagger |
| `tag_push_failed` | The push failed for a reason other than GH007 |
| `release_create_failed` | The tag is published; rerun to create the GitHub Release |

## Limits

- A remote can change between the last live check and the next command. That
  window cannot be removed without rewriting remote state. Git refuses a
  non-force push over an existing tag. `gh release create --verify-tag` checks
  only that the tag exists, not what it points to, so the target is bound by the
  live revalidation alone. Nothing here forces or rewrites a remote ref.
- The account's email privacy setting and its push permission cannot be read.
  The preflight proves only that the tag object carries the account's noreply
  address.
- A lightweight local tag has no tagger and is pushed as it is.
- Configuration and account remedies belong to the operator. Use
  `devxkit delivery preflight` for broader identity evidence.
