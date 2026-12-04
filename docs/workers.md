# Distributed workers (`devxkit workers`)

`devxkit workers` answers one question with evidence over an **explicit
allowlist of declared profiles**: *what is the exact state of another
declared checkout — this machine or one SSH host alias — and, when explicitly
confirmed, does the exact-revision CI contract pass there?* It launches no
agent, starts no daemon, opens no listener, discovers nothing, distributes
no secrets and never runs an arbitrary remote shell.

Task authority stays with GitHub issues; worktree ownership stays with
[`devxkit route`](routing.md) on the host that owns the checkout; the event
ledger ([events](events.md)) stays the evidence ledger. `devxkit workers`
is strictly **non-owning**: no command here claims, transfers or takes over
a reservation, and no takeover can happen through it.

## Declared profiles (`[devxkit.workers]`)

Nothing exists unless it is declared in `.project.toml` (or a file passed
with `--profiles`). A missing table is a refusal, and there are no defaults.

```toml
[devxkit.workers]
schema_version = 1

[[devxkit.workers.profiles]]
name = "lab-a"                  # bounded lower-case identifier
transport = "ssh"               # local | ssh
host = "lab-a"                  # explicit SSH alias from your ~/.ssh/config
path = "/srv/checkouts/devxkit" # the exact checkout root on that host
repo = "owner/repo"             # exact GitHub identity the host's origin must match

[[devxkit.workers.profiles]]
name = "second-local"
transport = "local"
path = "/home/user/devxkit-wt-other"
repo = "owner/repo"
```

`repo` is mandatory and is the **only** identity source: the execution host's
own `origin` is normalized to a canonical lower-case GitHub `owner/repo`
(plain `https://github.com/…`, `git@github.com:…` or `ssh://git@github.com/…`
forms only; a URL with embedded credentials, another host, a missing origin
or a truncated answer is *unverified*, fail closed) and compared with it.
The caller's current directory is never an identity source, and the raw origin
URL is never reported.

Validation is deliberately stricter than a path parser: `host` must be a
bare alias (`[A-Za-z0-9._-]`) — `user@host`, ports, slashes, spaces and
option syntax are refused, so a profile can never smuggle SSH connection
details or options into the transport. `path` must be an absolute POSIX
path whose segments contain only `[A-Za-z0-9._-]` — no spaces, no shell
metacharacters — and are never exactly `.` or `..` (dot-leading *directories*
such as `/home/u/.agent-runs/repo` are fine; only the traversal segments are
refused). A declared path is injection-proof *by construction*: it cannot
quote, pipe, comment or escape the fixed command templates it is
interpolated into, and the same check is re-run defensively at
template-build time. At most 16 profiles; unknown keys, duplicates, symlinks
and files over 64 KiB are refused. A malformed `[devxkit]` table or a
non-integer `schema_version` (a boolean is not `1`) is a typed refusal, never a
traceback.

## Transports

- **`local`** runs native argv subprocesses directly in the declared
  checkout on this machine. No shell, no `cd`, no SSH.
- **`ssh`** uses the existing system `ssh` client against the declared
  alias only, always forced noninteractive:
  `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10
  -o ForwardAgent=no -o ForwardX11=no -o ClearAllForwardings=yes
  -o PermitLocalCommand=no -- <alias> <fixed command>`. `BatchMode` means a
  password prompt can never appear — an unauthenticated host fails;
  `StrictHostKeyChecking=yes` is strict noninteractive host-key checking; the
  forwarding options are forced on the command line (which wins over any
  `~/.ssh/config` value), so a configured agent/X11/port forward or
  `LocalCommand` can never ride along; the alias is a single argv element;
  no `-o`, port or command is ever accepted from the caller. No credential
  is distributed to the remote host.

Every transport call is bounded: a hard timeout that terminates the whole
process group (SIGTERM, then SIGKILL) and is enforced **as declared** — the
status probe set shares one overall budget, `run` bounds the CI command by
`--timeout` and its pre/post verification probes by `min(--timeout, 30 s)`
each; nothing is silently extended. A 256 KiB output cap fails closed — a
probe whose stream exceeds the cap is *unverifiable*, never a silently
partial parse. The child environment drops credential-looking variable names
and conventional credential-bearing connection-string names (same rule as the
CI runner: `DATABASE_URL`, `*_DSN`, `*_DB_URL`, `*_DATABASE_URL`,
`*_CONNECTION_STRING` and the documented provider connection variables;
name-based defense-in-depth, no completeness claim, values never inspected or
printed) **and every** `GIT_*` variable (`GIT_DIR`,
`GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, object/alternate/namespace
and config overrides), so an inherited override can never redirect a probe or
the CI run to another repository; no credential is read, forwarded or
printed. An ssh exit 255, a connection failure or a timeout is
classified as **transport failure**, which proves nothing either way.

## Commands

| Command | Effect |
|---------|--------|
| `devxkit workers plan [--profiles PATH] [--json]` | Read-only listing of declared profiles and the exact fixed commands each may use. Refuses (exit 1) when nothing is declared. |
| `devxkit workers status --profile NAME [--expected-head SHA] [--timeout S] [--json]` | Read-only probe: transport health plus exact checkout identity. |
| `devxkit workers run --profile NAME --expected-head SHA [--confirm] [--timeout S] [--json]` | Dry run by default; with `--confirm`, execute the fixed exact-revision CI contract. |
| `devxkit workers evidence --profile NAME [--run-id ID] [--json]` | Read-only retrieval of the target's latest local CI evidence (log digests only). |

Exit codes: `0` verified ok (for `run`: a fully validated CI PASS receipt at
the expected HEAD), `1` explicit refusal or verified non-PASS, `3`
**unknown** — transport error, timeout, or an unparseable/unverifiable
answer; nothing is claimed, `2` usage error.

## The closed probe set (`status`)

`status` sends exactly seven fixed git commands — root, common dir, HEAD,
tree, branch, status, origin — over the profile's transport; the only
interpolated part is the already-validated path. Nothing is enumerated,
scanned or fingerprinted beyond the declared checkout. The payload keeps
verdicts distinct:

- `probe.verdict`: `reachable` | `transport_error` | `timeout` |
  `start_error` — transport reachability is not process evidence, quota
  health or task PASS.
- `checkout.verdict`: `verified` only when git root **equals** the declared
  path, the common dir is an absolute path, HEAD and tree are exact ids, the
  status stream was fully read **and** parsed as exact porcelain lines, and
  the host's normalized `origin` equals the declared `repo`. A truncated or
  malformed answer for *any* field is `unreadable`; a root, repo or
  `--expected-head` difference is `mismatch`.
- Recorded identity: root, common dir, HEAD, tree, branch/detached, dirty
  count, normalized `origin_repo` and `repo_matches`. Raw dirty file names and
  origin URLs (which may embed credentials) are never reported.

## Execution (`run`): one fixed command, explicit confirmation

Parallel local CI receipts are not accepted as evidence of the fixed sequential
worker command. Distributed parallel execution is outside this contract.

`run` never accepts a command. The only executable worker command is the
existing exact-revision CI contract:

```bash
# ssh transport (remote string, fixed template):
cd /srv/checkouts/devxkit && devxkit ci run --expected-head <full-sha> --json
# local transport (argv, no shell, cwd = declared path):
devxkit ci run --expected-head <full-sha> --json
```

Sequence, always:

1. **Verify first, read-only.** The probe must be `reachable` and the
   checkout `verified` (including the declared `repo` identity) on the exact
   `--expected-head` (full SHA required) with a clean tree. A transport that
   cannot answer is exit 3 (unknown); a mismatched or dirty checkout is exit 1
   with nothing executed.
2. **Ownership check, read-only.** A fixed `devxkit route status --json` on the
   target (`cd <path> && …` over ssh) must report a matching worktree, a
   readable reservation state, **no agent process working in the checkout**, and
   either no reservation or one whose owner process is proven `gone`. An
   active owner or process is a refusal (exit 1); an unreadable, unparseable
   or unproven state is *unknown* (exit 3). Neither is treated as safe. A
   stale record with a gone owner is reported (`reservation: stale_owner_gone`)
   and never taken over.
3. **Dry run by default.** Without `--confirm`, the payload shows the exact
   fixed command (`would_execute`) and executes nothing.
4. **`--confirm` executes exactly that command.** The only writes it can
   cause are the target's own private CI evidence directory
   (`devxkit ci run` refuses dirty trees, detects drift and stops at first
   failure); nothing else on the target is written, and the worktree itself
   is never modified by `workers`.

The result keeps a transport answer strictly separate from a CI verdict:

| Answer | Outcome | Exit |
|--------|---------|------|
| transport start failure (nothing launched) | `start_error`, `executed: false` | 3 |
| ssh 255 / timeout / disconnect **after** launch | `transport_error` / `timeout`, `executed: null`, `execution_outcome: unknown` | 3 |
| command ran, output not JSON (or capped), or receipt missing/malformed fields, wrong kind/schema/worktree/head, an unrecognized `mode`, or a **selective** receipt (`mode: "selective"`) | `unknown` | 3 |
| CI `refused` receipt | `refused` | 1 |
| well-formed CI `fail`/`timeout`/`drift`, a step that is not PASS with exit 0 (including `skipped`), or a contradicting final head/tree | `failed` | 1 |
| fully validated PASS receipt, but the post-run checkout is unreadable | `unknown` | 3 |
| fully validated PASS receipt, but HEAD/tree moved or the tree is dirty afterwards | `post_run_drift` | 1 |
| fully validated PASS receipt **and** a verified clean unchanged checkout | `pass`, `basis: validated_ci_receipt` | 0 |

`pass` requires **all** of: `schema_version == 1` (an integer, not a
boolean), `kind == local_ci_run`, a full-gate `mode` — a legacy receipt
without `mode` is a full run by construction, an unrecognized `mode` is
`unknown`, and `mode: "selective"` (a subset run) is always `unknown`
(`ci_selective_receipt_is_not_full_gate`) and can never be reported as PASS —
`state == complete`, a bounded run id,
`worktree` equal to the declared path, `expected_head == head == final_head`
equal to the requested full SHA, `tree == final_tree` equal to the
independently probed tree, a 64-hex `config_sha256`, a nonempty ordered step
list (`1..n`, at most 64; `skipped` is a well-formed status that still fails
the every-step-PASS rule) in which every step is `pass` with integer exit 0
and a digest-only log entry, an untruncated transport answer with exit 0, and
a verified clean post-run checkout at the same HEAD and tree. A receipt that
only says `state=complete, result=pass, final_head=…` (the reproduced false
PASS) is `unknown`. The reported `ci` view is a **whitelist** of those typed
fields — never raw logs, step command text, arbitrary receipt keys or an
unsafe `evidence_dir`.

A transport exit of 0 is **never** treated as validation PASS (the payload
says so in `note`).

## Evidence retrieval (`evidence`)

`evidence` first requires the same verified probe (so an unverified checkout
or repo identity is a refusal), then reuses the target's own
`devxkit ci status --json` (plus an allowlist-shaped `--run-id`). The receipt
is validated by the **same strict rules** as `run`, against the probed HEAD
and tree, plus `matches_current_head`, `current_head`, `current_dirty == false`
and, when requested, the exact run id. The output is the sanitized whitelist
with log digests only; raw logs and arbitrary paths never leave the target.
Exit 0 only when evidence was found **and** is a validated PASS at the
current checkout; a found-but-failing or stale run exits 1; a transport
failure or malformed/unverifiable answer exits 3.

## One writer, no takeover (cooperative)

`workers` observes; it never governs. No command here writes a `route`
reservation, claims, hands off or releases one, signals a process, or decides
that a previous writer is gone — handoff authority stays with `route handoff`
and its proven-stop verdict on the owning host. Running `workers run` against
a checkout does not make you its writer.

The ownership check before `run --confirm` is a **cooperative guard, not a
lock**: it reads the target's own `devxkit route status` (reservation record
plus process evidence for agent processes whose cwd is the checkout) and fails
closed when that is active or unproven. Residual races remain and are not
hidden: a writer (or a human) that starts, or a reservation claimed, after
the check and before/while `devxkit ci run` executes is not prevented — the
CI contract's own drift detection (HEAD/tree/config/status re-checks around
every step) and the post-run verification are what turn such interference
into `failed`/`post_run_drift`/`unknown`, never PASS. Processes that are not
recognized agents are invisible to the check.

## What is deliberately absent

No host discovery, port scan or fingerprinting; no daemon, watcher or
automatic launch; no internet-facing listener (ssh is client-only); no
remote secret or credential distribution; no arbitrary remote shell or
`--command` option; no model calls (nothing here invokes an agent CLI);
no writes outside the declared checkout's own CI evidence directory.

## Limits

- **Real second-host execution is unverified on this workstation.** The
  current WSL environment has an OpenSSH client but no configured SSH
  host aliases (`~/.ssh/config` absent) and an inactive/absent `ssh.service`;
  the suite therefore verifies the SSH transport through a fake `ssh`
  executable that asserts the forced options and answers the fixed
  templates, plus a *real* local same-contract `devxkit ci` execution in a
  disposable Git fixture. Live two-host behavior stays unverified until an
  explicitly authorized host alias is provided; this is a limitation, not
  production readiness.
- The fake-ssh tests configure no SSH server, touch no `~/.ssh` state and
  contact no network.
- A remote checkout's identity is verified as *git root == declared path*
  plus exact HEAD/tree and the normalized origin equal to the declared `repo`;
  it is not a cryptographic proof that both checkouts share history (a
  symlinked declared path differs from git's resolved root and is refused).
- **Unknown remote execution outcome.** After `run --confirm` launches over
  ssh, a timeout or disconnect cannot tell whether the remote CI never
  started, is still running or finished; OpenSSH cannot promise a remote kill
  after a disconnect, and locally the timeout terminates only the CI process
  group (step commands run in their own sessions and may outlive it). The
  result is `executed: null` / `execution_outcome: unknown`; check with
  `devxkit workers evidence` before any retry. Never read it as "not run".
- **Operator provisioning is required and not performed by this tool**: an
  ssh alias with key-based, non-interactive auth and a known host key already
  in `known_hosts`; a checkout at the declared path with the exact origin;
  `devxkit` resolvable on the *non-interactive* remote `PATH` (the fixed
  command is `cd <path> && devxkit …`); and the checkout's committed
  `[devxkit.agent.validation]` contract. The tool provisions, installs and
  configures nothing.
- Quota health and hosted CI are not observed by `workers`; each remains its
  own contract.
- The transport cap (256 KiB) and timeouts bound one command at a time; a
  very large dirty status is refused as unverifiable rather than sampled.
- The unvalidated receipt fields of a run receipt are never trusted merely
  because the transport succeeded; but `workers` cannot prove that the remote
  `devxkit` binary is honest — it validates the contract shape and cross-checks
  HEAD/tree against its own independent probes, nothing more.
- Windows is unsupported (process-group semantics); the ssh transport
  assumes a POSIX remote shell for the fixed `cd && devxkit ci …`
  template.
