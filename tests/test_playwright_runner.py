"""Runner orchestration tests with mocked playwright-docker."""

import socket
import threading
import urllib.request
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.playwright.bridge import port_is_listening
from devxkit.playwright.env import ToolingStatus
from devxkit.playwright.extra_args import split_extra_args
from devxkit.playwright.host_route import ContainerHostRoute
from devxkit.playwright.probe import ProbeResult, Reachability
from devxkit.playwright.runner import RunPlan, prepare_and_run

runner = CliRunner()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"origin"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


def _server_or_skip() -> HTTPServer:
    try:
        return HTTPServer(("127.0.0.1", 0), _Handler)
    except PermissionError:
        pytest.skip("sandbox does not permit loopback sockets")


def test_prepare_and_run_loopback_sets_env_and_cleans_bridge() -> None:
    server = _server_or_skip()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin_port = server.server_address[1]
    captured: dict[str, object] = {}

    def fake_runner(argv: Sequence[str], env: Mapping[str, str]) -> int:
        captured["argv"] = list(argv)
        captured["env"] = dict(env)
        return 0

    tooling = ToolingStatus("/usr/bin/docker", "/tmp/playwright-docker", True)
    try:
        result = prepare_and_run(
            url=f"http://127.0.0.1:{origin_port}/",
            playwright_argv=["npx", "playwright", "test"],
            tooling=tooling,
            existing_extra_args="--network none",
            command_runner=fake_runner,
            bind_hosts=["127.0.0.1"],
            host_route=ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
            probe_container=False,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result.exit_code == 0
    assert result.plan.bridge is not None
    assert result.bridge_port_closed is True
    env = captured["env"]
    assert isinstance(env, dict)
    extra = split_extra_args(str(env["PLAYWRIGHT_DOCKER_EXTRA_ARGS"]))
    assert "--add-host=hostmachine:172.31.189.94" in extra
    assert extra.count("--add-host=hostmachine:172.31.189.94") == 1
    assert "--network" in extra and "none" in extra
    assert str(env["PLAYWRIGHT_BASE_URL"]).startswith("http://hostmachine:")
    assert captured["argv"] == ["/tmp/playwright-docker", "npx", "playwright", "test"]


def test_prepare_and_run_propagates_exit_code() -> None:
    server = _server_or_skip()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin_port = server.server_address[1]
    tooling = ToolingStatus("/usr/bin/docker", "/tmp/playwright-docker", False)

    try:
        result = prepare_and_run(
            url=f"http://127.0.0.1:{origin_port}/",
            playwright_argv=["true"],
            tooling=tooling,
            command_runner=lambda _argv, _env: 42,
            bind_hosts=["127.0.0.1"],
            host_route=ContainerHostRoute("host-gateway", "docker_host_gateway"),
            probe_container=False,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result.exit_code == 42


def test_prepare_and_run_classifies_container_route_failure_and_cleans_bridge() -> None:
    server = _server_or_skip()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin_port = server.server_address[1]
    seen_port = -1

    def capture_plan(plan: RunPlan) -> None:
        nonlocal seen_port
        bridge = plan.bridge
        assert bridge is not None
        seen_port = bridge.listen_port

    try:
        with pytest.raises(RuntimeError, match="Docker container cannot reach"):
            prepare_and_run(
                url=f"http://127.0.0.1:{origin_port}/",
                playwright_argv=["true"],
                tooling=ToolingStatus("/usr/bin/docker", "/tmp/playwright-docker", True),
                command_runner=lambda _argv, _env: pytest.fail("command must not run"),
                bind_hosts=["127.0.0.1"],
                host_route=ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
                container_probe_fn=lambda **_kwargs: ProbeResult(Reachability.FAIL, "ECONNREFUSED"),
                on_plan=capture_plan,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert seen_port > 0
    assert not port_is_listening("127.0.0.1", seen_port)


def test_cli_run_requires_command() -> None:
    result = runner.invoke(app, ["playwright", "run", "--url", "http://127.0.0.1:9"])
    assert result.exit_code == 2
    combined = result.stderr + result.stdout
    assert "playwright-docker command" in combined


def test_ipv6_loopback_origin_is_forwarded_and_bridge_is_cleaned() -> None:
    class IPv6Server(HTTPServer):
        address_family = socket.AF_INET6

    try:
        server = IPv6Server(("::1", 0), _Handler)
    except OSError as exc:
        pytest.skip(f"IPv6 loopback unavailable: {exc}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def fetch_bridge(_argv: Sequence[str], env: Mapping[str, str]) -> int:
        url = env["PLAYWRIGHT_BASE_URL"].replace("hostmachine", "127.0.0.1")
        with urllib.request.urlopen(url, timeout=2) as response:
            assert response.read() == b"origin"
        return 0

    try:
        result = prepare_and_run(
            url=f"http://[::1]:{server.server_port}/",
            playwright_argv=["node", "fetch.js"],
            tooling=ToolingStatus("/usr/bin/docker", "/tmp/playwright-docker", False),
            command_runner=fetch_bridge,
            bind_hosts=["127.0.0.1"],
            probe_container=False,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result.exit_code == 0
    assert result.plan.bridge is not None
    assert result.plan.bridge.target_host == "::1"
    assert result.bridge_port_closed is True
