# Standalone validation

Run from a DevXKit checkout with Python 3.11+ and the uv version range declared
in `pyproject.toml`. The lockfile defines the development toolchain.

## Canonical local gate

For routine public DevXKit PRs, use focused native checks and complete any
applicable local-only obligations. GitHub Actions runs the exhaustive PR
suite and wheel smoke. Use the full local gate when explicitly requested
or when a specific local obligation requires it.

```bash
uv lock --check
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pytest
```

The normal suite needs no live PostgreSQL, Docker, GitHub, Herdr or GitNexus
service. PostgreSQL integration tests require `DEVXKIT_TEST_DATABASE_URL`;
Playwright E2E requires `DEVXKIT_PLAYWRIGHT_E2E=1`. Leave these unset for a
standalone run. Other platform-specific skips are reported by pytest.

## Exact-head local runner

`devxkit ci run --expected-head <full-sha>` runs the same commands from
`.project.toml` in a clean worktree, stops at the first failure and writes
private evidence (durations, exit codes, log hashes). See
[local-ci.md](local-ci.md). It does not replace the wheel smoke below or hosted
CI.

For iteration economy, `devxkit ci run --expected-head <sha> --selective
--base <ancestor-sha>` runs only the commands the committed
`[devxkit.agent.validation.selective]` impact contract selects for the
base..head changed paths; any ambiguity runs the full gate with recorded
reasons, and a selective PASS is recorded as `mode: "selective"` — never a
full-gate PASS. Selective evidence is never a substitute for the canonical
gate above or for hosted checks ([local CI](local-ci.md#selective-runs-opt-in-fail-closed),
[hosted gates](hosted-gates.md)).

Note for integration tests: runner children no longer inherit
credential-bearing connection-string environment names (including
`DEVXKIT_TEST_DATABASE_URL`); run PostgreSQL integration tests natively or
via a committed dotenv-loading command.

## Clean-HOME wheel smoke

This builds the wheel and installs it only into a disposable validation venv,
without installing a user tool or activating workstation configuration. Use an
ignored directory to retain evidence locally:

```bash
mkdir -p .agent-runs/wheel-smoke
uv build --wheel --out-dir .agent-runs/wheel-smoke/dist
uv export --locked --no-dev --no-emit-project --no-hashes \
  -o .agent-runs/wheel-smoke/constraints.txt
uv venv --python .venv/bin/python .agent-runs/wheel-smoke/venv
uv pip install --python .agent-runs/wheel-smoke/venv/bin/python \
  --constraint .agent-runs/wheel-smoke/constraints.txt \
  .agent-runs/wheel-smoke/dist/devxkit-*-py3-none-any.whl
env -i bash tests/standalone/clean_home_check.sh .agent-runs/wheel-smoke
```

The script creates an empty HOME, a synthetic consumer and disposable Git
fixtures beneath its run directory. It checks installed package and asset
resolution, the `devx` alias, skills/catalog, project-first diagnostics and
GitNexus behavior using a fake binary. It verifies that HOME stays unchanged;
no real index is refreshed. Runtime process inspection uses the local `/proc`.
The script retains its evidence and does not clean up the run directory.

Local results establish behavior of the checked source and built artifact.
They do not establish published artifacts, remote CI, repository protections,
private vulnerability reporting availability or live consumer acceptance.
Record the wheel SHA-256, test/skip totals and command results in the review
handoff; CI and publication remain separate maintainer decisions.
