"""Environment and binary discovery for the Playwright facade."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ToolingStatus:
    docker_path: str | None
    playwright_docker_path: str | None
    is_wsl: bool

    @property
    def docker_ok(self) -> bool:
        return bool(self.docker_path)

    @property
    def playwright_docker_ok(self) -> bool:
        return bool(self.playwright_docker_path)


def detect_wsl(proc_version: str | None = None) -> bool:
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    path = Path("/proc/version")
    try:
        text = proc_version if proc_version is not None else path.read_text(encoding="utf-8")
    except OSError:
        return False
    return "microsoft" in text.lower() or "wsl" in text.lower()


def locate_docker() -> str | None:
    return shutil.which("docker")


def locate_playwright_docker() -> str | None:
    found = shutil.which("playwright-docker")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "playwright-docker"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def inspect_tooling() -> ToolingStatus:
    return ToolingStatus(
        docker_path=locate_docker(),
        playwright_docker_path=locate_playwright_docker(),
        is_wsl=detect_wsl(),
    )
