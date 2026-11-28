"""Pure WinGet console parsing and its typed result model."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass

import typer

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SPINNER_ONLY = re.compile(r"^\s*[-\\|/]\s*$")
_BLOCK_PROGRESS = re.compile(r"^\s*[█▒\s]+(?:\d{1,3}%\s*)?$")
_HASH_SEPARATOR = re.compile(r"^\s*[#=]{5,}")
_BYTE_PROGRESS = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:B|KB|MB|GB)\s*/\s*"
    r"\d+(?:\.\d+)?\s*(?:B|KB|MB|GB)",
    re.IGNORECASE,
)
_PERCENT_ONLY = re.compile(r"^\s*\d{1,3}%\s*$")
_EVENT_LINE = re.compile(
    r"(?:Updating (?:all sources|source)|"
    r"Actualizando (?:todos los or[ií]genes|origen)|Done|Listo|Encontrado|Found|"
    r"Descargando|Downloading|El hash del instalador se verific[oó] correctamente|"
    r"Installer hash|Iniciando instalaci[oó]n|Installing|"
    r"Iniciando la desinstalaci[oó]n|Uninstalling|Instalado correctamente|"
    r"Se instal[oó] correctamente|Successfully installed|Successfully updated|"
    r"Error|failed|exit code|c[oó]digo de salida|"
    r"actualizaciones disponibles|upgrades available)",
    re.IGNORECASE,
)
_EXPLICIT_UPGRADE_COUNT = re.compile(
    r"^\s*(\d+)\s+(?:upgrades?|actualizaci[oó]n(?:es)?)\s+"
    r"(?:available|disponible(?:s)?)",
    re.IGNORECASE,
)
_TABLE_SEPARATOR = re.compile(r"^-{3,}$")
_NO_PACKAGES = re.compile(
    r"^(?:No installed package found|No se encontr[oó]|No hay actualizaciones)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WinGetConsoleResult:
    """Deterministic result of parsing one captured WinGet console payload."""

    filtered_text: str
    event_lines: tuple[str, ...]
    upgrade_count: int

    def as_json_object(self) -> dict[str, object]:
        """Return the narrow JSON shape consumed by the PowerShell adapter."""
        return {
            "filtered_text": self.filtered_text,
            "event_lines": list(self.event_lines),
            "upgrade_count": self.upgrade_count,
        }


def _normalized_lines(text: str) -> list[str]:
    return text.replace("\r", "\n").split("\n")


def _without_ansi(line: str) -> str:
    return _ANSI_ESCAPE.sub("", line).rstrip()


def _is_progress_noise(line: str) -> bool:
    return bool(
        not line.strip()
        or _SPINNER_ONLY.search(line)
        or _BLOCK_PROGRESS.search(line)
        or _HASH_SEPARATOR.search(line)
        or _BYTE_PROGRESS.search(line)
        or _PERCENT_ONLY.search(line)
    )


def filter_console_text(text: str) -> str:
    """Remove progress-only noise while preserving meaningful line order."""
    if not text.strip():
        return ""
    return "\n".join(
        line
        for raw_line in _normalized_lines(text)
        if not _is_progress_noise(line := _without_ansi(raw_line))
    )


def select_event_lines(text: str) -> tuple[str, ...]:
    """Select the localized allow-list used for live console presentation."""
    if not text.strip():
        return ()
    return tuple(
        line
        for raw_line in _normalized_lines(text)
        if (line := _without_ansi(raw_line))
        and not _is_progress_noise(line)
        and _EVENT_LINE.search(line)
    )


def parse_upgrade_count(text: str) -> int:
    """Parse an explicit localized count, or fall back to table row count."""
    if not text.strip():
        return 0

    lines = _normalized_lines(text)
    for raw_line in lines:
        if match := _EXPLICIT_UPGRADE_COUNT.search(raw_line):
            return int(match.group(1))

    after_separator = False
    count = 0
    for raw_line in lines:
        line = raw_line.strip()
        if _TABLE_SEPARATOR.search(line):
            after_separator = True
            continue
        if not after_separator or not line:
            continue
        if _NO_PACKAGES.search(line):
            break
        count += 1
    return count


def parse_console_text(text: str) -> WinGetConsoleResult:
    """Return all deterministic console parsing outputs in one pass boundary."""
    return WinGetConsoleResult(
        filtered_text=filter_console_text(text),
        event_lines=select_event_lines(text),
        upgrade_count=parse_upgrade_count(text),
    )


def winget_console() -> None:
    """Read captured WinGet text on stdin and emit one JSON result document."""
    result = parse_console_text(sys.stdin.read())
    typer.echo(json.dumps(result.as_json_object(), ensure_ascii=False))
