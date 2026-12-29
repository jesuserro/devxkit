---
name: devxkit-playwright
description: Run browser tests through the DevXKit Docker facade and diagnose compatible local Chromium fallback.
scope: global
devxkit_commands:
  - devxkit playwright select
  - devxkit playwright resolve
  - devxkit playwright doctor
  - devxkit playwright run
---

# Playwright browser checks

Prefer the existing Docker facade for disposable, non-sensitive local test apps.
Run from the intended project directory, with its test server already running.

**Private apps and secrets:** the loopback bridge created by `run` listens on
`0.0.0.0` for its lifetime. Other host interfaces can reach it. Use a compatible
local Chromium for private apps (including authenticated internal websites)
unless the operator has explicitly isolated the bridge and its network.
Use synthetic data for Docker probes.

## Select the browser path before running the bridge

Run from the intended project, before starting a test server or opening a bridge.

```bash
devxkit playwright select --package playwright --json
# For a test importing @playwright/test:
devxkit playwright select --package @playwright/test --json
# For private or authenticated targets, skip Docker entirely:
devxkit playwright select --local-only --json
```

The selector honors the existing project and image overrides. Docker selection
requires an already cached official image and an import resolved inside the
mounted project at the exact image version. The wrapper runs with
`--pull=never`, no network, and temporary downloads. Selection accepts only
empty extra arguments or `--pull=never`. Review the configuration before
reusing it for a test. Keep `--pull=never` for the wrapper command and use
non-sensitive test data with the bridge.

Local fallback checks the project package first, then an explicitly supplied
`--package-path /path/to/node_modules/playwright` or the bounded default
`~/.npm/_npx` cache. It verifies both Chromium executables against the installed
package metadata, then renders a synthetic document with native Playwright.
Use the reported absolute import and Node command prefix with the original
application URL. Only a successful retry for a library-loading failure
recommends unsetting `LD_LIBRARY_PATH` for that invocation. Use trusted existing
packages. The result is runtime readiness evidence. Run the application test
separately. Selection exits 1 when no runtime was verified.

### Run the selected local runtime

For `selected: "local"`, use the top-level `import_path` and every argument in
`command_prefix`. This Bash example uses NUL delimiters to preserve spaces
and mirrors the probe environment for this invocation only. A successful
library retry already includes `env -u LD_LIBRARY_PATH` in the prefix.

```bash
set -euo pipefail
report=$(devxkit playwright select --local-only --json)
mapfile -d '' -t prefix < <(jq -j '.command_prefix[] | . + "\u0000"' <<<"$report")
import_path=$(jq -er 'select(.selected == "local") | .import_path' <<<"$report")
env -u NODE_OPTIONS -u NODE_PATH -u NODE_COMPILE_CACHE -u PWDEBUG -u BASH_ENV \
  NODE_DISABLE_COMPILE_CACHE=1 PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
  "${prefix[@]}" --input-type=module - "$import_path" <<'JS'
import { pathToFileURL } from 'node:url';
const imported = await import(pathToFileURL(process.argv[2]).href);
const chromium = imported.chromium ?? imported.default?.chromium;
const browser = await chromium.launch({
  headless: true,
  args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'],
});
try {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  await context.route('**/*', route => route.abort());
  const page = await context.newPage();
  await page.goto('data:text/html,<title>Synthetic smoke</title>');
  if (await page.title() !== 'Synthetic smoke') throw new Error('Unexpected title');
  console.log('Synthetic smoke passed');
} finally {
  await browser.close();
}
JS
```

### Docker

```bash
devxkit playwright resolve --url http://127.0.0.1:8000 --json
PLAYWRIGHT_DOCKER_EXTRA_ARGS=--pull=never devxkit playwright run --url http://127.0.0.1:8000 -- node smoke.cjs
```

For example, `smoke.cjs` can contain:

```js
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(process.env.PLAYWRIGHT_BASE_URL, { waitUntil: 'load' });
    await page.getByRole('heading', { name: 'Synthetic smoke' }).waitFor();
    if (await page.title() !== 'Synthetic smoke') throw new Error('Unexpected title');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
```

For a disposable synthetic server with no project JS dependency, inspect the
image browser directory and invoke the installed binary itself. For the already available stock
v1.60.0-noble image, this exact probe renders the page and checks its marker:

```bash
PLAYWRIGHT_DOCKER_IMAGE=mcr.microsoft.com/playwright:v1.60.0-noble PLAYWRIGHT_DOCKER_EXTRA_ARGS="${PLAYWRIGHT_DOCKER_EXTRA_ARGS:-} --pull=never" devxkit playwright run --url http://127.0.0.1:8000 -- sh -ec '/ms-playwright/chromium-1223/chrome-linux64/chrome --headless --no-sandbox --disable-dev-shm-usage --dump-dom "$PLAYWRIGHT_BASE_URL" > browser-dom.txt; grep -F "Synthetic smoke" browser-dom.txt'
```

Use a temporary project directory and a trusted synthetic page for this
no-sandbox diagnostic.

For a project using Playwright Test, invoke its installed CLI
(`-- npx --no-install playwright test`) and configure
`use.baseURL = process.env.PLAYWRIGHT_BASE_URL`. Relative page navigation
then targets the rewritten URL. Avoid implicit package downloads.
Use an already available matching image via `PLAYWRIGHT_DOCKER_IMAGE`.
Inspect project/download mount overrides before running anything.

`resolve` plans without opening a bridge. A loopback `doctor --probe-docker`
returns WARN with a skipped container probe; `run` performs the real HTTP
preflight and closes the bridge. HTTP fetch alone establishes reachability.
The browser launch, navigation and assertion establish rendering.

- Host failure: verify the app port and protocol before running.
- Container failure: inspect Docker daemon, host alias, VPN and image; review
  the diagnostic before retrying. Do not bypass isolation.
- Missing module or executable: check the project package and image version
  (the image alone may have no Node Playwright module).
- Browser failures after reachability: inspect launch dependencies, browser
  version, test output and application assertions.

## Offline static sites

For a self-contained synthetic site with intermittent navigation timeouts,
compare the server log and DOM assertions with the same check inside one
container. Keep private apps, credentials and secrets off the bridge.

From a disposable directory with only the site and trusted `check.cjs`,
use the cached image and the stock Chromium binary or a matching mounted
Playwright package. The check must consume `PLAYWRIGHT_BASE_URL` and verify
the rendered page. Keep all assets local.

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

The server uses container loopback and an ephemeral port. The context closes
the socket after shutdown, including on test failure. No host port is
published. For a separate bridge run, check the cleanup diagnostic and stop
the host server. An offline pass alone does not establish a timeout cause.

## Changed routes and exact evidence

Run a targeted browser check of the changed route first during iteration. After
following a link, wait for the expected URL and the route-specific DOM marker,
including the final streamed content when relevant. An HTTP checksum verifies
the full response bytes while browser assertions verify the rendered state.
Record the route, load/assertion condition, runtime, commands and outcome.
Seal the exact commit, then run one full browser/public profile smoke when
required, and retain every required CI check.
