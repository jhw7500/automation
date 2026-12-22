from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from conftest import SHARD_VARIABLE, shard_of


ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = ROOT / ".github" / "workflows" / "test-fleet-tools.yml"


@pytest.mark.parametrize("count", [1, 2, 5, 7])
def test_shards_cover_every_test_exactly_once(count: int) -> None:
    ids = [f"tests/test_x.py::test[{number}]" for number in range(23)]

    parts = [shard_of(ids, f"{index}/{count}") for index in range(1, count + 1)]

    assert sorted(name for part in parts for name in part) == sorted(ids)
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


def test_shards_do_not_depend_on_collection_order() -> None:
    ids = [f"tests/test_x.py::test[{number}]" for number in range(23)]

    assert shard_of(ids, "2/5") == shard_of(ids[::-1], "2/5")


@pytest.mark.parametrize("spec", ["", "/5", "0/5", "6/5", "1", "1/0", "a/5", "1/5 "])
def test_malformed_shard_stops_the_run(spec: str) -> None:
    with pytest.raises(pytest.UsageError):
        shard_of(["a"], spec)


def test_pytest_runs_only_the_selected_shard(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_bytes((ROOT / "tests/conftest.py").read_bytes())
    (tmp_path / "test_x.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('n', range(5))\n"
        "def test_n(n): pass\n",
        encoding="utf-8",
    )

    def run(spec: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=tmp_path,
            env={**os.environ, SHARD_VARIABLE: spec},
            capture_output=True,
            text=True,
            check=False,
        )

    first, second, broken = run("1/2"), run("2/2"), run("3/2")

    assert (first.returncode, second.returncode) == (0, 0)
    assert "3 passed, 2 deselected" in first.stdout
    assert "2 passed, 3 deselected" in second.stdout
    assert broken.returncode == pytest.ExitCode.USAGE_ERROR


def test_fleet_ci_runs_every_shard() -> None:
    workflow = yaml.load(CI_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["pytest"]
    suite = next(
        step for step in job["steps"] if step.get("name") == "Run complete Python suite"
    )
    shards = job["strategy"]["matrix"]["shard"]

    assert shards == [str(index) for index in range(1, len(shards) + 1)]
    assert job["strategy"]["fail-fast"] == "false"
    assert suite == {
        "name": "Run complete Python suite",
        "env": {SHARD_VARIABLE: f"${{{{ matrix.shard }}}}/{len(shards)}"},
        "run": "pytest -q",
    }
