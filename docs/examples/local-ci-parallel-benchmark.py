"""Measure sequential and bounded execution of one synthetic committed contract."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from devxkit.ci import runner
from devxkit.ci.observe import observe

CONTRACT = """
[project]
name = "parallel-benchmark"

[devxkit.agent.validation]
commands = ["sleep 0.45", "sleep 0.45", "sleep 0.45", "sleep 0.45", "sleep 0.45", "sleep 0.45"]

[devxkit.agent.validation.parallel]
max_parallel = 3
groups = { checks = 2, setup = 1 }
resources = { shared = 1 }
steps = [
  { index = 1, id = "setup", group = "setup", needs = [], resources = [] },
  { index = 2, id = "left", group = "checks", needs = ["setup"], resources = [] },
  { index = 3, id = "right", group = "checks", needs = ["setup"], resources = [] },
  { index = 4, id = "join", group = "checks", needs = ["left", "right"], resources = [] },
  { index = 5, id = "first-user", group = "checks", needs = [], resources = ["shared"] },
  { index = 6, id = "second-user", group = "checks", needs = [], resources = ["shared"] },
]
"""


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        text=True,
    ).strip()


def main() -> None:
    with TemporaryDirectory(prefix="devxkit-ci-benchmark-") as directory:
        base = Path(directory)
        root = base / "repo"
        root.mkdir()
        git(root, "init", "--quiet")
        (root / ".project.toml").write_text(CONTRACT, encoding="utf-8")
        git(root, "add", ".project.toml")
        git(root, "commit", "--quiet", "-m", "Synthetic validation graph")
        head = git(root, "rev-parse", "HEAD")
        evidence = base / "evidence"
        rows: dict[str, list[dict]] = {"sequential": [], "parallel": []}
        for trial in range(3):
            for requested in (False, True) if trial % 2 == 0 else (True, False):
                report = runner.run_ci(root, head, evidence_base=evidence, parallel=requested)
                if report.result != "pass":
                    raise RuntimeError(f"benchmark {report.run_id} returned {report.result}")
                current = observe(report.workspace, evidence, 10, None, None)["current"]
                assert current["run_id"] == report.run_id
                rows[current["execution"]].append(
                    {
                        key: current[key]
                        for key in ("run_id", "wall_seconds", "executed_step_seconds")
                    }
                )
        metrics = {
            execution: {
                metric: median(row[metric] for row in samples)
                for metric in ("wall_seconds", "executed_step_seconds")
            }
            for execution, samples in rows.items()
        }
        print(json.dumps({"head": head, "trials": rows, "medians": metrics}, indent=2))


if __name__ == "__main__":
    main()
