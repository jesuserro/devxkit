---
name: devxkit-playwright
description: Run browser tests through the DevXKit Docker facade and diagnose compatible local Chromium fallback.
scope: global
devxkit_commands:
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

For a JavaScript browser test, first verify the package that the test imports
inside the intended mounted project and compare its installed version with the
exact official image tag. The official image supplies browsers and OS
libraries; the mounted project supplies the JS package. Set `package` below
to `@playwright/test` if that is what the test imports. Inspect mount and extra
argument overrides first. This preflight uses the existing wrapper directly,
without opening a bridge, and refuses image downloads.

```bash
# Run from the intended project; preserve explicit mount overrides.
export PLAYWRIGHT_DOCKER_PROJECT="${PLAYWRIGHT_DOCKER_PROJECT:-$PWD}"
export PLAYWRIGHT_DOCKER_IMAGE="${PLAYWRIGHT_DOCKER_IMAGE:-mcr.microsoft.com/playwright:v1.60.0-noble}"
export PLAYWRIGHT_DOCKER_EXTRA_ARGS="${PLAYWRIGHT_DOCKER_EXTRA_ARGS:-} --pull=never"
package=playwright
playwright-docker node -e '
  const [pkg, image] = process.argv.slice(1);
  const resolved = require.resolve(pkg);
  const version = require(pkg + "/package.json").version;
  const tag = /^mcr\.microsoft\.com\/playwright:v(\d+\.\d+\.\d+)-(?:noble|jammy)$/.exec(image);
  if (!tag || version !== tag[1]) throw new Error(`Package ${version} does not match ${image}`);
  console.log(`${resolved}: ${version} matches ${image}`);
' "$package" "$PLAYWRIGHT_DOCKER_IMAGE"
```

Proceed with the JS smoke only after this check exits zero. If resolution
fails (`MODULE_NOT_FOUND`), the version differs, or the selected image is
unavailable, use the existing compatible local fallback below or the synthetic
browser-binary probe with an already available image. Do not start a bridge
just to discover a missing module. Do not install packages or download browsers
or images during this selection. Keep the same mount and image settings for
`run`.

```bash
devxkit playwright resolve --url http://127.0.0.1:8000 --json
devxkit playwright doctor --url http://127.0.0.1:8000 --probe-docker --json
devxkit playwright run --url http://127.0.0.1:8000 -- node smoke.cjs
```

For example, `smoke.cjs` can contain:

```js
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(process.env.PLAYWRIGHT_BASE_URL);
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

## Compatible local fallback

Use the original loopback URL as `PLAYWRIGHT_BASE_URL`, with no bridge.
Inspect existing project `node_modules/playwright-core/browsers.json` or
explicitly known package locations (for example
`~/.npm/_npx/*/node_modules/playwright-core/browsers.json`). Compare Chromium
and chromium-headless-shell revisions to the directories under
`${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}` (or package-local
`.local-browsers` when the variable is 0). For Python use the installed
package's driver/package/browsers.json. Match both package and browser revision;
do not select an arbitrary newest cache directory.

Check the selected executable's shared libraries with `ldd` on Linux and
perform a real headless navigation using that package. If the project has no
compatible package/browser pair, report the gap. A known compatible package
may be addressed directly from a test script by its existing absolute path.
If the compatible browser fails because inherited `LD_LIBRARY_PATH` selects
incompatible libraries, compare the selected executable's `ldd` output with
`env -u LD_LIBRARY_PATH ldd "$CHROMIUM"`. Only for a known compatible installed
package/browser pair with that conflict, try the scoped invocation
`env -u LD_LIBRARY_PATH PLAYWRIGHT_BASE_URL=http://127.0.0.1:8000 node smoke.mjs`.
Use the project's existing package or its explicitly verified import path in
`smoke.mjs`; launch Chromium, navigate to the synthetic loopback page, assert
its expected title or DOM marker, and close the browser. Confirm real smoke
success before using that invocation for the intended test.
Never scan the filesystem root, install browsers/packages, or change global
LD_LIBRARY_PATH to recover. Workstation provisioning belongs to the operator.
