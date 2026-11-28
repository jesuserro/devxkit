"""Ephemeral TCP bridge from a Docker-reachable bind to a loopback service."""

from __future__ import annotations

import select
import socket
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass


@dataclass(frozen=True)
class BridgeInfo:
    bind_host: str
    listen_port: int
    target_host: str
    target_port: int

    @property
    def endpoint(self) -> tuple[str, int]:
        return (self.bind_host, self.listen_port)


def candidate_bind_hosts() -> list[str]:
    """Bind hosts for the temporary loopback bridge.

    Docker Desktop ``host-gateway`` may resolve to an address distinct from the
    WSL ``eth0`` IP (observed: ``192.168.65.254`` vs ``172.x``). Binding only to
    the eth0 address then fails for ``http://hostmachine:<port>``.

    E2E on this stack validated ``0.0.0.0`` as the portable bind that accepts
    host-gateway traffic while the origin service remains on ``127.0.0.1``.
    The listener exists only for the duration of ``devxkit playwright run``.
    """
    return ["0.0.0.0"]


class _BridgeServer:
    def __init__(self, bind_host: str, target_host: str, target_port: int) -> None:
        self._bind_host = bind_host
        self._target_host = target_host
        self._target_port = target_port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((bind_host, 0))
        self._sock.listen(64)
        self._sock.settimeout(1.0)
        self.listen_port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._serve,
            name="devxkit-playwright-bridge",
            daemon=True,
        )
        self._clients: list[threading.Thread] = []

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with suppress(OSError):
            self._sock.close()
        self._thread.join(timeout=2.0)
        for client in list(self._clients):
            client.join(timeout=1.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                client, _addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            worker = threading.Thread(
                target=self._relay,
                args=(client,),
                name="devxkit-playwright-bridge-client",
                daemon=True,
            )
            self._clients.append(worker)
            worker.start()

    def _relay(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            upstream = socket.create_connection(
                (self._target_host, self._target_port),
                timeout=5.0,
            )
            sockets = [client, upstream]
            while not self._stop.is_set():
                readable, _, _ = select.select(sockets, [], [], 0.5)
                if not readable:
                    continue
                for src in readable:
                    dst = upstream if src is client else client
                    data = src.recv(65536)
                    if not data:
                        return
                    dst.sendall(data)
        except OSError:
            return
        finally:
            for sock in (client, upstream):
                if sock is None:
                    continue
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                with suppress(OSError):
                    sock.close()


def open_loopback_bridge(
    *,
    target_host: str,
    target_port: int,
    bind_hosts: list[str] | None = None,
) -> tuple[BridgeInfo, _BridgeServer]:
    """Bind the first workable host from ``bind_hosts`` and start the relay."""
    errors: list[str] = []
    for host in bind_hosts or candidate_bind_hosts():
        try:
            server = _BridgeServer(host, target_host, target_port)
        except OSError as exc:
            errors.append(f"{host}: {exc}")
            continue
        server.start()
        info = BridgeInfo(
            bind_host=host,
            listen_port=server.listen_port,
            target_host=target_host,
            target_port=target_port,
        )
        return info, server
    detail = "; ".join(errors) or "no candidates"
    raise OSError(f"unable to bind loopback bridge: {detail}")


@contextmanager
def loopback_bridge(
    *,
    target_host: str = "127.0.0.1",
    target_port: int,
    bind_hosts: list[str] | None = None,
) -> Generator[BridgeInfo, None, None]:
    """Context manager: start bridge, yield info, always stop and close sockets."""
    info, server = open_loopback_bridge(
        target_host=target_host,
        target_port=target_port,
        bind_hosts=bind_hosts,
    )
    try:
        yield info
    finally:
        server.stop()


def port_is_listening(host: str, port: int, *, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
