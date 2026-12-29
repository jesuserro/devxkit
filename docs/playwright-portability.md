# Playwright facade portability

`devxkit playwright` owns target resolution, diagnostics and the lifetime of a
TCP bridge. The existing `playwright-docker` executable owns the container,
project/download mounts, image selection and command execution. DevXKit discovers
it from PATH (with a `~/.local/bin` fallback); it does not install the wrapper,
Docker or browsers, or require a WorkstationKit checkout in a consumer project.

From the intended project directory, select the runtime before starting the server:

```bash
devxkit playwright select --json

# Once the local HTTP service is running:
devxkit playwright resolve --url http://localhost:8000 --json
PLAYWRIGHT_DOCKER_EXTRA_ARGS=--pull=never devxkit playwright run --url http://localhost:8000 -- node smoke.cjs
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

## Offline static sites

For a self-contained synthetic site, run the HTTP server and browser in the
same container. This avoids the WSL host route and loopback bridge. Never
expose private or authenticated apps, secrets or sensitive data through the
bridge. Its listener accepts connections on all host interfaces.

Run this example from a disposable directory containing only the static site
and a trusted `check.cjs`. The check should navigate to
`process.env.PLAYWRIGHT_BASE_URL` and assert the rendered DOM. Use the
image's Chromium binary as in the stock smoke probe, or supply a matching
Playwright package in the mount. The example uses a cached, version-pinned
image and a read-only mount. All page resources must be available offline.

```bash
docker run --rm -i --pull=never --network none \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD:/site:ro" -w /site \
  mcr.microsoft.com/playwright:v1.60.0-noble python3 - <<'PY'
import os
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

with ThreadingHTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler) as server:
    os.environ["PLAYWRIGHT_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        result = subprocess.run(["node", "check.cjs"])
    finally:
        server.shutdown()
        thread.join()
raise SystemExit(result.returncode)
PY
```

The server binds an ephemeral port on container loopback before the check
starts. The URL stays local to the container. The server shuts down and
closes its socket even if the check fails. Docker removes the container
without publishing a host port. For a bridge run, verify the CLI cleanup
message and stop the separately started host server.

A successful HTTP preflight covers one request. For intermittent navigation
timeouts, compare the server's request log with browser timing and the final
DOM. Repeat the same check offline to isolate the host route. A successful
offline run alone cannot identify the cause of an earlier timeout.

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
Those cases test HTTP and mount contracts. A separate opt-in smoke launches
the stock image Chromium binary against the synthetic server, asserts its
rendered DOM marker and checks bridge cleanup.
The regular runner regression separately verifies a real IPv6-only origin.

Run the opt-in checks in the actual consumer environment to verify its Docker,
wrapper, mount and networking configuration. Local unit tests use synthetic
routing evidence; they do not establish live workstation acceptance.

## Browser checks and private targets

Load the packaged `devxkit-playwright` skill before choosing a browser path.
Start with `devxkit playwright select --package playwright --json` (or
`--package @playwright/test`). The preflight uses the existing wrapper with
`--pull=never` and no network, resolves the test import in the intended
`PLAYWRIGHT_DOCKER_PROJECT` mount, and compares its installed version with the
cached official `PLAYWRIGHT_DOCKER_IMAGE` tag. The container runs a resolution
probe without loading the project package. Selection declines inherited extra
arguments other than `--pull=never` and uses temporary downloads. It accepts
no URL and opens no bridge.

Local selection checks the project JS package, then a supplied
`--package-path` or existing packages under the default npm npx cache
(up to 128 cache directory entries). It checks the package's Chromium and
headless-shell revisions and executable paths and requires a bounded native
smoke using a synthetic data URL. Successful local JSON reports expose the
absolute `import_path` alongside the existing `command_prefix` array and retain
the individual attempts in `local`. Use the [Bash and Node example](../src/devxkit/assets/skills/devxkit/devxkit-playwright/SKILL.md#run-the-selected-local-runtime)
to pass the prefix as argv and load either CommonJS or ESM.
Selection exits 1 if no runtime is verified. For private or authenticated
targets use `--local-only` and run the actual test with the original URL.
Docker readiness establishes package resolution and version compatibility.
Local readiness also establishes synthetic rendering. Run the intended
application test for route and DOM evidence.
