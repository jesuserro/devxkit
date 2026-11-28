"""Fast, local and read-only checks for the dotfiles repository."""

import shutil
import subprocess
from pathlib import Path

from .models import CheckResult, CheckState

TOOLS = ("chezmoi", "sops", "mise", "make", "bats")
REQUIRED_REPO_PATHS = (Path("Makefile"), Path("tools/devxkit/pyproject.toml"), Path("bin/devxkit"))


def _check_root(root: Path) -> CheckResult:
    missing = [str(path) for path in REQUIRED_REPO_PATHS if not (root / path).is_file()]
    if missing:
        return CheckResult(
            name="dotfiles-root",
            state=CheckState.FAIL,
            message=f"Dotfiles root is missing required files: {', '.join(missing)}",
        )
    return CheckResult(
        name="dotfiles-root",
        state=CheckState.OK,
        message=f"Dotfiles root looks valid: {root.resolve()}",
    )


def _check_tools() -> tuple[list[CheckResult], str | None]:
    results: list[CheckResult] = []
    chezmoi_path: str | None = None
    for tool in TOOLS:
        path = shutil.which(tool)
        if path is None:
            message = f"{tool} not found in PATH"
            if tool == "chezmoi":
                message += "; source alignment cannot be checked"
            results.append(
                CheckResult(
                    name=f"tool-{tool}",
                    state=CheckState.WARN,
                    message=message,
                )
            )
            continue
        results.append(
            CheckResult(
                name=f"tool-{tool}",
                state=CheckState.OK,
                message=f"{tool} found: {path}",
            )
        )
        if tool == "chezmoi":
            chezmoi_path = path
    return results, chezmoi_path


def _check_age_key(home: Path) -> CheckResult:
    age_key_path = home / ".config" / "sops" / "age" / "keys.txt"
    if age_key_path.is_file():
        return CheckResult(
            name="age-key-path",
            state=CheckState.OK,
            message="Age key path exists",
            detail=str(age_key_path),
        )
    return CheckResult(
        name="age-key-path",
        state=CheckState.WARN,
        message="Age key path is missing",
        detail=str(age_key_path),
    )


def _normalize_path(path: str | Path) -> Path | None:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return None


def _check_chezmoi_source(root: Path, chezmoi_path: str) -> CheckResult:
    try:
        completed = subprocess.run(
            [chezmoi_path, "source-path"],
            capture_output=True,
            check=False,
            shell=False,
            text=True,
        )
    except OSError:
        return CheckResult(
            name="chezmoi-source-path",
            state=CheckState.WARN,
            message="chezmoi source-path failed; source alignment cannot be checked",
            detail="command: chezmoi source-path\nexit_code: unavailable",
        )

    if completed.returncode != 0:
        return CheckResult(
            name="chezmoi-source-path",
            state=CheckState.WARN,
            message="chezmoi source-path failed; source alignment cannot be checked",
            detail=f"command: chezmoi source-path\nexit_code: {completed.returncode}",
        )

    raw_source = completed.stdout.strip()
    if not raw_source:
        return CheckResult(
            name="chezmoi-source-path",
            state=CheckState.WARN,
            message="chezmoi source-path returned no path; source alignment cannot be checked",
            detail="command: chezmoi source-path",
        )

    expected = _normalize_path(root)
    actual = _normalize_path(raw_source)
    if expected is None or actual is None:
        return CheckResult(
            name="chezmoi-source-path",
            state=CheckState.WARN,
            message=(
                "chezmoi source-path could not be normalized; source alignment cannot be checked"
            ),
            detail="command: chezmoi source-path",
        )

    path_detail = f"expected: {expected}\nactual:   {actual}"
    if actual == expected:
        return CheckResult(
            name="chezmoi-source-path",
            state=CheckState.OK,
            message="Chezmoi source path is aligned",
            detail=path_detail,
        )
    return CheckResult(
        name="chezmoi-source-path",
        state=CheckState.WARN,
        message="Chezmoi source path is not aligned with this dotfiles checkout",
        detail=(
            f"{path_detail}\n"
            "risk: chezmoi may apply templates from a different source tree "
            "than the one being edited\n"
            "next: inspect manually before running chezmoi apply\n"
            "note: `devxkit dotfiles update --apply --yes` uses "
            "`chezmoi --source <detected checkout>` explicitly and is safe "
            "against this global source mismatch for scripts apply"
        ),
    )


def collect_checks(root: Path, home: Path) -> list[CheckResult]:
    """Collect local readiness checks without reading secret contents."""
    results = [_check_root(root)]
    tool_results, chezmoi_path = _check_tools()
    results.extend(tool_results)
    results.append(_check_age_key(home))
    if chezmoi_path is not None:
        results.append(_check_chezmoi_source(root, chezmoi_path))
    return results
