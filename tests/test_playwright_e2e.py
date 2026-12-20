"""Opt-in E2E: loopback-only server reachable via playwright-docker through the facade.

Run with:
  DEVXKIT_PLAYWRIGHT_E2E=1 uv run pytest tests/test_playwright_e2e.py -q
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.playwright.bridge import port_is_listening
from devxkit.playwright.env import inspect_tooling
from devxkit.playwright.extra_args import split_extra_args
from devxkit.playwright.runner import prepare_and_run

pytestmark = pytest.mark.skipif(
    os.environ.get("DEVXKIT_PLAYWRIGHT_E2E") != "1",
    reason="Set DEVXKIT_PLAYWRIGHT_E2E=1 to run Docker Playwright E2E",
)

MARKER = b"devxkit-playwright-e2e-ok"


class _LoopbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(MARKER)))
        self.end_headers()
        self.wfile.write(MARKER)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def loopback_server() -> tuple[HTTPServer, int]:
    server = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = int(server.server_address[1])
    try:
        yield server, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("project_name", ["project-alpha", "project-beta"])
def test_e2e_loopback_app_via_devxkit_playwright_facade(
    loopback_server: tuple[HTTPServer, int],
    tmp_path: Path,
    project_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _server, port = loopback_server
    tooling = inspect_tooling()
    assert tooling.docker_ok, "docker required for E2E"
    assert tooling.playwright_docker_ok, "playwright-docker required for E2E"

    local_url = f"http://localhost:{port}/"
    with urllib.request.urlopen(local_url, timeout=2) as response:
        assert response.read() == MARKER

    project = tmp_path / project_name
    project.mkdir()
    (project / "project-id.txt").write_text(project_name, encoding="utf-8")
    script = project / "fetch.js"
    script.write_text(
        "const fs = require('node:fs');\n"
        f"if (fs.readFileSync('project-id.txt', 'utf8') !== {json.dumps(project_name)}) "
        "{ process.exit(3); }\n"
        "const url = process.env.PLAYWRIGHT_BASE_URL;\n"
        "fetch(url).then(async (r) => {\n"
        "  const text = await r.text();\n"
        "  if (text !== 'devxkit-playwright-e2e-ok') {\n"
        "    console.error('unexpected body', text);\n"
        "    process.exit(2);\n"
        "  }\n"
        "  console.log('E2E_OK', url);\n"
        "  process.exit(0);\n"
        "}).catch((err) => { console.error(err); process.exit(1); });\n",
        encoding="utf-8",
    )

    seen: dict[str, object] = {}

    def capture_plan(plan: object) -> None:
        seen["plan"] = plan

    # Each independent cwd must supply its own mount without project configuration.
    monkeypatch.chdir(project)
    for variable in (
        "PLAYWRIGHT_DOCKER_PROJECT",
        "PLAYWRIGHT_DOCKER_DOWNLOADS",
        "PLAYWRIGHT_DOCKER_EXTRA_ARGS",
        "PLAYWRIGHT_DOCKER_IMAGE",
    ):
        monkeypatch.delenv(variable, raising=False)
    cli = CliRunner()
    resolved = cli.invoke(app, ["playwright", "resolve", "--url", local_url, "--json"])
    assert resolved.exit_code == 0, resolved.output
    assert json.loads(resolved.stdout)["host_reachability"] == "OK"
    diagnosed = cli.invoke(
        app, ["playwright", "doctor", "--url", local_url, "--probe-docker", "--json"]
    )
    assert diagnosed.exit_code == 0, diagnosed.output
    diagnosis = json.loads(diagnosed.stdout)
    assert diagnosis["status"] == "WARN"
    assert diagnosis["docker_probe"]["executed"] is False
    assert diagnosis["docker_probe"]["reason"] == "loopback_bridge_owned_by_run"
    result = prepare_and_run(
        url=local_url,
        playwright_argv=["node", "fetch.js"],
        tooling=tooling,
        on_plan=capture_plan,
    )

    plan = seen["plan"]
    assert plan is not None
    assert plan.bridge is not None
    bridge_port = plan.bridge.listen_port
    bind_host = plan.bridge.bind_host

    assert result.exit_code == 0, f"playwright-docker failed: {result.exit_code}"
    assert result.bridge_port_closed is True
    assert not port_is_listening("127.0.0.1", bridge_port)
    if bind_host not in {"0.0.0.0", "127.0.0.1"}:
        assert not port_is_listening(bind_host, bridge_port)

    # Original loopback server still healthy
    with urllib.request.urlopen(local_url, timeout=2) as response:
        assert response.read() == MARKER

    extra = split_extra_args(plan.extra_args)
    assert extra.count(plan.host_route.docker_arg) == 1
    if tooling.is_wsl:
        assert plan.host_route.strategy == "wsl_outbound_ipv4"
        assert plan.host_route.address != "host-gateway"
    else:
        assert plan.host_route.strategy == "docker_host_gateway"
    assert plan.docker_url.startswith("http://hostmachine:")
    # The bridge accepts traffic addressed directly to the WSL outbound IPv4.
    assert bind_host == "0.0.0.0"

    executed = cli.invoke(app, ["playwright", "run", "--url", local_url, "--", "node", "fetch.js"])
    assert executed.exit_code == 0, executed.output
    assert "loopback bridge cleaned up" in executed.stdout


def test_e2e_browser_renders_synthetic_marker(
    loopback_server: tuple[HTTPServer, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stock image includes Chromium even without a project JS dependency."""
    _server, port = loopback_server
    monkeypatch.chdir(tmp_path)
    for variable in (
        "PLAYWRIGHT_DOCKER_PROJECT",
        "PLAYWRIGHT_DOCKER_DOWNLOADS",
        "PLAYWRIGHT_DOCKER_EXTRA_ARGS",
    ):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("PLAYWRIGHT_DOCKER_IMAGE", "mcr.microsoft.com/playwright:v1.60.0-noble")
    result = CliRunner().invoke(
        app,
        [
            "playwright",
            "run",
            "--url",
            f"http://127.0.0.1:{port}/",
            "--",
            "sh",
            "-ec",
            "/ms-playwright/chromium-1223/chrome-linux64/chrome "
            "--headless --no-sandbox --disable-dev-shm-usage --dump-dom "
            '"$PLAYWRIGHT_BASE_URL" > browser-dom.txt; '
            "grep -F devxkit-playwright-e2e-ok browser-dom.txt",
        ],
    )
    assert result.exit_code == 0, result.output
    assert MARKER.decode() in (tmp_path / "browser-dom.txt").read_text()
    assert "loopback bridge cleaned up" in result.stdout
