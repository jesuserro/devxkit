"""Host and Docker reachability probes."""

from __future__ import annotations

import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import StrEnum


class Reachability(StrEnum):
    OK = "OK"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class ProbeResult:
    status: Reachability
    detail: str = ""


def probe_http(url: str, *, timeout: float = 2.0) -> ProbeResult:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            code = getattr(response, "status", None) or response.getcode()
            if 200 <= int(code) < 500:
                return ProbeResult(Reachability.OK, f"HTTP {code}")
            return ProbeResult(Reachability.FAIL, f"HTTP {code}")
    except urllib.error.HTTPError as exc:
        if int(exc.code) >= 500:
            return ProbeResult(Reachability.FAIL, f"HTTP {exc.code}")
        return ProbeResult(Reachability.OK, f"HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return ProbeResult(Reachability.FAIL, str(exc))


def probe_tcp(host: str, port: int, *, timeout: float = 1.0) -> ProbeResult:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return ProbeResult(Reachability.OK, "tcp connect")
    except OSError as exc:
        return ProbeResult(Reachability.FAIL, str(exc))


def probe_docker_http(
    *,
    docker_bin: str,
    url: str,
    extra_docker_args: list[str],
    image: str = "mcr.microsoft.com/playwright:v1.60.0-noble",
    timeout: float = 30.0,
) -> ProbeResult:
    """Fetch ``url`` from inside a short-lived container using the same host alias."""
    argv = [
        docker_bin,
        "run",
        "--rm",
        *extra_docker_args,
        image,
        "node",
        "-e",
        (
            "fetch(process.argv[1]).then((r)=>process.exit(r.ok||(r.status<500)?0:1))"
            ".catch((e)=>{console.error(e.cause?.code||e.name, e.cause?.message||e.message);"
            "process.exit(1)})"
        ),
        url,
    ]
    try:
        completed = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
    except FileNotFoundError:
        return ProbeResult(Reachability.FAIL, "docker binary not found")
    except subprocess.TimeoutExpired:
        return ProbeResult(Reachability.FAIL, "docker probe timed out")

    if completed.returncode == 0:
        return ProbeResult(Reachability.OK, "container fetch ok")
    detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
    return ProbeResult(Reachability.FAIL, detail[:400])
