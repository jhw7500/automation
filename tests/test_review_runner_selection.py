"""Private consumers can send the Claude review, the commit audit and the chat to their own runner."""

from __future__ import annotations

import json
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
    ("claude.yml", "check-enabled"),
    ("claude.yml", "classify-request"),
    ("claude.yml", "claude"),
    ("claude.yml", "skipped"),
)
RUNNER_WORKFLOWS = {filename for filename, _ in RUNNER_JOBS}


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


def test_the_listed_jobs_are_every_job_with_a_runner_of_its_own():
    assert {
        (filename, job)
        for filename in RUNNER_WORKFLOWS
        for job, definition in jobs(filename).items()
        if "uses" not in definition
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
    assert readers == RUNNER_WORKFLOWS


def chat_condition(job: str, event_name: str, event: dict) -> bool:
    """Evaluate one `if` of claude.yml for one event, with the route already interactive."""

    def field(path: str) -> str:
        value: object = event
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        return value if isinstance(value, str) else ""

    def contains(search: object, item: str) -> bool:
        if isinstance(search, list):
            return item.lower() in [entry.lower() for entry in search]
        return item.lower() in str(search).lower()

    source = jobs("claude.yml")[job]["if"]
    source = re.sub(r"github\.event\.([a-z_.]+)", r'field("\1")', source)
    for expression, python in (
        ("github.event_name", "event_name"),
        ("needs.classify-request.outputs.route", "'interactive'"),
        ("&&", " and "), ("||", " or "), ("!startsWith", "not startsWith"),
    ):
        source = source.replace(expression, python)
    return bool(eval(  # noqa: S307 - the input is this repository's own workflow
        f"({source})",
        {"__builtins__": {}},
        {
            "field": field, "contains": contains, "event_name": event_name,
            "fromJson": json.loads,
            "startsWith": lambda text, prefix: text.lower().startswith(prefix.lower()),
        },
    ))


OWNER = {"author_association": "OWNER"}
MENTIONING_ISSUE = {"title": "@claude", "body": "@claude", **OWNER}
CHAT_EVENTS = (
    ("issue_comment", {"comment": {"body": "@claude why?", **OWNER}}, True),
    ("issue_comment", {"comment": {"body": "ask @Claude", **OWNER}}, True),
    ("issue_comment", {"comment": {"body": "@codex review", **OWNER}}, False),
    ("issue_comment",
     {"comment": {"body": "done", **OWNER}, "issue": MENTIONING_ISSUE}, False),
    ("pull_request_review_comment", {"comment": {"body": "@claude", **OWNER}}, True),
    ("pull_request_review_comment", {"comment": {"body": "nit", **OWNER}}, False),
    ("pull_request_review", {"review": {"body": "@claude", **OWNER}}, True),
    ("pull_request_review", {"review": {"body": None, **OWNER}}, False),
    ("issues", {"issue": {"title": "@claude", "body": None, **OWNER}}, True),
    ("issues", {"issue": {"title": "bug", "body": "@claude", **OWNER}}, True),
    ("issues", {"issue": {"title": "bug", "body": "claude", **OWNER}}, False),
    ("workflow_dispatch", {}, False),
)


@pytest.mark.parametrize(("event_name", "event", "mentioned"), CHAT_EVENTS)
def test_only_a_mention_starts_the_chat_and_every_answered_event_passes(
    event_name, event, mentioned,
):
    assert chat_condition("check-enabled", event_name, event) is mentioned
    assert chat_condition("claude", event_name, event) is mentioned


def test_a_managed_rollout_request_passes_the_mention_filter_but_not_the_chat():
    body = "@claude managed rollout review for PR 1\n"
    event = {"comment": {"body": body, **OWNER}}
    assert chat_condition("check-enabled", "issue_comment", event)
    assert not chat_condition("claude", "issue_comment", event)


def test_a_skipped_filter_job_skips_every_other_chat_job():
    for name, job in jobs("claude.yml").items():
        if name == "check-enabled":
            continue
        assert "check-enabled" in job["needs"], name
        assert not re.search(r"\b(always|cancelled|failure)\(", job["if"]), name


def test_a_stuck_chat_leaves_the_shared_runner_within_an_hour():
    assert jobs("claude.yml")["claude"]["timeout-minutes"] == "60"
