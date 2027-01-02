#!/usr/bin/env python3
"""Check where a repository's jobs run, or make it private or public in a safe order (issue #311).

Run it on the server that holds the runners, as the user who owns their services. ``check`` only
reads. ``private`` and ``public`` print their plan, and change something only when ``--confirm``
repeats the repository's full name. A step that is already done is left out, so a run that stopped
is continued by the same command. Nothing here makes a repository public to undo a failure.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import re
import signal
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
REVIEWERS_TO_TURN_OFF = re.compile(r"(?:_self-)?(?:gemini|opencode)[a-z-]*\.ya?ml")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
POLL_SECONDS = 5
# A service registers its next runner up to about 30 seconds after a job, so one reading of an
# empty list proves nothing.
QUIET_SECONDS = 60
ONLINE_SECONDS = 120
RECORD_SECONDS = 24 * 60 * 60
ENDING_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_OWN_RUNNER = re.compile(
    r"\$\{\{\s*github\.event\.repository\.private\s*&&\s*vars\.([A-Za-z_][A-Za-z0-9_]*)"
    r"\s*\|\|\s*'[^']*'\s*\}\}"
)
_HOSTED = re.compile(
    r"(?:ubuntu|windows|macos)-(?:latest|slim|\d+(?:\.\d+)?)(?:-(?:arm|intel|large|xlarge|vs\d+))*"
)
_CALL = re.compile(r"([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/(\.github/workflows/[^/@]+)@(.+)")
_UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*\.service")
_UNIT_FACTS = ("Id", "Names", "Description", "LoadState", "ActiveState", "UnitFileState")

Place = tuple[str, str]


class SwitchError(RuntimeError):
    """A fact could not be read or a step failed; nothing after it was done."""


class NotFound(SwitchError):
    """GitHub answered 404."""


class UnclearWorkflow(SwitchError):
    """A workflow file does not say where its jobs run."""


@dataclass(frozen=True)
class Workflow:
    """One workflow file, the events that start it, and where each job runs while private."""

    file: str
    active: bool
    events: tuple[str, ...]
    jobs: tuple[tuple[str, frozenset[Place]], ...]

    @property
    def places(self) -> frozenset[Place]:
        return frozenset().union(*(places for _, places in self.jobs))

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


@dataclass(frozen=True)
class Unit:
    """A user service as systemd reports it."""

    description: str
    installed: bool
    up: bool
    enabled: bool

    @property
    def on(self) -> bool:
        return self.up or self.enabled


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
        self._shared: dict[tuple[str, str, str], frozenset[Place]] = {}

    def about(self) -> dict:
        data = _json("api", f"repos/{self.slug}")
        if not isinstance(data, dict) or not isinstance(data.get("private"), bool):
            raise SwitchError(f"{self.slug}: GitHub did not say whether it is private")
        if data.get("full_name") != self.slug:
            # The names of the services and runners come from this name, so an old one or another
            # spelling finds none of them.
            raise SwitchError(f"GitHub calls {self.slug} {data.get('full_name')!r}: use that name")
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
                found.append(Workflow(file, active, ("GitHub",), _unclear(path)))
                continue
            try:
                document = self._document(self.slug, "", path)
            except UnclearWorkflow as exc:
                found.append(Workflow(file, active, ("unknown",), _unclear(str(exc))))
                continue
            jobs = tuple(
                (str(name), self._places_of(self.slug, "", job))
                for name, job in document["jobs"].items()
            )
            found.append(Workflow(file, active, _events(document), jobs))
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

    def _places_of(self, slug: str, ref: str, job: object, depth: int = 0) -> frozenset[Place]:
        """Where one job runs, through shared workflows at the pin of their caller, as in GitHub.

        A call that cannot be followed is unknown by itself and hides no other job.
        """
        uses = job.get("uses") if isinstance(job, dict) else None
        if uses is None:
            return frozenset({place_of(job.get("runs-on") if isinstance(job, dict) else None)})
        call = _CALL.fullmatch(uses) if isinstance(uses, str) else None
        if isinstance(uses, str) and uses.startswith(("./", "$/")):
            target = (slug, ref, uses[2:])
        elif call:
            target = (call[1], call[3], call[2])
        else:
            return frozenset({("unknown", str(uses))})
        if depth > 9:
            return frozenset({("unknown", "too many nested workflows")})
        if target not in self._shared:
            try:
                jobs = self._document(*target)["jobs"].values()
                self._shared[target] = frozenset().union(
                    *(self._places_of(target[0], target[1], inner, depth + 1) for inner in jobs)
                )
            except UnclearWorkflow as exc:
                self._shared[target] = frozenset({("unknown", str(exc))})
        return self._shared[target]


def _unclear(reason: str) -> tuple[tuple[str, frozenset[Place]], ...]:
    return (("every job", frozenset({("unknown", reason)})),)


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
    # A job goes to a runner that has all of its labels, and a GitHub-hosted one has only this one.
    return ("hosted" if len(labels) == 1 and _HOSTED.fullmatch(labels[0]) else "label"), text


def _review_unit(name: str) -> str:
    return f"review-runner@{name}.service"


def services_of(
    name: str, workflows: list[Workflow], variables: dict[str, str]
) -> tuple[list[Service], dict[str, str]]:
    """The services that the workflows name, and why the service of a variable cannot be told."""
    services, problems = [], {}
    needed = {
        detail for workflow in workflows for place, detail in workflow.places if place == "variable"
    }
    for variable in sorted(needed):
        value = variables.get(variable)
        if variable == REVIEW_VARIABLE:
            label = f"review-runner-{name}"
            if value not in (None, label):
                problems[variable] = (
                    f"{variable} is {value!r}, and this command knows only {label!r}"
                )
            services.append(Service(variable, label, _review_unit(name)))
        elif value is None:
            problems[variable] = (
                f"{variable} is not set: set it to the label of the repository's own runner, "
                "whose service has the same name"
            )
        elif not _NAME.fullmatch(value):
            problems[variable] = f"{variable} is {value!r}, which cannot be the name of a service"
        else:
            services.append(Service(variable, value, f"{value}.service"))
    return services, problems


def _systemctl(*args: str) -> str:
    result = _run(["systemctl", "--user", *args])
    if result.returncode != 0:
        raise SwitchError(f"systemctl --user {' '.join(args[:3])}: {result.stderr.strip()}")
    return result.stdout


def _units(names: Iterable[str]) -> dict[str, Unit]:
    """Read the state of services. A missing answer is an error and never means that one is off."""
    names = sorted(set(names))
    if not names:
        return {}
    answer = _systemctl("show", f"--property={','.join(_UNIT_FACTS)}", "--", *names)
    units = {}
    for name, block in zip(names, answer.strip("\n").split("\n\n")):
        facts = dict(line.partition("=")[::2] for line in block.splitlines())
        # Names holds the aliases too, but puts a name with a backslash in quotes.
        if name not in (facts.get("Id"), *facts.get("Names", "").split()) or not (
            facts.get("LoadState") and facts.get("ActiveState") and "UnitFileState" in facts
        ):
            break
        units[name] = Unit(
            facts.get("Description", ""),
            facts["LoadState"] != "not-found",
            # Between two jobs the service waits for its restart, which systemd calls activating.
            facts["ActiveState"] not in ("inactive", "failed"),
            facts["UnitFileState"].startswith("enabled"),
        )
    if len(units) != len(names):
        raise SwitchError("systemctl --user show did not report the state of every service")
    return units


def _described(name: str) -> dict[str, Unit]:
    """The services on this server whose description says `runner for NAME`, whatever names them."""
    listed = (
        _systemctl("list-unit-files", "--type=service", "--no-legend", "--plain")
        + _systemctl("list-units", "--all", "--type=service", "--no-legend", "--plain")
    )
    names = re.findall(r"^\W*?(\S+\.service)(?=\s|$)", listed, re.M)
    says = re.compile(
        rf"\brunner for (?:{re.escape(OWNER)}/)?{re.escape(name)}"
        r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])",
        re.I,
    )
    units = _units(name for name in names if not name.endswith("@.service"))
    return {name: unit for name, unit in units.items() if says.search(unit.description)}


def _record(name: str) -> Path:
    """Where an unfinished `public` keeps the service of each variable that it deletes."""
    return Path.home() / ".local/state/switch-repository-visibility" / f"{name}.json"


def _recorded(name: str) -> dict[str, str]:
    path = _record(name)
    try:
        # A variable can get another value and lose it again. So an old record tells nothing.
        if time.time() - path.stat().st_mtime > RECORD_SECONDS:
            return {}
        found = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SwitchError(f"{path} cannot be read: {exc}") from exc
    if not isinstance(found, dict) or not all(
        isinstance(unit, str) and _UNIT.fullmatch(unit) for unit in found.values()
    ):
        raise SwitchError(f"{path} is damaged: see which services it names, then remove it")
    return found


def _write_record(name: str, services: dict[str, str]) -> None:
    path = _record(name)
    try:
        if not services:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(services), "utf-8")
        new.replace(path)
    except OSError as exc:
        raise SwitchError(f"{path} cannot be written: {exc}") from exc


def _every_service(
    repository: Repository, workflows: list[Workflow], variables: dict[str, str]
) -> tuple[dict[str, str], dict[str, Unit], list[str]]:
    """The service of each variable, all services to stop, and what can hide another service.

    Only the value of a variable, or the record of an earlier run that deleted it, tells its
    service. Nothing is concluded from the other services that are found by their description.
    """
    services, problems = services_of(repository.name, workflows, variables)
    told = {
        variable: unit for variable, unit in _recorded(repository.name).items()
        if variable not in variables
    }
    told |= {
        service.variable: service.unit for service in services
        if service.variable in variables and service.variable not in problems
    }
    units = _units([_review_unit(repository.name), *told.values()]) | _described(repository.name)
    unknown = [text for variable, text in problems.items() if variable in variables]
    used = {*problems, *(service.variable for service in services)}
    unused = {
        variable: f"{value}.service" for variable, value in variables.items()
        if variable not in used and _NAME.fullmatch(value)
    }
    others = _units(unused.values())
    unknown += [
        f"{variable} names {unit}, which is on, but no workflow of the default branch uses it"
        for variable, unit in sorted(unused.items()) if others[unit].on and unit not in units
    ]
    if empty := used - variables.keys() - told.keys():
        unknown.append(
            f"{', '.join(sorted(empty))} not set: a service that it named before is unknown"
        )
    unknown += [
        f"{unit} of {variable} is not installed on this server"
        for variable, unit in sorted(told.items()) if not units[unit].installed
    ]
    for workflow in workflows:
        for kind, detail in sorted(workflow.places):
            if kind == "unknown" and workflow.events != ("GitHub",):
                unknown.append(f"{workflow.file}: this command cannot tell where its jobs run "
                               f"({detail})")
            elif kind == "label":
                unknown.append(f"{workflow.file}: the service of the runner labelled {detail} is "
                               "unknown")
    return told, units, unknown


def _active(workflows: list[Workflow]) -> list[Workflow]:
    return [workflow for workflow in workflows if workflow.active]


def _still_on(workflows: list[Workflow]) -> list[str]:
    return [
        workflow.file for workflow in workflows
        if workflow.active and workflow.events and workflow.runs("hosted")
        and REVIEWERS_TO_TURN_OFF.fullmatch(workflow.file)
    ]


def _describe(workflow: Workflow) -> str:
    words = {"variable": "own runner from {}", "label": "runner labelled {}",
             "hosted": "GitHub-hosted {}", "unknown": "unknown ({})"}
    jobs: dict[str, list[str]] = {}
    for job, places in workflow.jobs:
        place = " and ".join(words[kind].format(detail) for kind, detail in sorted(places))
        jobs.setdefault(place, []).append(job)
    return "; ".join(f"{', '.join(names)}: {place}" for place, names in jobs.items())


def _report_workflows(workflows: list[Workflow]) -> None:
    for workflow in workflows:
        if workflow.active:
            events = ", ".join(workflow.events) or "by hand or by a call"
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
    if private:
        services, problems = services_of(repository.name, _active(workflows), variables)
        units = _units(service.unit for service in services) | _described(repository.name)
        unknown = list(problems.values())
        named = {service.unit: service.variable for service in services}
    else:
        services = []
        told, units, unknown = _every_service(repository, workflows, variables)
        named = {_review_unit(repository.name): REVIEW_VARIABLE}
        named |= {unit: variable for variable, unit in told.items()}
    print(f"REPOSITORY {repository.slug}: {'private' if private else 'public'}")
    _report_workflows(workflows)
    for runner in runners:
        state = ("online" if runner.online else "offline") + (", busy" if runner.busy else "")
        print(f"RUNNER {runner.name} ({', '.join(sorted(runner.labels))}): {state}")
    for name, unit in units.items():
        reason = (f"{named[name]}={variables.get(named[name], 'not set')}" if name in named
                  else unit.description)
        if name in named or unit.on:
            print(f"SERVICE {name}: {'running' if unit.up else 'stopped'}, "
                  f"{'enabled' if unit.enabled else 'not enabled'}; {reason}")
    if private:
        todo = []
        for service in services:
            unit = units[service.unit]
            if service.variable not in variables:
                todo.append(f"set {service.variable}: jobs use the account's GitHub-hosted minutes")
            if not unit.up or not unit.enabled:
                install = "" if unit.installed else "install, "
                todo.append(f"{install}start and enable {service.unit}: jobs wait for it")
            elif not any(runner.online and service.label in runner.labels for runner in runners):
                print(f"NOTE no runner labelled {service.label} is online now. Between two jobs "
                      "this is normal: check again in a minute")
        todo += unknown
        todo += [
            f"turn off {file}: it starts on GitHub-hosted runners" for file in _still_on(workflows)
        ]
        _report_hosted(workflows)
    else:
        for text in unknown:
            print(f"NOTE {text}")
        todo = [
            f"stop and disable {name}: the repository is public"
            for name, unit in units.items() if unit.on
        ]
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


def _plan(steps: list[str]) -> None:
    for number, step in enumerate(steps, 1):
        print(f"PLAN {number}. {step}")
    if not steps:
        print("PLAN nothing is left to do")


def _only_planned(slug: str, action: str) -> int:
    print(f"Nothing was changed. To do the plan, add --confirm {slug} to `{action}`")
    return 0


def _set_private(repository: Repository, private: bool) -> None:
    value = "true" if private else "false"
    _gh("api", "-X", "PATCH", f"repos/{repository.slug}", "-F", f"private={value}", "--silent")
    if repository.about()["private"] is not private:
        raise SwitchError(f"{repository.slug}: GitHub accepted the change but did not make it")


def _unfinished_message(count: int) -> str:
    return f"{count} runs are not finished: let them finish or cancel them, then repeat the command"


def make_private(repository: Repository, confirmed: bool) -> int:
    about = repository.about()
    workflows, variables = repository.workflows(), repository.variables()
    services, unclear = services_of(repository.name, _active(workflows), variables)
    units = _units(service.unit for service in services)
    missing = [service for service in services if service.variable not in variables]
    turn_off = _still_on(workflows)
    stopped = [
        service for service in services
        if not units[service.unit].up or not units[service.unit].enabled
    ]
    problems = list(unclear.values())
    problems += [
        f"{service.unit} is not installed on this server"
        for service in stopped if not units[service.unit].installed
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
    _plan(steps)
    if _blocked(problems):
        return 1
    if not confirmed:
        return _only_planned(repository.slug, "private")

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
        print("DONE the repository is private")
    for service in stopped:
        _systemctl("enable", "--now", service.unit)
        print(f"DONE started {service.unit}")
    _wait_online(repository, services)
    _write_record(repository.name, {})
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


def _watch_empty(repository: Repository, settle: bool, noted: list[int]) -> None:
    """Return only when no runner was registered for QUIET_SECONDS without a break."""
    started = time.monotonic()
    quiet_since = None
    while True:
        if noted:
            raise SwitchError("the command was interrupted")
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


@contextmanager
def _signals_noted() -> Iterator[list[int]]:
    """Note the signals that end a command. One that raised could cut off the change back."""
    noted: list[int] = []
    before = {number: signal.getsignal(number) for number in ENDING_SIGNALS}
    try:
        for number, handler in before.items():
            if handler != signal.SIG_IGN:
                signal.signal(number, lambda number, _: noted.append(number))
        yield noted
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _open_and_watch(repository: Repository, noted: list[int]) -> None:
    """Make it public, and private again unless the whole watch after it finds no runner."""
    try:
        _set_private(repository, False)
        print("DONE the repository is public")
        _watch_empty(repository, settle=False, noted=noted)
    except BaseException as exc:
        # A closed terminal sends its signal twice, and to gh too. gh inherits only an ignored one.
        for number in ENDING_SIGNALS:
            signal.signal(number, signal.SIG_IGN)
        reason = str(exc) or type(exc).__name__
        try:
            # Nothing is printed before this is done: the terminal can be gone.
            _set_private(repository, True)
        except BaseException as second:
            raise SwitchError(
                f"{repository.slug} MAY BE PUBLIC with a runner: make it private by hand. "
                f"{reason}; then {str(second) or type(second).__name__}"
            ) from exc
        raise SwitchError(f"the repository is private again, because {reason}") from exc


def make_public(repository: Repository, confirmed: bool, no_other_service: bool) -> int:
    about = repository.about()
    workflows, variables = repository.workflows(), repository.variables()
    told, units, unknown = _every_service(repository, workflows, variables)
    needed = {detail for item in workflows for kind, detail in item.places if kind == "variable"}
    to_delete = sorted({REVIEW_VARIABLE, *needed} & variables.keys())
    running = sorted(name for name, unit in units.items() if unit.on)
    steps = [f"delete the variable {name}" for name in to_delete]
    steps += [f"stop and disable {unit}" for unit in running]
    steps.append(f"see that no runner is registered for {QUIET_SECONDS} seconds")
    if about["private"]:
        steps.append("make the repository public, and see the same again")
        print("NOTE everyone can then read the code with its whole history, the issues, the pull "
              "requests and the logs of past Actions runs")
    _plan(steps)
    if count := repository.unfinished_runs():
        print(f"NOTE {_unfinished_message(count)}")
    if about["private"] and not no_other_service and _blocked(unknown):
        print("If no service outside the plan starts a runner for the repository on any server, "
              "add --no-other-service. One on this server gets into the plan when its Description "
              f"says `runner for {repository.name}`")
        return 1
    for text in unknown:
        print(f"NOTE {text}")
    if not confirmed:
        return _only_planned(repository.slug, "public")

    if to_delete:
        _write_record(repository.name, told)
    for name in to_delete:
        _gh("variable", "delete", name, "--repo", repository.slug)
        print(f"DONE deleted {name}, which was {variables[name]}")
    # Without the variables new jobs go to GitHub. The ones that wait for the own runner never end
    # without it, so the services are stopped only after them.
    if count := repository.unfinished_runs():
        raise SwitchError(_unfinished_message(count))
    for unit in running:
        _systemctl("disable", "--now", unit)
        print(f"DONE stopped {unit}")
    # A service that is enabled for every user of the server stays enabled, for example.
    if left := [name for name, unit in _units(running).items() if unit.on]:
        raise SwitchError(f"still running or enabled after the stop: {', '.join(left)}")
    try:
        _watch_empty(repository, settle=True, noted=[])
    except SwitchError as exc:
        if about["private"]:
            raise
        raise SwitchError(
            f"{repository.slug} IS PUBLIC now, and {exc}. To make it private at once: "
            f"gh api -X PATCH repos/{repository.slug} -F private=true"
        ) from exc
    if about["private"]:
        with _signals_noted() as noted:
            _open_and_watch(repository, noted)
    _write_record(repository.name, {})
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
    parser.add_argument(
        "--no-other-service", action="store_true",
        help="with `public`: no service outside the plan starts a runner for the repository",
    )
    args = parser.parse_args(argv)
    if not _NAME.fullmatch(args.repository):
        parser.error("give the repository's name without its owner")
    repository = Repository(args.repository)
    if args.confirm is not None and args.action == "check":
        parser.error("check changes nothing: leave out --confirm")
    if args.confirm not in (None, repository.slug):
        parser.error(f"--confirm must be exactly {repository.slug}")
    if args.no_other_service and args.action != "public":
        parser.error("--no-other-service belongs to public")
    try:
        if args.action == "check":
            return check(repository)
        if args.confirm and not (repository.about().get("permissions") or {}).get("admin"):
            raise SwitchError(
                f"this login cannot administer {repository.slug}. A GITHUB_TOKEN or GH_TOKEN in "
                "the environment takes the place of the login that gh keeps"
            )
        confirmed = args.confirm is not None
        if args.action == "private":
            return make_private(repository, confirmed)
        return make_public(repository, confirmed, args.no_other_service)
    except SwitchError as exc:
        print(f"STOPPED {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
