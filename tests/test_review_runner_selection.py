"""Private consumers can send the Claude review and the commit audit to their own runner."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
RUNNER_JOBS = (
    ("claude-code-review.yml", "check-enabled"),
    ("claude-code-review.yml", "claude-review"),
    ("claude-code-review.yml", "skipped"),
    ("commit-evidence-audit.yml", "audit"),
)


def jobs(filename: str) -> dict:
    return yaml.load(
        (WORKFLOWS / filename).read_bytes(), Loader=yaml.BaseLoader
    )["jobs"]


def selected_runner(expression: str, *, private: object, variable: str) -> object:
    """Evaluate `a && b || c`. GitHub and Python both return the deciding operand."""
    match = re.fullmatch(r"\$\{\{ (.+) \}\}", expression)
    assert match is not None, expression
    source = (
        match[1]
        .replace("github.event.repository.private", "private")
        .replace("vars.REVIEW_RUNNER", "variable")
        .replace("&&", "and")
        .replace("||", "or")
    )
    return eval(  # noqa: S307 - the input is this repository's own workflow
        source, {"__builtins__": {}}, {"private": private, "variable": variable}
    )


def test_the_listed_jobs_are_every_job_of_both_workflows():
    assert {
        (filename, job)
        for filename in ("claude-code-review.yml", "commit-evidence-audit.yml")
        for job in jobs(filename)
    } == set(RUNNER_JOBS)


@pytest.mark.parametrize(("filename", "job"), RUNNER_JOBS)
@pytest.mark.parametrize(
    ("private", "variable", "expected"),
    (
        (True, "example-review", "example-review"),
        (True, "", "ubuntu-latest"),
        (False, "example-review", "ubuntu-latest"),
        (False, "", "ubuntu-latest"),
        (None, "example-review", "ubuntu-latest"),
    ),
)
def test_only_a_private_repository_with_the_variable_leaves_ubuntu_latest(
    filename, job, private, variable, expected,
):
    expression = jobs(filename)[job]["runs-on"]
    assert selected_runner(expression, private=private, variable=variable) == expected


@pytest.mark.parametrize(("filename", "job"), RUNNER_JOBS)
def test_every_run_step_names_its_shell(filename, job):
    unnamed = [
        step.get("name")
        for step in jobs(filename)[job]["steps"]
        if "run" in step and step.get("shell") != "bash"
    ]
    assert unnamed == []


def test_no_other_workflow_reads_the_runner_variable():
    readers = {
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if "REVIEW_RUNNER" in path.read_text(encoding="utf-8")
    }
    assert readers == {"claude-code-review.yml", "commit-evidence-audit.yml"}
