"""Loopback bridge lifecycle tests."""

import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from devxkit.playwright.bridge import loopback_bridge, port_is_listening


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"ok-bridge"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


def test_loopback_bridge_forwards_and_cleans_up() -> None:
    try:
        server = HTTPServer(("127.0.0.1", 0), _Handler)
    except PermissionError:
        pytest.skip("sandbox does not permit loopback sockets")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin_port = int(server.server_address[1])
    listen_port = -1
    bind_host = ""

    try:
        with loopback_bridge(target_port=origin_port, bind_hosts=["127.0.0.1"]) as info:
            listen_port = info.listen_port
            bind_host = info.bind_host
            assert port_is_listening(bind_host, listen_port)
            with urllib.request.urlopen(f"http://127.0.0.1:{listen_port}/", timeout=2) as response:
                assert response.read() == b"ok-bridge"
            with urllib.request.urlopen(f"http://127.0.0.1:{origin_port}/", timeout=2) as response:
                assert response.read() == b"ok-bridge"

        assert listen_port > 0
        assert not port_is_listening(bind_host, listen_port)
        with urllib.request.urlopen(f"http://127.0.0.1:{origin_port}/", timeout=2) as response:
            assert response.read() == b"ok-bridge"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
