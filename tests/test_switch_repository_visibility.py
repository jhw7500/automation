"""The operator command that makes a repository private or public in a safe order (issue #311).

`gh` and `systemctl` are one simulated server: every change is recorded in order, and a service that
is started or stopped registers or removes its runner as the real one does.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
import re
import signal
import subprocess

import pytest

from scripts import switch_repository_visibility as switch


ROOT = Path(__file__).resolve().parents[1]
SLUG = "jhw7500/service"
PIN = "a" * 40
OWN = "${{ github.event.repository.private && vars.%s || 'ubuntu-latest' }}"
REVIEW_UNIT = "review-runner@service.service"
REVIEW_LABEL = "review-runner-service"
CI_UNIT = "service-ci.service"
NO_BUS = "Failed to connect to bus: No medium found"


def workflow(events: str, *runs_on: str, uses: str | None = None) -> str:
    jobs = [f"  job{number}:\n    runs-on: {value}\n" for number, value in enumerate(runs_on)]
    if uses:
        jobs.append(f"  call:\n    uses: {uses}\n")
    return f"on:\n{events}jobs:\n{''.join(jobs)}"


ON_PULL_REQUEST = "  pull_request:\n"
ON_COMMENT = "  issue_comment:\n"
BY_HAND = "  workflow_dispatch:\n"


class Server:
    """GitHub's answers and the user's services."""

    def __init__(self) -> None:
        self.full_name = SLUG
        self.private = False
        self.admin = True
        self.variables: dict[str, str] = {}
        self.files = {
            "claude.yml": workflow(
                ON_COMMENT, uses=f"jhw7500/automation/.github/workflows/claude.yml@{PIN}"
            ),
            "gemini-auto-review.yml": workflow(
                ON_PULL_REQUEST, uses=f"jhw7500/automation/.github/workflows/gemini.yml@{PIN}"
            ),
            "gemini-triage.yml": workflow(BY_HAND, "ubuntu-latest"),
            "opencode.yml": workflow(ON_COMMENT, "ubuntu-latest"),
            "tests.yml": workflow(ON_PULL_REQUEST, OWN % "CI_RUNNER"),
        }
        self.shared = {
            "claude.yml": workflow(
                "  workflow_call:\n", OWN % "REVIEW_RUNNER", uses="$/.github/workflows/review.yml"
            ),
            "review.yml": workflow("  workflow_call:\n", OWN % "REVIEW_RUNNER"),
            "gemini.yml": workflow("  workflow_call:\n", "ubuntu-latest"),
        }
        self.off: set[str] = set()
        self.runs = 0
        self.pulls: list[dict] = []
        self.units = {REVIEW_UNIT: False, CI_UNIT: False}
        self.enabled: set[str] = set()
        self.labels = {REVIEW_UNIT: REVIEW_LABEL, CI_UNIT: "service-ci"}
        self.descriptions = {
            REVIEW_UNIT: "GitHub Actions review runner for service, one container per job",
            CI_UNIT: "GitHub Actions runner for service, one container per job",
        }
        self.foreign: list[str] = []
        self.starts_runner = True
        self.fail: dict[str, str] = {}
        self.changes: list[str] = []
        self.now = 0.0
        self.at: dict[float, Callable[[], object]] = {}
        self.hooks: dict[str, tuple[float, Callable[[], object]]] = {}

    # The clock of the command: a test can make something happen while it waits.
    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for moment in sorted(moment for moment in self.at if moment <= self.now):
            self.at.pop(moment)()

    def after(self, change: str, seconds: float, action: Callable[[], object]) -> None:
        self.hooks[change] = (seconds, action)

    def _change(self, text: str) -> None:
        self.changes.append(text)
        if text in self.hooks:
            seconds, action = self.hooks.pop(text)
            self.at[self.now + seconds] = action

    def _runners(self) -> list[dict]:
        names = [
            (f"{self.labels[unit]}-1", self.labels[unit])
            for unit, up in self.units.items() if up and self.starts_runner
        ] + [(name, name) for name in self.foreign]
        return [
            {"name": name, "status": "online", "busy": False, "labels": [{"name": label}]}
            for name, label in names
        ]

    def run(self, args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        line = " ".join(args)
        for pattern, message in self.fail.items():
            if re.search(pattern, line):
                return subprocess.CompletedProcess(args, 1, stdout="", stderr=message)
        try:
            out, code = (self._gh if args[0] == "gh" else self._systemctl)(args)
        except FileNotFoundError:
            return subprocess.CompletedProcess(
                args, 1, stdout="", stderr="gh: Not Found (HTTP 404)\n"
            )
        return subprocess.CompletedProcess(args, code, stdout=out, stderr="")

    def _systemctl(self, args: list[str]) -> tuple[str, int]:
        assert args[:2] == ["systemctl", "--user"], args
        if args[2] == "list-unit-files":
            files = ["review-runner@.service", *(unit for unit in self.units if "@" not in unit)]
            return "".join(f"{unit} disabled enabled\n" for unit in files), 0
        if args[2] == "list-units":
            loaded = [unit for unit, up in self.units.items() if up or unit in self.enabled]
            # A unit in a bad state gets a mark in front.
            return "".join(f"● {unit} loaded active running ...\n" for unit in loaded), 0
        if args[2] == "show":
            assert args[4] == "--", args
            return "\n".join(self._show(unit) for unit in args[5:]), 0
        unit = args[-1]
        assert args[2:4] in (["enable", "--now"], ["disable", "--now"]), args
        assert unit in self.units, args
        self.units[unit] = args[2] == "enable"
        self.enabled.discard(unit)
        self._change(f"{args[2]} {unit}")
        return "", 0

    def _show(self, unit: str) -> str:
        up = self.units.get(unit, False)
        enabled = up or unit in self.enabled
        return (
            f"Id={unit}\nNames={unit}\nDescription={self.descriptions.get(unit, unit)}\n"
            f"LoadState={'loaded' if unit in self.units else 'not-found'}\n"
            f"ActiveState={'active' if up else 'inactive'}\n"
            f"UnitFileState={'enabled' if enabled else 'disabled' if unit in self.units else ''}\n"
        )

    def _gh(self, args: list[str]) -> tuple[str, int]:
        if args[1] == "variable":
            assert args[args.index("--repo") + 1] == SLUG
            if args[2] == "set":
                self.variables[args[3]] = args[args.index("--body") + 1]
                self._change(f"set {args[3]}={self.variables[args[3]]}")
            else:
                assert args[2] == "delete", args
                del self.variables[args[3]]
                self._change(f"delete {args[3]}")
            return "", 0
        if args[1] == "workflow":
            assert args[2] == "disable" and args[4:] == ["--repo", SLUG], args
            self.off.add(args[3])
            self._change(f"turn off {args[3]}")
            return "", 0
        assert args[1] == "api", args
        if "-X" in args:
            assert args[2:5] == ["-X", "PATCH", f"repos/{SLUG}"], args
            self.private = {"private=true": True, "private=false": False}[args[6]]
            self._change("private" if self.private else "public")
            return "", 0
        path = next(item for item in args if item.startswith("repos/"))
        if "contents/" in path:
            return self._content(path), 0
        answer = self._answer(path.removeprefix(f"repos/{SLUG}"))
        return json.dumps([answer] if "--slurp" in args else answer), 0

    def _content(self, path: str) -> str:
        shared = re.fullmatch(
            rf"repos/jhw7500/automation/contents/\.github/workflows/(.+)\?ref={PIN}", path
        )
        name = shared[1] if shared else path.removeprefix(
            f"repos/{SLUG}/contents/.github/workflows/"
        )
        files = self.shared if shared else self.files
        if name not in files or files[name] is None:
            raise FileNotFoundError
        return files[name]

    def _answer(self, path: str) -> object:
        if path == "":
            return {
                "full_name": self.full_name,
                "private": self.private, "permissions": {"admin": self.admin},
                "stargazers_count": 2, "subscribers_count": 1, "forks_count": 0,
            }
        if path.startswith("/actions/workflows"):
            return {"workflows": [
                {"path": f".github/workflows/{name}",
                 "state": "disabled_manually" if name in self.off else "active"}
                for name in self.files
            ]}
        if path.startswith("/actions/variables"):
            items = [{"name": key, "value": value} for key, value in self.variables.items()]
            return {"variables": items}
        if path.startswith("/actions/runners"):
            return {"runners": self._runners()}
        if path.startswith("/actions/runs?"):
            # As GitHub did for two repositories: three runs counted, and none of them listed.
            listed = [{"id": number, "status": "queued"} for number in range(self.runs)]
            if path.startswith("/actions/runs?per_page"):
                listed = listed[:1] + [{"id": 1000, "status": "completed"}]
            elif "status=queued" not in path:
                listed = []
            return {"total_count": len(listed) + 3, "workflow_runs": listed}
        if path.startswith("/pulls"):
            return self.pulls
        if path.startswith("/rulesets") or path.startswith("/branches"):
            return []
        raise AssertionError(path)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Server:
    monkeypatch.setenv("HOME", str(tmp_path))
    simulated = Server()
    simulated.variables = {"CI_RUNNER": "service-ci"}
    monkeypatch.setattr(switch.subprocess, "run", simulated.run)
    monkeypatch.setattr(switch.time, "sleep", simulated.sleep)
    monkeypatch.setattr(switch.time, "monotonic", lambda: simulated.now)
    return simulated


@pytest.fixture
def private_server(server: Server) -> Server:
    """The state that `private` leaves behind."""
    server.private = True
    server.variables["REVIEW_RUNNER"] = REVIEW_LABEL
    server.off = {"gemini-auto-review.yml", "opencode.yml"}
    server.units = dict.fromkeys(server.units, True)
    return server


def confirmed(action: str) -> int:
    return switch.main([action, "service", "--confirm", SLUG])


TO_PRIVATE = [
    f"set REVIEW_RUNNER={REVIEW_LABEL}",
    "turn off gemini-auto-review.yml",
    "turn off opencode.yml",
    "private",
    "enable service-ci.service",
    f"enable {REVIEW_UNIT}",
]
TO_PUBLIC = [
    "delete CI_RUNNER",
    "delete REVIEW_RUNNER",
    f"disable {REVIEW_UNIT}",
    "disable service-ci.service",
    "public",
]


@pytest.mark.parametrize("action", ("check", "private", "public"))
@pytest.mark.parametrize("start", ("server", "private_server"))
def test_nothing_changes_without_confirmation(request, capsys, action, start) -> None:
    server = request.getfixturevalue(start)
    assert switch.main([action, "service"]) == 0
    assert server.changes == []
    assert not switch._record("service").exists()
    assert ("To do the plan, add --confirm" in capsys.readouterr().out) is (action != "check")


@pytest.mark.parametrize(
    "arguments",
    (
        ["private", "service", "--confirm", "service"],
        ["public", "service", "--confirm", "jhw7500/other"],
        ["check", "service", "--confirm", SLUG],
        ["private", "other/service"],
        ["private", "service;id"],
        ["private", "service", "--no-other-service"],
        ["check", "service", "--no-other-service"],
    ),
)
def test_a_wrong_name_or_confirmation_is_refused_before_any_call(server, arguments) -> None:
    server.fail = {".": "no call is expected"}
    with pytest.raises(SystemExit) as stopped:
        switch.main(arguments)
    assert stopped.value.code == 2


def test_private_goes_in_the_safe_order(server, capsys) -> None:
    assert confirmed("private") == 0
    assert server.changes == TO_PRIVATE
    out = capsys.readouterr().out
    assert "DONE review-runner-service-1 is online" in out
    assert "DONE service-ci-1 is online" in out


def test_public_goes_in_the_safe_order(private_server, capsys) -> None:
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC
    out = capsys.readouterr().out
    assert "gh workflow enable opencode.yml --repo jhw7500/service" in out


@pytest.mark.parametrize("done", range(len(TO_PRIVATE)))
def test_private_continues_after_any_step(server, done) -> None:
    """Stop right after each step in turn: the same command does the rest and nothing twice."""
    change = server._change

    def stop_after(text: str) -> None:
        change(text)
        if len(server.changes) == done + 1:
            raise KeyboardInterrupt

    server._change = stop_after
    with pytest.raises(KeyboardInterrupt):
        confirmed("private")
    server._change = change
    assert confirmed("private") == 0
    assert server.changes == TO_PRIVATE


@pytest.mark.parametrize("done", range(len(TO_PUBLIC) - 1))
def test_public_continues_after_any_step(private_server, done) -> None:
    change = private_server._change

    def stop_after(text: str) -> None:
        change(text)
        if len(private_server.changes) == done + 1:
            raise KeyboardInterrupt

    private_server._change = stop_after
    with pytest.raises(KeyboardInterrupt):
        confirmed("public")
    private_server._change = change
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


def test_unfinished_runs_stop_private_before_any_change(server, capsys) -> None:
    server.runs = 3
    assert confirmed("private") == 1
    assert server.changes == []
    assert "BLOCKED 3 runs are not finished" in capsys.readouterr().out


def test_a_run_that_starts_meanwhile_stops_private_before_the_change(server, capsys) -> None:
    change = server._change

    def start_a_run(text: str) -> None:
        change(text)
        server.runs = 1

    server._change = start_a_run
    assert confirmed("private") == 2
    assert "private" not in server.changes
    assert "1 runs are not finished" in capsys.readouterr().err


@pytest.mark.parametrize("repo", ({"full_name": "someone/service"}, None))
def test_an_open_pull_request_from_outside_stops_private(server, capsys, repo) -> None:
    server.pulls = [
        {"number": 4, "head": {"repo": {"full_name": SLUG}}}, {"number": 9, "head": {"repo": repo}},
    ]
    assert confirmed("private") == 1
    assert server.changes == []
    assert "another repository are open: #9\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("prepare", "reason"),
    (
        (lambda s: s.variables.pop("CI_RUNNER"), "CI_RUNNER is not set"),
        (lambda s: s.variables.update(CI_RUNNER="--now"), "cannot be the name of a service"),
        (lambda s: s.variables.update(REVIEW_RUNNER="other"), "REVIEW_RUNNER is 'other'"),
        (lambda s: s.units.pop(REVIEW_UNIT), f"{REVIEW_UNIT} is not installed"),
    ),
)
def test_an_unprepared_repository_is_not_made_private(server, capsys, prepare, reason) -> None:
    prepare(server)
    assert confirmed("private") == 1
    assert server.changes == []
    assert reason in capsys.readouterr().out


def test_a_runner_that_never_comes_online_is_an_error_and_stays_private(server, capsys) -> None:
    server.starts_runner = False
    assert confirmed("private") == 2
    assert server.private is True
    assert server.changes == TO_PRIVATE
    assert "no runner came online" in capsys.readouterr().err


def test_unfinished_runs_keep_the_runners_and_the_repository_private(private_server) -> None:
    private_server.runs = 1
    assert confirmed("public") == 2
    assert private_server.changes == ["delete CI_RUNNER", "delete REVIEW_RUNNER"]


def test_a_runner_this_command_does_not_know_keeps_the_repository_private(
    private_server, capsys
) -> None:
    private_server.foreign = ["someone-elses"]
    assert confirmed("public") == 2
    assert "public" not in private_server.changes
    assert "someone-elses" in capsys.readouterr().err


@pytest.mark.parametrize("seconds", (5, 30, 55))
def test_a_runner_between_two_jobs_is_seen_before_the_change(private_server, seconds) -> None:
    """One reading of the list would find it empty and make the repository public."""
    private_server.after(
        "disable service-ci.service", seconds, lambda: private_server.foreign.append("late")
    )
    assert confirmed("public") == 2
    assert "public" not in private_server.changes


def test_a_runner_that_comes_and_goes_keeps_the_repository_private(private_server) -> None:
    """Its service runs short jobs: empty at the start and at the end proves nothing."""
    def one_short_job() -> None:
        private_server.foreign.append("short")
        private_server.at[private_server.now + 10] = private_server.foreign.clear

    private_server.after("disable service-ci.service", 15, one_short_job)
    assert confirmed("public") == 2
    assert "public" not in private_server.changes


def no_runner_is_listed(server: Server) -> None:
    """A runner is absent between two jobs, and while its service cannot register it."""
    server.starts_runner = False


@pytest.mark.parametrize("description", ("Runs the checks", "GitHub Actions runner for service"))
def test_public_stops_every_service_when_it_goes_on_without_variables_and_runners(
    private_server, description
) -> None:
    """The first run deleted the variable, so only its record tells the service."""
    private_server.descriptions[CI_UNIT] = description
    private_server.runs = 1
    assert confirmed("public") == 2
    assert private_server.variables == {}
    private_server.runs = 0
    no_runner_is_listed(private_server)
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC
    assert not any(private_server.units.values())
    assert not switch._record("service").exists()


def stopped_after_the_variables(server: Server) -> Path:
    server.descriptions[CI_UNIT] = "Runs the checks"
    server.runs = 1
    assert confirmed("public") == 2
    server.runs = 0
    no_runner_is_listed(server)
    return switch._record("service")


def test_a_record_counts_for_one_day(private_server, capsys) -> None:
    """Meanwhile the variable can have named another service and lost that value again."""
    record = stopped_after_the_variables(private_server)
    day = switch.RECORD_SECONDS
    os.utime(record, (record.stat().st_mtime - day - 60,) * 2)
    assert confirmed("public") == 1
    assert "public" not in private_server.changes
    assert "BLOCKED CI_RUNNER, REVIEW_RUNNER not set" in capsys.readouterr().out


@pytest.mark.parametrize("content", ("{", "[]", '{"CI_RUNNER": 1}', '{"CI_RUNNER": "--now"}'))
def test_a_damaged_record_is_an_error(private_server, capsys, content) -> None:
    record = stopped_after_the_variables(private_server)
    record.write_text(content, "utf-8")
    assert confirmed("public") == 2
    assert "public" not in private_server.changes
    assert str(record) in capsys.readouterr().err


def test_no_variable_is_deleted_without_a_record(private_server, tmp_path) -> None:
    (tmp_path / ".local").write_text("a file in its place", "utf-8")
    assert confirmed("public") == 2
    assert private_server.changes == []


def test_a_value_that_is_set_goes_before_the_record(private_server) -> None:
    stopped_after_the_variables(private_server)
    private_server.units["new-ci.service"] = True
    private_server.descriptions["new-ci.service"] = "Runs the new checks"
    private_server.labels["new-ci.service"] = "new-ci"
    private_server.variables["CI_RUNNER"] = "new-ci"
    private_server.runs = 1
    assert confirmed("public") == 2
    private_server.runs = 0
    assert confirmed("public") == 0
    assert private_server.units["new-ci.service"] is False


@pytest.mark.parametrize("on", (True, False))
def test_a_variable_that_no_workflow_uses_can_name_a_service(private_server, capsys, on) -> None:
    """Its workflow can be on another branch, or gone while its runner still waits for jobs."""
    private_server.variables["OLD_RUNNER"] = "old-runner"
    private_server.variables["REGION"] = "a value that is not a name"
    private_server.units["old-runner.service"] = on
    private_server.descriptions["old-runner.service"] = "Runs the old checks"
    assert confirmed("public") == (1 if on else 0)
    assert ("BLOCKED OLD_RUNNER names old-runner.service, which is on" in
            capsys.readouterr().out) is on
    assert private_server.private is on
    assert private_server.units["old-runner.service"] is on


def test_the_record_is_gone_after_private(private_server) -> None:
    record = stopped_after_the_variables(private_server)
    private_server.variables["CI_RUNNER"] = "service-ci"
    private_server.starts_runner = True
    assert record.exists()
    assert confirmed("private") == 0
    assert not record.exists()


def test_public_stops_the_service_of_a_workflow_that_is_off(private_server) -> None:
    private_server.off.add("tests.yml")
    no_runner_is_listed(private_server)
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


def test_public_stops_a_service_that_is_enabled_but_not_running(private_server) -> None:
    private_server.units[CI_UNIT] = False
    private_server.enabled = {CI_UNIT}
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


@pytest.mark.parametrize("leftover", (False, True))
@pytest.mark.parametrize(
    ("value", "reason"),
    (
        (None, "CI_RUNNER not set: a service that it named before is unknown"),
        ("elsewhere", "elsewhere.service of CI_RUNNER is not installed on this server"),
        ("--now", "CI_RUNNER is '--now', which cannot be the name of a service"),
    ),
)
def test_a_service_that_cannot_be_told_keeps_the_repository_private(
    private_server, capsys, value, reason, leftover
) -> None:
    """Another service that names the repository, such as an old one, says nothing about it."""
    private_server.descriptions[CI_UNIT] = "Runs the checks"
    if leftover:
        private_server.units["old-ci.service"] = False
        private_server.descriptions["old-ci.service"] = "Old runner for service (CI_RUNNER)"
    private_server.variables["CI_RUNNER"] = value
    if value is None:
        del private_server.variables["CI_RUNNER"]
    no_runner_is_listed(private_server)
    assert confirmed("public") == 1
    assert private_server.changes == []
    out = capsys.readouterr().out
    assert f"BLOCKED {reason}" in out
    assert "add --no-other-service" in out
    assert "--confirm" not in out


def test_public_stops_on_a_server_without_the_review_service(private_server, capsys) -> None:
    """Also when an earlier run on the right server has deleted the variable."""
    del private_server.units[REVIEW_UNIT]
    for reason in (f"{REVIEW_UNIT} of REVIEW_RUNNER is not installed", "REVIEW_RUNNER not set"):
        assert confirmed("public") == 1
        assert private_server.changes == []
        assert f"BLOCKED {reason}" in capsys.readouterr().out
        private_server.variables.pop("REVIEW_RUNNER", None)


@pytest.mark.parametrize(
    ("file", "reason"),
    (
        (workflow(ON_PULL_REQUEST, "[self-hosted, device]"),
         "odd.yml: the service of the runner labelled self-hosted,device is unknown"),
        (workflow(ON_PULL_REQUEST, "[self-hosted, ubuntu-22.04]"),
         "odd.yml: the service of the runner labelled self-hosted,ubuntu-22.04 is unknown"),
        (workflow(ON_PULL_REQUEST, "${{ matrix.os }}"),
         "odd.yml: this command cannot tell where its jobs run (${{ matrix.os }})"),
        (None, "odd.yml: this command cannot tell where its jobs run (no jhw7500/service"),
        (workflow(ON_PULL_REQUEST, OWN % "DEVICE"), "DEVICE not set: a service that it named"),
    ),
    ids=("label", "label like a hosted one", "expression", "unreadable", "second variable"),
)
@pytest.mark.parametrize("second", (False, True))
def test_a_job_whose_runner_is_unknown_keeps_the_repository_private(
    private_server, capsys, file, reason, second
) -> None:
    """Services that are described, as a second one of CI_RUNNER, say nothing about this job."""
    private_server.files["odd.yml"] = file
    if second:
        private_server.units["service-ci-2.service"] = False
        private_server.descriptions["service-ci-2.service"] = "Second runner for service"
    no_runner_is_listed(private_server)
    assert confirmed("public") == 1
    assert private_server.changes == []
    assert f"BLOCKED {reason}" in capsys.readouterr().out
    assert switch.main(["public", "service", "--confirm", SLUG, "--no-other-service"]) == 0
    assert private_server.changes == TO_PUBLIC
    assert f"NOTE {reason}" in capsys.readouterr().out


@pytest.mark.parametrize("state", ("running", "enabled"))
def test_a_service_that_stays_on_keeps_the_repository_private(
    private_server, monkeypatch, capsys, state
) -> None:
    def run(args, **options):
        answer = private_server.run(args, **options)
        if args[0] == "systemctl" and "disable" in args and args[-1] == CI_UNIT:
            private_server.units[CI_UNIT] = state == "running"
            private_server.enabled = {CI_UNIT}
        return answer

    no_runner_is_listed(private_server)
    monkeypatch.setattr(switch.subprocess, "run", run)
    assert confirmed("public") == 2
    assert private_server.private is True
    assert f"still running or enabled after the stop: {CI_UNIT}" in capsys.readouterr().err


def test_a_service_that_only_its_description_names_is_stopped(private_server) -> None:
    private_server.files["tests.yml"] = workflow(ON_PULL_REQUEST, "[self-hosted, device]")
    del private_server.variables["CI_RUNNER"]
    assert switch.main(["public", "service", "--confirm", SLUG, "--no-other-service"]) == 0
    assert private_server.changes == TO_PUBLIC[1:]


def test_a_workflow_that_github_runs_itself_hides_no_service(private_server, monkeypatch) -> None:
    answer = private_server._answer

    def with_dependabot(path: str) -> object:
        found = answer(path)
        if path.startswith("/actions/workflows"):
            found["workflows"].append(
                {"path": "dynamic/dependabot/dependabot-updates", "state": "active"}
            )
        return found

    monkeypatch.setattr(private_server, "_answer", with_dependabot)
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


@pytest.mark.parametrize(
    ("description", "found"),
    (
        ("GitHub Actions runner for service", True),
        ("The Runner for jhw7500/service.", True),
        ("GitHub Actions runner for service-two, one container per job", False),
        ("GitHub Actions runner for service.js", False),
        ("GitHub Actions runner for other/service", False),
        ("The service for a runner", False),
    ),
)
def test_only_the_service_of_this_repository_is_found(server, description, found) -> None:
    server.units["other.service"] = True
    server.descriptions["other.service"] = description
    assert ("other.service" in switch._described("service")) is found


def test_the_services_of_this_repository_describe_themselves() -> None:
    unit = (ROOT / ".github/runner/review-runner@.service").read_text("utf-8")
    assert re.search(r"^Description=.*\brunner for %i,", unit, re.M)


@pytest.mark.parametrize(
    ("action", "query"),
    (
        ("check", "show"), ("check", "list-unit-files"), ("check", "list-units"),
        ("public", "show"), ("public", "list-unit-files"), ("public", "list-units"),
        # It asks only for the services that the variables name.
        ("private", "show"),
    ),
)
def test_a_systemd_that_does_not_answer_changes_nothing(
    private_server, capsys, action, query
) -> None:
    """Without the user bus systemctl prints nothing, which does not mean that a service is off."""
    no_runner_is_listed(private_server)
    private_server.fail = {f"^systemctl --user {query}": NO_BUS}
    confirm = [] if action == "check" else ["--confirm", SLUG]
    assert switch.main([action, "service", *confirm]) == 2
    assert private_server.changes == []
    assert NO_BUS in capsys.readouterr().err


@pytest.mark.parametrize("gap", ("Id=", "LoadState=", "ActiveState=", "UnitFileState="))
def test_a_gap_in_the_answer_of_systemd_is_an_error(private_server, monkeypatch, gap) -> None:
    show = private_server._show
    monkeypatch.setattr(private_server, "_show", lambda unit: "".join(
        line for line in show(unit).splitlines(True)
        if not line.startswith((gap, "Names=" if gap == "Id=" else gap))
    ))
    assert confirmed("public") == 2
    assert private_server.changes == []


@pytest.mark.parametrize("state", ("activating", "deactivating", "reloading"))
def test_a_service_between_two_states_counts_as_running(private_server, state) -> None:
    show = private_server._show
    private_server.units[CI_UNIT] = False
    private_server._show = lambda unit: show(unit).replace(
        "ActiveState=inactive", f"ActiveState={state}"
    )
    assert switch._units([CI_UNIT])[CI_UNIT].on


def test_an_old_or_differently_written_name_changes_nothing(server, capsys) -> None:
    """GitHub answers to it, but the services and runners carry the real name."""
    server.full_name = "jhw7500/Service"
    for action in ("private", "public"):
        assert confirmed(action) == 2
    assert switch.main(["check", "service"]) == 2
    assert server.changes == []
    assert "'jhw7500/Service': use that name" in capsys.readouterr().err


def test_a_repository_that_is_already_public_is_still_watched(server, capsys) -> None:
    """A run that was killed right after the change has not seen the list after it."""
    server.variables = {}
    assert confirmed("public") == 0
    assert server.now >= switch.QUIET_SECONDS
    server.foreign = ["device"]
    assert confirmed("public") == 2
    assert server.changes == []
    error = capsys.readouterr().err
    assert "jhw7500/service IS PUBLIC now, and runners are registered: device" in error
    assert "gh api -X PATCH repos/jhw7500/service -F private=true" in error


def test_a_runner_that_leaves_the_list_slowly_does_not_stop_public(private_server) -> None:
    private_server.foreign = ["leaving"]
    private_server.after("disable service-ci.service", 20, private_server.foreign.clear)
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


def test_a_runner_seen_after_the_change_makes_the_repository_private_again(
    private_server, capsys
) -> None:
    private_server.after("public", 30, lambda: private_server.foreign.append("late"))
    assert confirmed("public") == 2
    assert private_server.changes == [*TO_PUBLIC, "private"]
    assert "private again" in capsys.readouterr().err


@pytest.fixture
def signals() -> Iterator[list[object]]:
    """The handlers of a command that runs alone. pytest itself can have changed them."""
    before = [signal.getsignal(number) for number in switch.ENDING_SIGNALS]
    handlers = [signal.default_int_handler, *[signal.SIG_DFL] * (len(before) - 1)]
    for number, handler in zip(switch.ENDING_SIGNALS, handlers):
        signal.signal(number, handler)
    yield handlers
    for number, handler in zip(switch.ENDING_SIGNALS, before):
        signal.signal(number, handler)


def now_handled() -> list[object]:
    return [signal.getsignal(number) for number in switch.ENDING_SIGNALS]


@pytest.mark.parametrize(
    "number", (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
)
def test_an_interrupted_watch_after_the_change_makes_the_repository_private_again(
    private_server, signals, capsys, monkeypatch, number
) -> None:
    """A second signal comes while GitHub makes it private, as from a terminal that is closed."""
    during = []

    def run(args, **options):
        if "private=true" in args:
            during.append(now_handled())
            signal.raise_signal(number)
        return private_server.run(args, **options)

    monkeypatch.setattr(switch.subprocess, "run", run)
    private_server.after("public", 30, lambda: signal.raise_signal(number))
    assert confirmed("public") == 2
    assert during == [[signal.SIG_IGN] * len(signals)], "gh inherits nothing but an ignored signal"
    assert now_handled() == signals
    assert private_server.private is True
    assert private_server.changes == [*TO_PUBLIC, "private"]
    assert "private again, because the command was interrupted" in capsys.readouterr().err
    assert confirmed("public") == 0
    assert private_server.private is False


def test_an_ignored_signal_stays_ignored(private_server, signals) -> None:
    """As with `nohup`, which lets the command go on without its terminal."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    private_server.after("public", 30, lambda: signal.raise_signal(signal.SIGHUP))
    assert confirmed("public") == 0
    assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN


def test_any_other_end_of_the_watch_makes_the_repository_private_again(private_server) -> None:
    def leave() -> None:
        raise SystemExit

    private_server.after("public", 30, leave)
    assert confirmed("public") == 2
    assert private_server.private is True


@pytest.mark.parametrize("change", ("public", "private"))
def test_a_terminal_that_is_gone_does_not_keep_the_repository_public(
    private_server, signals, monkeypatch, change
) -> None:
    """Each output fails then, also the one that would say that the repository is private again."""
    def gone(*_: object, **__: object) -> None:
        raise OSError(5, "Input/output error")

    change_it = private_server._change

    def changed(text: str) -> None:
        change_it(text)
        if text == change:
            monkeypatch.setattr("builtins.print", gone)

    monkeypatch.setattr(private_server, "_change", changed)
    private_server.after("public", 30, lambda: signal.raise_signal(signal.SIGHUP))
    with pytest.raises(OSError) as failed:
        confirmed("public")
    assert private_server.private is True
    assert "is private again" in str(failed.value.__context__)


def test_an_unreadable_list_after_the_change_makes_the_repository_private_again(
    private_server,
) -> None:
    private_server.after(
        "public", 30, lambda: private_server.fail.update({"actions/runners": "timeout"})
    )
    assert confirmed("public") == 2
    assert private_server.changes == [*TO_PUBLIC, "private"]


def test_a_malformed_list_after_the_change_makes_the_repository_private_again(
    private_server, monkeypatch
) -> None:
    private_server.after(
        "public", 30, lambda: monkeypatch.setattr(private_server, "_runners", lambda: [{}])
    )
    assert confirmed("public") == 2
    assert private_server.changes == [*TO_PUBLIC, "private"]


def test_a_service_that_only_shares_its_name_with_a_label_is_not_stopped(private_server) -> None:
    private_server.foreign = ["docker"]
    private_server.units["docker.service"] = True
    private_server.labels["docker.service"] = "docker"
    private_server.starts_runner = False
    assert confirmed("public") == 2
    assert private_server.units["docker.service"] is True


def test_it_says_so_when_the_repository_may_still_be_public(private_server, capsys) -> None:
    private_server.after("public", 5, lambda: private_server.fail.update({".": "no network"}))
    assert confirmed("public") == 2
    assert "MAY BE PUBLIC" in capsys.readouterr().err


@pytest.mark.parametrize("action", ("private", "public"))
def test_a_login_without_the_right_to_administer_changes_nothing(server, capsys, action) -> None:
    server.admin = False
    assert confirmed(action) == 2
    assert server.changes == []
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_an_answer_that_cannot_be_read_changes_nothing(server) -> None:
    for path in ("actions/workflows", "actions/variables", "actions/runs", "pulls", "contents/"):
        server.fail = {path: "HTTP 500"}
        assert confirmed("private") == 2, path
        assert server.changes == []


def test_check_finds_nothing_to_do_in_both_finished_states(server, capsys) -> None:
    assert switch.main(["check", "service"]) == 0
    confirmed("private")
    capsys.readouterr()
    assert switch.main(["check", "service"]) == 0
    out = capsys.readouterr().out
    assert "REPOSITORY jhw7500/service: private" in out
    assert "WORKFLOW claude.yml (issue_comment): call: own runner from REVIEW_RUNNER\n" in out
    assert "WORKFLOW gemini-triage.yml (by hand or by a call): job0: GitHub-hosted" in out


def test_check_names_what_is_missing_after_only_the_visibility_changed(server, capsys) -> None:
    server.private = True
    server.files["build.yml"] = workflow(ON_PULL_REQUEST, "ubuntu-24.04")
    server.files["matrix.yml"] = workflow(ON_PULL_REQUEST, "${{ matrix.os }}")
    assert switch.main(["check", "service"]) == 1
    out = capsys.readouterr().out
    for line in (
        "TODO set REVIEW_RUNNER", f"TODO start and enable {REVIEW_UNIT}",
        "TODO start and enable service-ci.service", "TODO turn off gemini-auto-review.yml",
        "TODO turn off opencode.yml", "NOTE build.yml uses the account's GitHub-hosted minutes",
        "NOTE matrix.yml: this command cannot tell",
    ):
        assert line in out


def test_check_reports_a_runner_of_a_public_repository(server, capsys) -> None:
    server.foreign = ["device"]
    assert switch.main(["check", "service"]) == 1
    assert "TODO remove runner device: the repository is public" in capsys.readouterr().out


def test_check_reports_every_service_that_is_on_in_a_public_repository(server, capsys) -> None:
    """Also one that only starts with the server, and one that no variable names."""
    server.variables = {}
    server.enabled = {REVIEW_UNIT}
    server.units[CI_UNIT] = True
    no_runner_is_listed(server)
    assert switch.main(["check", "service"]) == 1
    out = capsys.readouterr().out
    assert f"TODO stop and disable {REVIEW_UNIT}: the repository is public" in out
    assert f"TODO stop and disable {CI_UNIT}: the repository is public" in out
    assert "NOTE CI_RUNNER, REVIEW_RUNNER not set: a service that it named before" in out


def test_check_says_where_each_job_runs(server, capsys) -> None:
    server.files["two.yml"] = workflow(
        ON_PULL_REQUEST, "ubuntu-24.04", OWN % "CI_RUNNER", "ubuntu-24.04"
    )
    switch.main(["check", "service"])
    assert (
        "WORKFLOW two.yml (pull_request): job0, job2: GitHub-hosted ubuntu-24.04; "
        "job1: own runner from CI_RUNNER\n"
    ) in capsys.readouterr().out


def test_a_call_that_cannot_be_read_hides_no_other_job(server, capsys) -> None:
    server.files["tests.yml"] = workflow(
        ON_PULL_REQUEST, OWN % "CI_RUNNER",
        uses=f"jhw7500/automation/.github/workflows/gone.yml@{PIN}",
    )
    assert confirmed("private") == 0
    assert server.changes == TO_PRIVATE
    assert (
        "job0: own runner from CI_RUNNER; "
        f"call: unknown (no jhw7500/automation/.github/workflows/gone.yml at {PIN})\n"
    ) in capsys.readouterr().out


def test_a_call_inside_a_shared_workflow_is_followed_at_the_same_pin(server, capsys) -> None:
    server.shared["review.yml"] = workflow("  workflow_call:\n", "ubuntu-24.04")
    switch.main(["check", "service"])
    assert (
        "WORKFLOW claude.yml (issue_comment): call: GitHub-hosted ubuntu-24.04 and "
        "own runner from REVIEW_RUNNER\n"
    ) in capsys.readouterr().out


def test_an_unclear_workflow_does_not_stop_the_check(server, capsys) -> None:
    server.files["elsewhere.yml"] = None
    server.files["broken.yml"] = "on: [push\n"
    server.files["odd.yml"] = workflow(ON_PULL_REQUEST, uses="docker://image")
    assert switch.main(["check", "service"]) == 0
    out = capsys.readouterr().out
    assert "WORKFLOW elsewhere.yml (unknown): every job: unknown (no jhw7500/service" in out
    assert "WORKFLOW broken.yml (unknown): every job: unknown (jhw7500/service" in out
    assert "WORKFLOW odd.yml (pull_request): call: unknown (docker://image)\n" in out


def test_a_workflow_that_calls_itself_ends_as_unknown(server, capsys) -> None:
    server.files["loop.yml"] = workflow(ON_PULL_REQUEST, uses="./.github/workflows/loop.yml")
    assert switch.main(["check", "service"]) == 0
    assert "call: unknown (too many nested workflows)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("runs_on", "place"),
    (
        (OWN % "REVIEW_RUNNER", ("variable", "REVIEW_RUNNER")),
        ([OWN % "CI_RUNNER"], ("variable", "CI_RUNNER")),
        ("ubuntu-latest", ("hosted", "ubuntu-latest")),
        ("windows-2022", ("hosted", "windows-2022")),
        ("macos-latest-xlarge", ("hosted", "macos-latest-xlarge")),
        ("ubuntu-24.04-arm", ("hosted", "ubuntu-24.04-arm")),
        (["windows-11-arm"], ("hosted", "windows-11-arm")),
        (["self-hosted", "device"], ("label", "self-hosted,device")),
        (["self-hosted", "ubuntu-22.04"], ("label", "self-hosted,ubuntu-22.04")),
        (["ubuntu-22.04", "device"], ("label", "ubuntu-22.04,device")),
        ("ubuntu-device", ("label", "ubuntu-device")),
        ("self-hosted", ("label", "self-hosted")),
        ([], ("label", "")),
        ("${{ vars.REVIEW_RUNNER || 'ubuntu-latest' }}",
         ("unknown", "${{ vars.REVIEW_RUNNER || 'ubuntu-latest' }}")),
        ({"group": "large"}, ("unknown", "runs-on")),
        (None, ("unknown", "runs-on")),
    ),
)
def test_where_a_job_runs_while_the_repository_is_private(runs_on, place) -> None:
    assert switch.place_of(runs_on) == place


@pytest.mark.parametrize(
    ("file", "turned_off"),
    (
        ("gemini-auto-review.yml", True), ("opencode.yml", True),
        ("_self-gemini-auto-review.yml", True), ("_self-opencode-auto-review.yml", True),
        ("_self-claude-review.yml", False), ("test-gemini.yml", False),
    ),
)
def test_private_turns_off_only_the_gemini_and_opencode_callers(server, file, turned_off) -> None:
    server.files = {file: workflow(ON_PULL_REQUEST, "ubuntu-latest")}
    assert confirmed("private") == 0
    assert (f"turn off {file}" in server.changes) is turned_off


def test_the_shared_workflows_of_this_repository_are_recognized() -> None:
    """The expression is read as written here, so a change of it must fail this test."""
    for name in ("claude.yml", "claude-code-review.yml", "commit-evidence-audit.yml"):
        document = switch.yaml.safe_load((ROOT / ".github/workflows" / name).read_text("utf-8"))
        jobs = [job for job in document["jobs"].values() if "uses" not in job]
        places = {switch.place_of(job["runs-on"]) for job in jobs}
        assert places == {("variable", "REVIEW_RUNNER")}, name


def test_the_quiet_time_is_longer_than_a_restart_of_the_service() -> None:
    unit = (ROOT / ".github/runner/review-runner@.service").read_text("utf-8")
    (restart,) = map(int, re.findall(r"^RestartSec=(\d+)$", unit, re.M))
    assert switch.QUIET_SECONDS >= 3 * restart
