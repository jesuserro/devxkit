# Playwright facade portability

`devxkit playwright` owns target resolution, diagnostics and the lifetime of a
TCP bridge. The existing `playwright-docker` executable owns the container,
project/download mounts, image selection and command execution. DevXKit discovers
it from PATH (with a `~/.local/bin` fallback); it does not install the wrapper,
Docker or browsers, or require a WorkstationKit checkout in a consumer project.

From any project directory with a local HTTP service:

```bash
devxkit playwright resolve --url http://localhost:8000 --json
devxkit playwright doctor --url http://localhost:8000 --probe-docker --json
devxkit playwright run --url http://localhost:8000 -- node fetch.js
```

The command in `run` consumes `PLAYWRIGHT_BASE_URL`; it must not hardcode the
origin's localhost URL. `resolve` allocates no bridge and describes the plan.
`doctor` checks binary presence and host reachability; presence alone does not
prove Docker daemon/container health. For loopback targets its requested Docker
probe is explicitly skipped with WARN, because only `run` owns the bridge.
`--strict` makes that warning nonzero. `run` probes container HTTP reachability
before launching the requested command and propagates that command's exit code.

For loopback, the temporary listener binds `0.0.0.0` and forwards to the parsed
origin hostname/address (including IPv6 loopback). It can be reached from other
host interfaces during the run; use it only with an appropriate local test
service. Cleanup closes the listener on success, command failure and exceptions.
WSL uses the detected outbound IPv4 as the `hostmachine` mapping; other hosts
use Docker's `host-gateway`. `run` injects the mapping and base URL once, replacing
prior mappings for the same alias. This does not imply all WSL networking modes,
VPNs, TLS certificates or host-header-dependent applications are supported.
Non-loopback inputs are treated as host-local services with the host rewritten;
this facade is not an arbitrary remote URL proxy.

The wrapper's `PLAYWRIGHT_DOCKER_PROJECT` and `PLAYWRIGHT_DOCKER_DOWNLOADS`
override its default current-directory mounts; audit inherited overrides before
cross-project use. `PLAYWRIGHT_DOCKER_IMAGE` selects its runtime image, while the
DevXKit HTTP preflight uses its own default probe image. A successful probe is
reachability evidence, not proof that every custom runtime image works.
`PLAYWRIGHT_DOCKER_EXTRA_ARGS` follows the wrapper's whitespace splitting,
not shell quote parsing; avoid values containing whitespace. No second wrapper
or project-specific networking code is required.

## Reproducible acceptance

```bash
uv run --locked pytest tests/test_playwright_*.py -q
DEVXKIT_PLAYWRIGHT_E2E=1 uv run --locked pytest tests/test_playwright_e2e.py -q -s
```

The opt-in test uses two independent temporary project directories, no
`.project.toml`, separate mount identity files, and a real loopback-only HTTP
server. Each checks `resolve`, the loopback doctor's explicit skipped probe,
the real `run` orchestration's Docker preflight, container-side Node fetch and
bridge cleanup, then invokes the `run` CLI and checks its cleanup diagnostic.
It tests HTTP and mount contracts, not browser rendering.
The regular runner regression separately verifies a real IPv6-only origin.

Run the opt-in checks in the actual consumer environment to verify its Docker,
wrapper, mount and networking configuration. Local unit tests use synthetic
routing evidence; they do not establish live workstation acceptance.
