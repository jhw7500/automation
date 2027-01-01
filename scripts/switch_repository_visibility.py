#!/usr/bin/env python3
"""Check where a repository's jobs run, or make it private or public in a safe order (issue #311).

Run it on the server that holds the runners, as the user who owns their services. ``check`` only
reads. ``private`` and ``public`` print their plan, and change something only when ``--confirm``
repeats the repository's full name. A step that is already done is left out, so a run that stopped
is continued by the same command. Nothing here makes a repository public to undo a failure.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.workflow_fleet_git import OWNER  # noqa: E402

REVIEW_VARIABLE = "REVIEW_RUNNER"
# These callers start on every pull request or comment, and have no job for the own runner.
REVIEWERS_TO_TURN_OFF = re.compile(r"(?:gemini|opencode)[a-z-]*\.ya?ml")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
POLL_SECONDS = 5
# A service registers its next runner up to about 30 seconds after a job, so one reading of an
# empty list proves nothing.
QUIET_SECONDS = 60
ONLINE_SECONDS = 120

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_OWN_RUNNER = re.compile(
    r"\$\{\{\s*github\.event\.repository\.private\s*&&\s*vars\.([A-Za-z_][A-Za-z0-9_]*)"
    r"\s*\|\|\s*'[^']*'\s*\}\}"
)
_HOSTED = re.compile(r"(?:ubuntu|windows|macos)-[A-Za-z0-9.-]+")
_CALL = re.compile(r"([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/(\.github/workflows/[^/@]+)@(.+)")


class SwitchError(RuntimeError):
    """A fact could not be read or a step failed; nothing after it was done."""


class NotFound(SwitchError):
    """GitHub answered 404."""


class UnclearWorkflow(SwitchError):
    """A workflow file does not say where its jobs run."""


@dataclass(frozen=True)
class Workflow:
    """One workflow file, the events that start it, and where its jobs run while private."""

    file: str
    active: bool
    events: tuple[str, ...]
    places: frozenset[tuple[str, str]]

    def runs(self, kind: str) -> bool:
        return any(place == kind for place, _ in self.places)


@dataclass(frozen=True)
class Runner:
    name: str
    online: bool
    busy: bool
    labels: frozenset[str]


@dataclass(frozen=True)
class Service:
    variable: str
    label: str
    unit: str


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SwitchError(f"{args[0]} did not run: {exc}") from exc


def _gh(*args: str) -> str:
    result = _run(["gh", *args])
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines() or ["no message"]
        error = NotFound if "(HTTP 404)" in result.stderr else SwitchError
        raise error(f"gh {' '.join(args)}: {lines[-1]}")
    return result.stdout


def _json(*args: str) -> Any:
    try:
        return json.loads(_gh(*args))
    except ValueError as exc:
        raise SwitchError(f"gh {' '.join(args)}: malformed answer") from exc


class Repository:
    def __init__(self, name: str) -> None:
        self.name = name
        self.slug = f"{OWNER}/{name}"
        self._places: dict[tuple[str, str, str], frozenset[tuple[str, str]]] = {}

    def about(self) -> dict:
        data = _json("api", f"repos/{self.slug}")
        if not isinstance(data, dict) or not isinstance(data.get("private"), bool):
            raise SwitchError(f"{self.slug}: GitHub did not say whether it is private")
        return data

    def _list(self, path: str, key: str | None = None) -> list[dict]:
        separator = "&" if "?" in path else "?"
        pages = _json(
            "api", "--paginate", "--slurp", f"repos/{self.slug}/{path}{separator}per_page=100"
        )
        try:
            return [item for page in pages for item in (page[key] if key else page)]
        except (KeyError, TypeError) as exc:
            raise SwitchError(f"{self.slug}: malformed list of {path}") from exc

    def variables(self) -> dict[str, str]:
        listed = self._list("actions/variables", "variables")
        return {item["name"]: item["value"] for item in listed}

    def runners(self) -> list[Runner]:
        return [
            Runner(
                item["name"], item["status"] == "online", bool(item["busy"]),
                frozenset(label["name"] for label in item["labels"]),
            )
            for item in self._list("actions/runners", "runners")
        ]

    def unfinished_runs(self) -> int:
        """Count the listed runs: `total_count` of a status can stay above an empty list."""
        found = {}
        for query in ("", *(f"status={status}&" for status in UNFINISHED)):
            data = _json("api", f"repos/{self.slug}/actions/runs?{query}per_page=100")
            try:
                found.update({run["id"]: run["status"] for run in data["workflow_runs"]})
            except (KeyError, TypeError) as exc:
                raise SwitchError(f"{self.slug}: malformed list of runs") from exc
        return sum(status != "completed" for status in found.values())

    def outside_pull_requests(self) -> list[int]:
        return [
            item["number"] for item in self._list("pulls?state=open")
            if (item["head"]["repo"] or {}).get("full_name") != self.slug
        ]

    def branch_rules(self) -> tuple[int, int]:
        return len(self._list("rulesets")), len(self._list("branches?protected=true"))

    def workflows(self) -> list[Workflow]:
        found = []
        for item in self._list("actions/workflows", "workflows"):
            path, active = item["path"], item["state"] == "active"
            file = path.rsplit("/", 1)[-1]
            if not path.startswith(".github/workflows/"):
                found.append(Workflow(file, active, ("GitHub",), frozenset({("unknown", path)})))
                continue
            events = ("unknown",)
            try:
                events = _events(self._document(self.slug, "", path))
                places = self._job_places(self.slug, "", path)
            except UnclearWorkflow as exc:
                places = frozenset({("unknown", str(exc))})
            found.append(Workflow(file, active, events, places))
        return sorted(found, key=lambda workflow: workflow.file)

    def _document(self, slug: str, ref: str, path: str) -> dict:
        place = f"{slug}/{path} at {ref or 'the default branch'}"
        try:
            document = yaml.safe_load(_gh(
                "api", "-H", "Accept: application/vnd.github.raw+json",
                f"repos/{slug}/contents/{path}" + (f"?ref={ref}" if ref else ""),
            ))
        except NotFound as exc:
            raise UnclearWorkflow(f"no {place}") from exc
        except yaml.YAMLError as exc:
            raise UnclearWorkflow(f"{place} is not YAML") from exc
        if not isinstance(document, dict) or not isinstance(document.get("jobs"), dict):
            raise UnclearWorkflow(f"{place} has no jobs")
        return document

    def _job_places(
        self, slug: str, ref: str, path: str, depth: int = 0
    ) -> frozenset[tuple[str, str]]:
        """Follow shared workflows at the pin of their caller, as GitHub does."""
        key = (slug, ref, path)
        if key not in self._places:
            places: set[tuple[str, str]] = set()
            for job in self._document(slug, ref, path)["jobs"].values():
                uses = job.get("uses") if isinstance(job, dict) else None
                call = _CALL.fullmatch(uses) if isinstance(uses, str) else None
                if depth > 9:
                    places.add(("unknown", "too many nested workflows"))
                elif isinstance(uses, str) and uses.startswith(("./", "$/")):
                    places |= self._job_places(slug, ref, uses[2:], depth + 1)
                elif call:
                    places |= self._job_places(call[1], call[3], call[2], depth + 1)
                elif uses is not None:
                    places.add(("unknown", str(uses)))
                else:
                    places.add(place_of(job.get("runs-on") if isinstance(job, dict) else None))
            self._places[key] = frozenset(places)
        return self._places[key]


def _events(document: dict) -> tuple[str, ...]:
    """Events that start the workflow by themselves. YAML 1.1 reads the key `on` as true."""
    events = document.get("on", document.get(True))
    names = [events] if isinstance(events, str) else list(events or ())
    return tuple(sorted(set(names) - {"workflow_call", "workflow_dispatch"}))


def place_of(runs_on: object) -> tuple[str, str]:
    labels = [runs_on] if isinstance(runs_on, str) else runs_on
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        return "unknown", "runs-on"
    own = _OWN_RUNNER.fullmatch(labels[0].strip()) if len(labels) == 1 else None
    if own:
        return "variable", own[1]
    text = ",".join(labels)
    if "${{" in text:
        return "unknown", text
    return ("hosted" if any(_HOSTED.fullmatch(label) for label in labels) else "label"), text


def services_of(
    name: str, workflows: list[Workflow], variables: dict[str, str]
) -> tuple[list[Service], list[str]]:
    """The services that the workflows need, and why one of them cannot be told."""
    services, problems = [], []
    needed = {
        detail for workflow in workflows if workflow.active
        for place, detail in workflow.places if place == "variable"
    }
    for variable in sorted(needed):
        value = variables.get(variable)
        if variable == REVIEW_VARIABLE:
            label = f"review-runner-{name}"
            if value not in (None, label):
                problems.append(f"{variable} is {value!r}, and this command knows only {label!r}")
            services.append(Service(variable, label, f"review-runner@{name}.service"))
        elif value is None:
            problems.append(
                f"{variable} is not set: set it to the label of the repository's own runner, "
                "whose service has the same name"
            )
        elif not _NAME.fullmatch(value):
            problems.append(f"{variable} is {value!r}, which cannot be the name of a service")
        else:
            services.append(Service(variable, value, f"{value}.service"))
    return services, problems


def _up(unit: str) -> bool:
    """Between two jobs the service waits for its restart, which systemd calls activating."""
    state = _run(["systemctl", "--user", "is-active", unit]).stdout.strip()
    return state in ("active", "activating")


def _enabled(unit: str) -> bool:
    return _run(["systemctl", "--user", "is-enabled", unit]).stdout.strip() == "enabled"


def _installed(unit: str) -> bool:
    return _run(["systemctl", "--user", "cat", unit]).returncode == 0


def _systemctl(*args: str) -> None:
    result = _run(["systemctl", "--user", *args])
    if result.returncode != 0:
        raise SwitchError(f"systemctl --user {' '.join(args)}: {result.stderr.strip()}")


def _still_on(workflows: list[Workflow]) -> list[str]:
    return [
        workflow.file for workflow in workflows
        if workflow.active and workflow.events and workflow.runs("hosted")
        and REVIEWERS_TO_TURN_OFF.fullmatch(workflow.file)
    ]


def _describe(workflow: Workflow) -> str:
    words = {"variable": "own runner from", "label": "runner labelled", "hosted": "GitHub-hosted",
             "unknown": "unknown:"}
    return "; ".join(f"{words[place]} {detail}" for place, detail in sorted(workflow.places))


def _report_workflows(workflows: list[Workflow]) -> None:
    for workflow in workflows:
        if workflow.active and workflow.events:
            events = ", ".join(workflow.events)
            print(f"WORKFLOW {workflow.file} ({events}): {_describe(workflow)}")


def _report_hosted(workflows: list[Workflow]) -> None:
    turned_off = _still_on(workflows)
    for workflow in workflows:
        if workflow.active and workflow.events and workflow.file not in turned_off:
            if workflow.runs("hosted"):
                print(f"NOTE {workflow.file} uses the account's GitHub-hosted minutes "
                      "while private")
            elif workflow.runs("unknown"):
                print(f"NOTE {workflow.file}: this command cannot tell where its jobs run")


def check(repository: Repository) -> int:
    private = repository.about()["private"]
    workflows, variables = repository.workflows(), repository.variables()
    runners = repository.runners()
    services, problems = services_of(repository.name, workflows, variables)
    print(f"REPOSITORY {repository.slug}: {'private' if private else 'public'}")
    _report_workflows(workflows)
    for runner in runners:
        state = ("online" if runner.online else "offline") + (", busy" if runner.busy else "")
        print(f"RUNNER {runner.name} ({', '.join(sorted(runner.labels))}): {state}")
    todo = []
    for service in services:
        up, enabled = _up(service.unit), _enabled(service.unit)
        value = variables.get(service.variable, "not set")
        print(f"SERVICE {service.unit}: {'running' if up else 'stopped'}, "
              f"{'enabled' if enabled else 'not enabled'}; {service.variable}={value}")
        if not private:
            if up:
                todo.append(f"stop {service.unit}: the repository is public")
            continue
        if service.variable not in variables:
            todo.append(f"set {service.variable}: jobs use the account's GitHub-hosted minutes")
        if not up or not enabled:
            todo.append(f"start and enable {service.unit}: jobs wait for it")
        elif not any(runner.online and service.label in runner.labels for runner in runners):
            print(f"NOTE no runner labelled {service.label} is online now. Between two jobs this "
                  "is normal: check again in a minute")
    if private:
        todo += problems
        todo += [
            f"turn off {file}: it starts on GitHub-hosted runners" for file in _still_on(workflows)
        ]
        _report_hosted(workflows)
    else:
        todo += [
            f"remove runner {runner.name}: the repository is public, so a pull request from "
            "outside can name its label" for runner in runners
        ]
    for line in todo:
        print(f"TODO {line}")
    print(f"SUMMARY todo={len(todo)}")
    return 1 if todo else 0


def _blocked(problems: list[str]) -> bool:
    for problem in problems:
        print(f"BLOCKED {problem}")
    return bool(problems)


def _plan(steps: list[str], confirmed: bool, slug: str, action: str) -> None:
    for number, step in enumerate(steps, 1):
        print(f"PLAN {number}. {step}")
    if not steps:
        print("PLAN nothing is left to do")
    elif not confirmed:
        print(f"Nothing was changed. To do this, add --confirm {slug} to `{action}`")


def _set_private(repository: Repository, private: bool) -> None:
    value = "true" if private else "false"
    _gh("api", "-X", "PATCH", f"repos/{repository.slug}", "-F", f"private={value}", "--silent")
    if repository.about()["private"] is not private:
        raise SwitchError(f"{repository.slug}: GitHub accepted the change but did not make it")
    print(f"DONE the repository is {'private' if private else 'public'}")


def _unfinished_message(count: int) -> str:
    return f"{count} runs are not finished: let them finish or cancel them, then repeat the command"


def make_private(repository: Repository, confirmed: bool) -> int:
    about = repository.about()
    workflows, variables = repository.workflows(), repository.variables()
    services, problems = services_of(repository.name, workflows, variables)
    missing = [service for service in services if service.variable not in variables]
    turn_off = _still_on(workflows)
    stopped = [
        service for service in services
        if not _up(service.unit) or not _enabled(service.unit)
    ]
    problems += [
        f"{service.unit} is not installed on this server"
        for service in stopped if not _installed(service.unit)
    ]
    _report_workflows(workflows)
    _report_hosted(workflows)
    if not about["private"]:
        if count := repository.unfinished_runs():
            problems.append(_unfinished_message(count))
        if numbers := repository.outside_pull_requests():
            listed = ", ".join(f"#{number}" for number in numbers)
            problems.append(f"pull requests from another repository are open: {listed}")
        rulesets, branches = repository.branch_rules()
        print(f"NOTE {rulesets} rulesets and {branches} protected branches: a free plan does not "
              "enforce them in a private repository")
        print(f"NOTE {about['stargazers_count']} stars and {about['subscribers_count']} watchers "
              f"are lost for good, and {about['forks_count']} forks stay public on their own")
    steps = [f"set {service.variable}={service.label}" for service in missing]
    steps += [f"turn off {file} in GitHub" for file in turn_off]
    if not about["private"]:
        steps.append("make the repository private")
    steps += [f"start and enable {service.unit}" for service in stopped]
    _plan(steps, confirmed, repository.slug, "private")
    if _blocked(problems):
        return 1
    if not confirmed:
        return 0

    for service in missing:
        _gh("variable", "set", service.variable, "--repo", repository.slug, "--body", service.label)
        print(f"DONE set {service.variable}={service.label}")
    for file in turn_off:
        _gh("workflow", "disable", file, "--repo", repository.slug)
        print(f"DONE turned off {file}")
    if not about["private"]:
        # A run that started while the repository was public keeps asking for a GitHub-hosted one.
        if count := repository.unfinished_runs():
            raise SwitchError(_unfinished_message(count))
        _set_private(repository, True)
    for service in stopped:
        _systemctl("enable", "--now", service.unit)
        print(f"DONE started {service.unit}")
    _wait_online(repository, services)
    print("Open or update one pull request and see that each of its checks starts and ends")
    return 0


def _wait_online(repository: Repository, services: list[Service]) -> None:
    waiting = {service.label: service.unit for service in services}
    deadline = time.monotonic() + ONLINE_SECONDS
    while True:
        for runner in repository.runners():
            for label in runner.labels & waiting.keys() if runner.online else ():
                print(f"DONE {runner.name} is online")
                del waiting[label]
        if not waiting:
            return
        if time.monotonic() >= deadline:
            units = ", ".join(sorted(waiting.values()))
            raise SwitchError(
                f"no runner came online for {units}. The repository stays as it is and its jobs "
                "wait. See `journalctl --user -u UNIT`, then repeat the command"
            )
        time.sleep(POLL_SECONDS)


def _watch_empty(repository: Repository, settle: bool) -> None:
    """Return only when no runner was registered for QUIET_SECONDS without a break."""
    started = time.monotonic()
    quiet_since = None
    while True:
        names = [runner.name for runner in repository.runners()]
        now = time.monotonic()
        if names:
            # A runner that was just stopped may take a moment to leave the list. One that comes
            # after an empty list has a service that this command did not stop.
            if not settle or quiet_since is not None or now - started >= QUIET_SECONDS:
                raise SwitchError(
                    f"runners are registered: {', '.join(names)}. Stop the service that starts "
                    "them, or remove them in the repository's settings"
                )
        elif quiet_since is None:
            quiet_since = now
        elif now - quiet_since >= QUIET_SECONDS:
            return
        time.sleep(POLL_SECONDS)


def make_public(repository: Repository, confirmed: bool) -> int:
    about = repository.about()
    workflows, variables = repository.workflows(), repository.variables()
    services, _ = services_of(repository.name, workflows, variables)
    to_delete = sorted({REVIEW_VARIABLE, *(item.variable for item in services)} & variables.keys())
    # A run that stopped after it deleted the variables finds the services by their runners.
    units = {f"review-runner@{repository.name}.service", *(item.unit for item in services)}
    units |= {
        f"{label}.service" for runner in repository.runners() for label in runner.labels
        if re.fullmatch(rf"{re.escape(label)}-\d+", runner.name) and _installed(f"{label}.service")
    }
    running = [unit for unit in sorted(units) if _up(unit) or _enabled(unit)]
    steps = [f"delete the variable {name}" for name in to_delete]
    steps += [f"stop and disable {unit}" for unit in running]
    steps.append(f"see that no runner is registered for {QUIET_SECONDS} seconds")
    if about["private"]:
        steps.append("make the repository public, and see the same again")
        print("NOTE everyone can then read the code with its whole history, the issues, the pull "
              "requests and the logs of past Actions runs")
    _plan(steps, confirmed, repository.slug, "public")
    if count := repository.unfinished_runs():
        print(f"NOTE {_unfinished_message(count)}")
    if not confirmed:
        return 0

    for name in to_delete:
        _gh("variable", "delete", name, "--repo", repository.slug)
        print(f"DONE deleted {name}")
    # Without the variables new jobs go to GitHub. The ones that wait for the own runner never end
    # without it, so the services are stopped only after them.
    if count := repository.unfinished_runs():
        raise SwitchError(_unfinished_message(count))
    for unit in running:
        _systemctl("disable", "--now", unit)
        print(f"DONE stopped {unit}")
    _watch_empty(repository, settle=True)
    if about["private"]:
        try:
            _set_private(repository, False)
            _watch_empty(repository, settle=False)
        except Exception as exc:
            try:
                _set_private(repository, True)
            except Exception as second:
                raise SwitchError(
                    f"{repository.slug} MAY BE PUBLIC with a runner: make it private by hand. "
                    f"{exc}; then {second}"
                ) from exc
            raise SwitchError(f"the repository is private again, because {exc}") from exc
    off = [workflow.file for workflow in workflows if not workflow.active]
    for file in off:
        print(f"NOTE {file} stays off. To use it: "
              f"gh workflow enable {file} --repo {repository.slug}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("check", "private", "public"))
    parser.add_argument("repository", help=f"name of a repository of {OWNER}")
    parser.add_argument(
        "--confirm", metavar=f"{OWNER}/NAME", help="do the plan of `private` or `public`"
    )
    args = parser.parse_args(argv)
    if not _NAME.fullmatch(args.repository):
        parser.error("give the repository's name without its owner")
    repository = Repository(args.repository)
    if args.confirm is not None and args.action == "check":
        parser.error("check changes nothing: leave out --confirm")
    if args.confirm not in (None, repository.slug):
        parser.error(f"--confirm must be exactly {repository.slug}")
    try:
        if args.action == "check":
            return check(repository)
        if args.confirm and not (repository.about().get("permissions") or {}).get("admin"):
            raise SwitchError(
                f"this login cannot administer {repository.slug}. A GITHUB_TOKEN or GH_TOKEN in "
                "the environment takes the place of the login that gh keeps"
            )
        action = make_private if args.action == "private" else make_public
        return action(repository, args.confirm is not None)
    except SwitchError as exc:
        print(f"STOPPED {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
