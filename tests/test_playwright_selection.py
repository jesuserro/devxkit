import json
import shutil
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.playwright import selection
from devxkit.playwright.cli import app


def test_select_docker_checks_mount_image_and_no_pull(monkeypatch, tmp_path):
    project = tmp_path / "intended project"
    project.mkdir()
    downloads_override = tmp_path / "should-not-exist"
    image = "mcr.microsoft.com/playwright:v1.58.2-jammy"
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_PROJECT", str(project))
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_IMAGE", image)
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_DOWNLOADS", str(downloads_override))
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_EXTRA_ARGS", "--pull=never")
    monkeypatch.setattr(selection, "locate_docker", lambda: "/fake/docker")
    monkeypatch.setattr(selection, "locate_playwright_docker", lambda: "/fake/wrapper")

    def inspect(argv, **kwargs):
        assert argv == ["/fake/docker", "image", "inspect", image]
        assert kwargs["timeout"] == 3
        return selection.subprocess.CompletedProcess(argv, 0)

    temporary_downloads = []

    def probe(argv, cwd, env, _deadline):
        assert argv[:2] == ["/fake/wrapper", "node"]
        assert argv[-3:] == ["@playwright/test", "", "docker"]
        assert cwd == project
        assert env["PLAYWRIGHT_DOCKER_IMAGE"] == image
        assert env["PLAYWRIGHT_DOCKER_PROJECT"] == str(project)
        assert env["PLAYWRIGHT_DOCKER_EXTRA_ARGS"].split() == [
            "--pull=never",
            "--network=none",
            "--read-only",
        ]
        temporary_downloads.append(Path(env["PLAYWRIGHT_DOCKER_DOWNLOADS"]))
        assert temporary_downloads[-1].is_dir()
        return {"status": "usable", "version": "1.58.2", "import_path": "/mounted/index.mjs"}

    monkeypatch.setattr(selection.subprocess, "run", inspect)
    monkeypatch.setattr(selection, "_probe", probe)
    result = CliRunner().invoke(app, ["select", "--package", "@playwright/test", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["selected"] == "docker"
    assert "import_path" not in report
    assert "command_prefix" not in report
    assert report["app_tested"] is False
    assert not temporary_downloads[0].exists()
    assert not downloads_override.exists()
    assert list(project.iterdir()) == []


@pytest.mark.parametrize(
    ("docker_status", "local_status"),
    [
        ("module_missing", "usable"),
        ("version_mismatch", "usable"),
        ("unsafe_extra_args", "usable"),
        ("image_cache_unverified", "usable"),
        ("local_only", "usable"),
        ("module_missing", "timeout"),
    ],
)
def test_select_fallback(monkeypatch, tmp_path, docker_status, local_status):
    monkeypatch.chdir(tmp_path)

    def locate():
        if docker_status == "local_only":
            pytest.fail("Docker must not be inspected with --local-only")
        return "/fake/docker"

    monkeypatch.setattr(selection, "locate_docker", locate)
    monkeypatch.setattr(selection, "locate_playwright_docker", lambda: "/fake/wrapper")
    monkeypatch.setattr(selection.shutil, "which", lambda _: sys.executable)
    monkeypatch.setattr(selection, "_cache_candidates", lambda _: ([], "checked"))
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_IMAGE", selection.DEFAULT_IMAGE)
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_PROJECT", str(tmp_path))
    monkeypatch.setenv(
        "PLAYWRIGHT_DOCKER_EXTRA_ARGS",
        "--pull=always --privileged" if docker_status == "unsafe_extra_args" else "",
    )

    def inspect(argv, **_kwargs):
        return selection.subprocess.CompletedProcess(
            argv, int(docker_status == "image_cache_unverified")
        )

    def probe(argv, _cwd, _env, _deadline):
        if argv[-1] == "docker":
            assert docker_status in {"module_missing", "version_mismatch"}
            if docker_status == "version_mismatch":
                return {"status": "usable", "version": "1.58.2"}
            return {"status": "module_missing"}
        return {"status": local_status, "import_path": str(tmp_path / "index.js")}

    monkeypatch.setattr(selection.subprocess, "run", inspect)
    monkeypatch.setattr(selection, "_probe", probe)
    report = selection.select_runtime(
        "playwright", local_only=docker_status == "local_only", package_path=None
    )
    assert report["docker"]["status"] == docker_status
    assert report["selected"] == ("local" if local_status == "usable" else None)
    if local_status == "usable":
        assert report["import_path"] == report["local"][0]["import_path"]
        assert report["command_prefix"] == [sys.executable]
    else:
        assert "import_path" not in report
        assert "command_prefix" not in report


def test_select_retry_reports_successful_local_invocation(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_PROJECT", str(tmp_path))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/incompatible")
    monkeypatch.setattr(selection.shutil, "which", lambda _: sys.executable)
    path = str(tmp_path / "cached package" / "index.js")
    attempts = []

    def probe(argv, _cwd, env, _deadline):
        attempts.append(env.get("LD_LIBRARY_PATH"))
        if not argv[-2]:
            return {"status": "module_missing"}
        if "LD_LIBRARY_PATH" in env:
            return {"status": "browser_library_error"}
        return {"status": "usable", "import_path": path}

    monkeypatch.setattr(selection, "_probe", probe)
    (tmp_path / "package.json").touch()
    result = CliRunner().invoke(
        app, ["select", "--local-only", "--package-path", str(tmp_path), "--json"]
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert attempts == ["/incompatible", "/incompatible", None]
    assert report["status"] == "synthetic_smoke_passed"
    assert report["app_tested"] is False
    assert report["import_path"] == report["local"][1]["import_path"] == path
    assert report["command_prefix"] == ["env", "-u", "LD_LIBRARY_PATH", sys.executable]


@pytest.mark.parametrize("module_type", ["commonjs", "module"])
def test_native_probe_requires_both_revisions(monkeypatch, tmp_path, module_type):
    if not shutil.which("node"):
        pytest.skip("Node is needed for the synthetic package fixture")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_PROJECT", str(tmp_path))
    modules = tmp_path / "node_modules"
    playwright = modules / "playwright"
    core = modules / "playwright-core"
    server = core / "lib" / "server"
    playwright.mkdir(parents=True)
    server.mkdir(parents=True)
    (playwright / "package.json").write_text(
        json.dumps({"name": "playwright", "version": "1.0.0", "type": module_type})
    )
    export = "module.exports = {chromium};" if module_type == "commonjs" else "export {chromium};"
    (playwright / "index.js").write_text(
        "const chromium = {launch: async () => ({"
        "close: async () => {}, newContext: async () => ({"
        "route: async () => {}, newPage: async () => ({"
        "goto: async url => {if (!url.startsWith('data:')) throw Error();}, "
        "title: async () => 'DXK browser selection'})})})};" + export
    )
    (core / "package.json").write_text('{"version":"1.0.0"}')
    (core / "browsers.json").write_text(
        json.dumps(
            {
                "browsers": [
                    {"name": "chromium", "revision": "1208"},
                    {"name": "chromium-headless-shell", "revision": "1208"},
                ]
            }
        )
    )
    executables = {}
    for name in ("chromium", "chromium-headless-shell"):
        directory = tmp_path / f"{name.replace('-', '_')}-1208"
        directory.mkdir()
        executable = directory / "browser"
        executable.touch(mode=0o700)
        executables[name] = str(executable)
    server_file = server / "index.js"
    server_file.write_text(
        f"const p = {json.dumps(executables)};"
        "exports.registry = {findExecutable: name => ({"
        "directory: require('path').dirname(p[name]), executablePath: () => p[name]})};"
    )
    report = selection.select_runtime("playwright", local_only=True, package_path=playwright)
    assert report["selected"] == "local", report
    assert report["import_path"] == str(playwright.resolve() / "index.js")
    assert report["local"][0]["source"] == "project"
    assert report["local"][0]["browsers"]["chromium-headless-shell"]["revision"] == "1208"
    server_file.write_text(
        server_file.read_text().replace("headless_shell-1208", "headless_shell-9")
    )
    report = selection.select_runtime("playwright", local_only=True, package_path=playwright)
    assert report["selected"] is None
    assert report["local"][0]["status"] == "browser_missing_or_mismatched"


def test_probe_budget_and_timeout(tmp_path):
    cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert selection._probe(cmd, tmp_path, {}, time.monotonic()) == {"status": "budget_exhausted"}
    assert selection._probe(cmd, tmp_path, {}, time.monotonic() + 0.1) == {"status": "timeout"}


def test_npm_cache_candidates_are_sorted_and_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".npm" / "_npx"
    for name in ("bbb", "aaa"):
        package = root / name / "node_modules" / "playwright"
        package.mkdir(parents=True)
        (package / "package.json").touch()
    candidates, status = selection._cache_candidates("playwright")
    assert status == "checked"
    assert [candidate.parent.parent.name for candidate in candidates] == ["aaa", "bbb"]
    monkeypatch.setattr(selection, "CACHE_LIMIT", 1)
    assert selection._cache_candidates("playwright") == ([], "cache_limit_exceeded")
