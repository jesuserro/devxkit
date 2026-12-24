"""Read-only browser runtime selection for trusted JavaScript projects."""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from .env import locate_docker, locate_playwright_docker
from .extra_args import split_extra_args

DEFAULT_IMAGE = "mcr.microsoft.com/playwright:v1.60.0-noble"
IMAGE_TAG = re.compile(r"mcr\.microsoft\.com/playwright:v(\d+\.\d+\.\d+)-(?:noble|jammy)")
CACHE_LIMIT = 128
PROBE = """
import { accessSync, constants, readFileSync, realpathSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
const [name, candidate, mode] = process.argv.slice(1);
let stage = 'module_missing';
try {
  const request = createRequire(join(process.cwd(), '__dxk_probe__.cjs'));
  const manifest = candidate ? join(candidate, 'package.json')
    : request.resolve(name + '/package.json');
  const resolved = candidate ? request.resolve(candidate)
    : fileURLToPath(import.meta.resolve(name));
  if (!statSync(resolved).isFile()) throw new Error();
  const metadata = JSON.parse(readFileSync(manifest));
  if (metadata.name !== name) throw new Error();
  const { version } = metadata;
  if (!/^\\d+\\.\\d+\\.\\d+(?:-[\\w.-]+)?$/.test(version)) throw new Error();
  const result = {status: 'usable', version, import_path: realpathSync(resolved)};
  if (mode === 'local') {
    stage = 'browser_metadata_unverified';
    const playwright = name === '@playwright/test'
      ? createRequire(manifest).resolve('playwright/package.json') : manifest;
    const coreRequest = createRequire(playwright);
    const core = coreRequest.resolve('playwright-core/package.json');
    if (JSON.parse(readFileSync(playwright)).version !== version ||
        JSON.parse(readFileSync(core)).version !== version) throw new Error();
    const { browsers } = JSON.parse(readFileSync(join(dirname(core), 'browsers.json')));
    let registry;
    try {
      ({ registry } = coreRequest('playwright-core/lib/server'));
    } catch (error) {
      if (error.code !== 'ERR_PACKAGE_PATH_NOT_EXPORTED') throw error;
      ({ registry } = coreRequest('playwright-core/lib/coreBundle').registry);
    }
    result.browsers = {};
    for (const name of ['chromium', 'chromium-headless-shell']) {
      stage = 'browser_missing_or_mismatched';
      const spec = browsers.find(entry => entry.name === name);
      const executable = registry.findExecutable(name);
      const path = executable.executablePath();
      const revision = basename(executable.directory).split('-').at(-1);
      if (!spec || ![spec.revision, ...Object.values(spec.revisionOverrides || {})]
          .includes(revision) || !statSync(path).isFile()) throw new Error();
      accessSync(path, constants.X_OK);
      result.browsers[name] = {revision, executable: realpathSync(path)};
    }
    stage = 'synthetic_smoke_failed';
    try {
      const imported = await import(pathToFileURL(result.import_path).href);
      const chromium = imported.chromium ?? imported.default?.chromium;
      const browser = await chromium.launch({
        timeout: 3500, headless: true,
        args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'],
      });
      try {
        const context = await browser.newContext({serviceWorkers: 'block'});
        await context.route('**/*', route => route.abort());
        const page = await context.newPage();
        await page.goto('data:text/html,<title>DXK browser selection</title>', {timeout: 2000});
        if (await page.title() !== 'DXK browser selection') throw new Error();
      } finally {
        await browser.close();
      }
    } catch (error) {
      if (/shared libraries|GLIBC|GLIBCXX|symbol lookup|missing dependencies/i.test(String(error)))
        stage = 'browser_library_error';
      throw error;
    }
  }
  console.log(JSON.stringify(result));
} catch {
  console.log(JSON.stringify({status: stage}));
}
"""


def _probe(argv: list[str], cwd: Path, env: dict[str, str], deadline: float) -> dict[str, Any]:
    timeout = min(8.0, deadline - time.monotonic())
    if timeout <= 0:
        return {"status": "budget_exhausted"}
    try:
        with subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            try:
                stdout, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.kill()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    if os.name == "posix":
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.wait()
                return {"status": "timeout"}
            if process.returncode:
                return {"status": "probe_failed"}
        report = json.loads(stdout)
        if isinstance(report, dict) and isinstance(report.get("status"), str):
            return report
        return {"status": "probe_failed"}
    except (OSError, ValueError):
        return {"status": "probe_failed"}


def _docker(project: Path, package: str, env: dict[str, str], deadline: float) -> dict[str, Any]:
    image = env.get("PLAYWRIGHT_DOCKER_IMAGE") or DEFAULT_IMAGE
    tag = IMAGE_TAG.fullmatch(image)
    if not tag:
        return {"status": "unsupported_image"}
    extra = split_extra_args(env.get("PLAYWRIGHT_DOCKER_EXTRA_ARGS"))
    if set(extra) - {"--pull=never"}:
        return {"status": "unsafe_extra_args"}
    if ":" in str(project):
        return {"status": "unsupported_mount"}
    docker, wrapper = locate_docker(), locate_playwright_docker()
    if not docker or not wrapper:
        return {"status": "docker_or_wrapper_missing"}
    try:
        cached = subprocess.run(
            [docker, "image", "inspect", image],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "image_cache_unverified"}
    if cached.returncode:
        return {"status": "image_cache_unverified"}
    with tempfile.TemporaryDirectory(prefix="dxk-playwright-") as downloads:
        report = _probe(
            [wrapper, "node", "--input-type=module", "-e", PROBE, package, "", "docker"],
            project,
            {
                **env,
                "PLAYWRIGHT_DOCKER_PROJECT": str(project),
                "PLAYWRIGHT_DOCKER_IMAGE": image,
                "PLAYWRIGHT_DOCKER_DOWNLOADS": downloads,
                "PLAYWRIGHT_DOCKER_EXTRA_ARGS": "--pull=never --network=none --read-only",
            },
            deadline,
        )
    if report["status"] == "usable" and report.get("version") != tag[1]:
        report["status"] = "version_mismatch"
    return {**report, "image": image}


def _cache_candidates(package: str) -> tuple[list[Path], str]:
    root = Path.home() / ".npm" / "_npx"
    try:
        with os.scandir(root) as entries:
            names = [entry.name for entry in itertools.islice(entries, CACHE_LIMIT + 1)]
    except OSError:
        return [], "cache_unavailable"
    if len(names) > CACHE_LIMIT:
        return [], "cache_limit_exceeded"
    candidates = [root / name / "node_modules" / package for name in sorted(names)]
    return [path for path in candidates if (path / "package.json").is_file()], "checked"


def select_runtime(package: str, *, local_only: bool, package_path: Path | None) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    env = os.environ.copy()
    for key in ("NODE_OPTIONS", "NODE_PATH", "NODE_COMPILE_CACHE", "PWDEBUG", "BASH_ENV"):
        env.pop(key, None)
    env.update(NODE_DISABLE_COMPILE_CACHE="1", PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1")
    project = Path(env.get("PLAYWRIGHT_DOCKER_PROJECT") or Path.cwd()).resolve()
    report: dict[str, Any] = {
        "selected": None,
        "package": package,
        "project": str(project),
        "docker": {"status": "local_only" if local_only else "not_checked"},
        "local": [],
        "app_tested": False,
    }
    if not project.is_dir():
        return {**report, "status": "project_missing"}
    if not local_only:
        report["docker"] = _docker(project, package, env, deadline)
        if report["docker"]["status"] == "usable":
            return {**report, "selected": "docker", "status": "resolved_import"}
    node = shutil.which("node")
    if not node:
        return {**report, "status": "node_missing"}

    candidates: list[tuple[str, Path | None]] = [("project", None)]
    if package_path is not None:
        explicit = package_path.resolve()
        if not (explicit / "package.json").is_file():
            report["local"].append({"source": "explicit", "status": "invalid_package_path"})
        else:
            candidates.append(("explicit", explicit))
    else:
        cache, report["npm_cache"] = _cache_candidates(package)
        candidates.extend(("npm_cache", path) for path in cache)

    for source, candidate in candidates:
        argv = [node, "--input-type=module", "-e", PROBE, package, str(candidate or ""), "local"]
        result = _probe(argv, project, env, deadline)
        unset_library_path = False
        if result["status"] == "browser_library_error" and env.get("LD_LIBRARY_PATH"):
            retry_env = env.copy()
            retry_env.pop("LD_LIBRARY_PATH")
            result = _probe(argv, project, retry_env, deadline)
            unset_library_path = True
        report["local"].append({"source": source, **result})
        if result["status"] == "usable":
            command = ["env", "-u", "LD_LIBRARY_PATH", node] if unset_library_path else [node]
            return {
                **report,
                "selected": "local",
                "status": "synthetic_smoke_passed",
                "import_path": result["import_path"],
                "command_prefix": command,
            }
        if result["status"] == "budget_exhausted":
            break
    return {**report, "status": "no_verified_runtime"}
