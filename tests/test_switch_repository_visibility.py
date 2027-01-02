"""The operator command that makes a repository private or public in a safe order (issue #311).

`gh` and `systemctl` are one simulated server: every change is recorded in order, and a service that
is started or stopped registers or removes its runner as the real one does.
"""

from __future__ import annotations

from collections.abc import Callable
import io
import json
from pathlib import Path
import re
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
        self.later: list[tuple[float, Callable[[], object]]] = []
        self.hooks: dict[str, tuple[float, Callable[[], object]]] = {}

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.now > 3600:
            # Not an ordinary exception: the command turns each of those into its own error.
            pytest.fail("the command waits without an end")
        due = [action for moment, action in self.later if moment <= self.now]
        self.later = [item for item in self.later if item[0] > self.now]
        for action in due:
            action()

    def after(self, change: str, seconds: float, action: Callable[[], object]) -> None:
        """Make something happen while the command waits, some time after one of its changes."""
        self.hooks[change] = (seconds, action)

    def _change(self, text: str) -> None:
        self.changes.append(text)
        if text in self.hooks:
            seconds, action = self.hooks.pop(text)
            self.later.append((self.now + seconds, action))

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
            assert args[2] == "set" and args[args.index("--repo") + 1] == SLUG, args
            self.variables[args[3]] = args[args.index("--body") + 1]
            self._change(f"set {args[3]}={self.variables[args[3]]}")
            return "", 0
        if args[1] == "workflow":
            assert args[2] == "disable" and args[4:] == ["--repo", SLUG], args
            self.off.add(args[3])
            self._change(f"turn off {args[3]}")
            return "", 0
        assert args[1] == "api", args
        if "-X" in args:
            assert args[2:6] == ["-X", "PATCH", f"repos/{SLUG}", "-F"], args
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
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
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
TO_PUBLIC = [f"disable {REVIEW_UNIT}", "disable service-ci.service", "public"]
WAY_BACK = f"gh api -X PATCH repos/{SLUG} -F private=true"


@pytest.mark.parametrize("action", ("check", "private", "public"))
@pytest.mark.parametrize("start", ("server", "private_server"))
def test_nothing_changes_without_confirmation(request, capsys, action, start) -> None:
    server = request.getfixturevalue(start)
    assert switch.main([action, "service"]) == 0
    assert server.changes == []
    assert ("To do the plan, add --confirm" in capsys.readouterr().out) is (action != "check")


@pytest.mark.parametrize(
    "arguments",
    (
        ["private", "service", "--confirm", "service"],
        ["private", "service", "--confirm", "jhw7500/other"],
        ["public", "service", "--confirm", "jhw7500/other"],
        ["check", "service", "--confirm", SLUG],
        ["check", "service", "--no-other-service"],
        ["private", "service", "--no-other-service"],
        ["private", "other/service"],
        ["private", "service;id"],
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
    assert f"DONE {REVIEW_UNIT} has an online runner" in out
    assert f"DONE {CI_UNIT} has an online runner" in out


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


@pytest.mark.parametrize("state", ("masked", "bad-setting", "error"))
def test_a_service_that_systemd_cannot_start_stops_private_before_any_change(
    server, capsys, state
) -> None:
    show = server._show
    server._show = lambda unit: show(unit).replace(
        "LoadState=loaded", f"LoadState={state}" if unit == REVIEW_UNIT else "LoadState=loaded"
    )
    assert confirmed("private") == 1
    assert server.changes == []
    assert f"BLOCKED {REVIEW_UNIT} is not installed on this server, or" in capsys.readouterr().out


def test_a_runner_that_never_comes_online_is_an_error_and_stays_private(server, capsys) -> None:
    server.starts_runner = False
    assert confirmed("private") == 2
    assert server.private is True
    assert server.changes == TO_PRIVATE
    assert "no runner came online" in capsys.readouterr().err


def test_a_runner_that_needs_a_minute_is_waited_for(server, monkeypatch) -> None:
    def sleep(seconds: float) -> None:
        server.now += seconds
        server.starts_runner = server.now >= 60

    server.starts_runner = False
    monkeypatch.setattr(switch.time, "sleep", sleep)
    assert confirmed("private") == 0
    assert server.now == 60


def test_no_service_starts_when_github_did_not_make_it_private(server, capsys) -> None:
    def ignored(text: str) -> None:
        server.changes.append(text)
        server.private = False

    server._change = ignored
    assert confirmed("private") == 2
    assert server.changes == TO_PRIVATE[:4]
    assert "GitHub accepted the change but did not make it" in capsys.readouterr().err


def test_public_goes_in_the_safe_order(private_server, capsys) -> None:
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC
    assert private_server.now >= 2 * switch.QUIET_SECONDS
    assert private_server.variables == {"CI_RUNNER": "service-ci", "REVIEW_RUNNER": REVIEW_LABEL}
    out = capsys.readouterr().out
    assert "gh workflow enable opencode.yml --repo jhw7500/service" in out
    assert "NOTE everyone can then read the code with its whole history" in out


def test_a_repository_goes_to_public_and_back_with_nothing_left_to_do(private_server) -> None:
    for action, runs in (("public", TO_PUBLIC), ("private", ["private", *TO_PRIVATE[-2:]])):
        private_server.changes.clear()
        assert confirmed(action) == 0
        assert private_server.changes == runs
        assert switch.main(["check", "service"]) == 0


@pytest.mark.parametrize("done", range(len(TO_PUBLIC)))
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


def test_a_command_that_is_killed_has_said_that_the_repository_is_public(
    private_server, capsys
) -> None:
    """On stderr: what stdout holds back for a pipe is lost with the command."""
    def killed() -> None:
        raise KeyboardInterrupt

    private_server.after("public", 0, killed)
    with pytest.raises(KeyboardInterrupt):
        confirmed("public")
    error = capsys.readouterr().err
    assert "DONE the repository is public" in error
    assert WAY_BACK in error


def test_the_list_is_watched_although_nobody_reads_the_output(
    private_server, monkeypatch, capsys
) -> None:
    class Closed(io.StringIO):
        def write(self, text: str) -> int:
            if not private_server.private:
                raise BrokenPipeError(32, "Broken pipe")
            return len(text)

    monkeypatch.setattr(switch.sys, "stdout", Closed())
    assert confirmed("public") == 2
    assert private_server.now >= 2 * switch.QUIET_SECONDS
    assert "Broken pipe'). THE REPOSITORY IS PUBLIC" in capsys.readouterr().err


def test_an_error_of_the_command_itself_shows_the_way_back_too(private_server, capsys) -> None:
    private_server.after(
        "public", 0, lambda: setattr(private_server, "_runners", lambda: [{"name": "odd"}])
    )
    assert confirmed("public") == 2
    error = capsys.readouterr().err
    assert "KeyError('status'). THE REPOSITORY IS PUBLIC" in error
    assert WAY_BACK in error


def test_unfinished_runs_stop_public_before_any_change(private_server, capsys) -> None:
    private_server.runs = 2
    assert confirmed("public") == 1
    assert private_server.changes == []
    assert "BLOCKED 2 runs are not finished" in capsys.readouterr().out


def test_a_run_that_starts_meanwhile_keeps_the_repository_private(private_server, capsys) -> None:
    private_server.after(TO_PUBLIC[1], 30, lambda: setattr(private_server, "runs", 1))
    assert confirmed("public") == 2
    assert private_server.changes == TO_PUBLIC[:-1]
    error = capsys.readouterr().err
    assert "1 runs are not finished, and a job for the repository's own runner waits" in error
    assert "go back with `private`" in error
    private_server.runs = 0
    assert confirmed("private") == 0
    assert all(private_server.units.values())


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

    private_server.starts_runner = False
    monkeypatch.setattr(switch.subprocess, "run", run)
    assert confirmed("public") == 2
    assert private_server.private is True
    assert f"still on after the stop: {CI_UNIT}" in capsys.readouterr().err


def test_public_stops_a_service_that_is_enabled_but_not_running(private_server) -> None:
    private_server.units[CI_UNIT] = False
    private_server.enabled = {CI_UNIT}
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


def test_public_stops_the_service_of_a_workflow_that_is_off(private_server) -> None:
    private_server.off.add("tests.yml")
    private_server.descriptions[CI_UNIT] = "Runs the checks"
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


@pytest.mark.parametrize(
    ("prepare", "reason"),
    (
        (lambda s: s.variables.pop("CI_RUNNER"), "CI_RUNNER not set: a service that it named"),
        (lambda s: s.variables.update(CI_RUNNER="elsewhere"),
         "elsewhere.service of CI_RUNNER is not installed on this server"),
        (lambda s: s.variables.update(CI_RUNNER="--now"), "CI_RUNNER is '--now'"),
        (lambda s: s.files.update({"odd.yml": workflow(ON_PULL_REQUEST, "[self-hosted, device]")}),
         "odd.yml: the service of the runner labelled self-hosted,device is unknown"),
        (lambda s: s.files.update({"odd.yml": workflow(ON_PULL_REQUEST, "${{ matrix.os }}")}),
         "odd.yml: this command cannot tell where its jobs run"),
        (lambda s: s.foreign.append("device"),
         "runner device has none of the labels that the variables name"),
    ),
    ids=("no variable", "not installed", "no name", "label", "expression", "other runner"),
)
@pytest.mark.parametrize("answered", (False, True))
def test_what_may_hide_another_service_is_asked_before_any_change(
    private_server, capsys, prepare, reason, answered
) -> None:
    """Also when nothing is registered now: a runner is missing from the list between two jobs."""
    private_server.starts_runner = False
    prepare(private_server)
    extra = ["--no-other-service"] if answered else []
    status = switch.main(["public", "service", "--confirm", SLUG, *extra])
    printed = capsys.readouterr()
    assert f"{'NOTE' if answered else 'BLOCKED'} {reason}" in printed.out
    if answered:
        # The answer is not taken for a runner that is there.
        assert (status, private_server.private) == ((2, True) if private_server.foreign
                                                    else (0, False))
    else:
        assert status == 1
        assert private_server.changes == []
        assert "add --no-other-service" in printed.out


def test_a_service_that_only_its_description_names_is_stopped(private_server) -> None:
    private_server.files["tests.yml"] = workflow(ON_PULL_REQUEST, "[self-hosted, device]")
    del private_server.variables["CI_RUNNER"]
    assert switch.main(["public", "service", "--confirm", SLUG, "--no-other-service"]) == 0
    assert private_server.changes == TO_PUBLIC


@pytest.mark.parametrize("named_by", ("its description", "the variable of a workflow that is off"))
def test_private_names_a_service_that_public_stopped_and_that_it_does_not_start(
    private_server, capsys, named_by
) -> None:
    if named_by == "its description":
        private_server.files["tests.yml"] = workflow(ON_PULL_REQUEST, "[self-hosted, device]")
        del private_server.variables["CI_RUNNER"]
    else:
        private_server.off.add("tests.yml")
        private_server.descriptions[CI_UNIT] = "Runs the checks"
    private_server.after(TO_PUBLIC[1], 30, lambda: setattr(private_server, "runs", 1))
    assert switch.main(["public", "service", "--confirm", SLUG, "--no-other-service"]) == 2
    private_server.runs = 0
    for action, extra in (("private", ["--confirm", SLUG]), ("check", [])):
        capsys.readouterr()
        assert switch.main([action, "service", *extra]) == 0
        printed = capsys.readouterr().out
        assert f"NOTE {CI_UNIT} is off" in printed
        assert f"systemctl --user enable --now {CI_UNIT}" in printed
        assert f"NOTE {REVIEW_UNIT}" not in printed
    assert private_server.units == {REVIEW_UNIT: True, CI_UNIT: False}
    private_server.units[CI_UNIT] = True
    assert switch.main(["check", "service"]) == 0
    assert "is off" not in capsys.readouterr().out


@pytest.mark.parametrize("seconds", (5, 30, 55))
@pytest.mark.parametrize("stays", (False, True))
def test_a_runner_between_two_jobs_is_seen_before_the_change(
    private_server, capsys, seconds, stays
) -> None:
    """One reading of the list, or the first and the last, would find it empty."""
    def one_job() -> None:
        private_server.foreign.append("late")
        if not stays:
            private_server.later.append((private_server.now + 5, private_server.foreign.clear))

    private_server.after(TO_PUBLIC[1], seconds, one_job)
    assert confirmed("public") == 2
    assert private_server.changes == TO_PUBLIC[:-1]
    error = capsys.readouterr().err
    assert "runners are registered: late" in error
    assert "The repository is still private" in error
    assert "PUBLIC" not in error


def test_a_runner_that_leaves_the_list_slowly_does_not_stop_public(private_server) -> None:
    runners = private_server._runners
    gone = []
    private_server.after(TO_PUBLIC[1], 20, lambda: gone.append(True))
    private_server._runners = lambda: runners() or ([] if gone else [
        {"name": "leaving", "status": "offline", "busy": False, "labels": [{"name": REVIEW_LABEL}]}
    ])
    assert confirmed("public") == 0
    assert private_server.changes == TO_PUBLIC


@pytest.mark.parametrize("seconds", (0, 30, 55))
def test_a_runner_seen_after_the_change_is_reported_with_the_way_back(
    private_server, capsys, seconds
) -> None:
    private_server.after("public", seconds, lambda: private_server.foreign.append("late"))
    assert confirmed("public") == 2
    assert private_server.changes == TO_PUBLIC
    error = capsys.readouterr().err
    assert "runners are registered: late" in error
    assert "THE REPOSITORY IS PUBLIC" in error
    assert WAY_BACK in error


def test_a_runner_that_is_there_at_the_change_and_leaves_is_reported_too(
    private_server, monkeypatch, capsys
) -> None:
    """It took a job of the public repository, or ended a short one."""
    change = private_server._change

    def with_a_short_job(text: str) -> None:
        change(text)
        if text == "public":
            private_server.foreign.append("short")
            private_server.later.append((private_server.now + 10, private_server.foreign.clear))

    monkeypatch.setattr(private_server, "_change", with_a_short_job)
    assert confirmed("public") == 2
    assert "runners are registered: short" in capsys.readouterr().err


@pytest.mark.parametrize("failing", ("-F private=false", "actions/runners"))
def test_a_failure_from_the_change_on_says_that_it_may_be_public(
    private_server, capsys, failing
) -> None:
    """GitHub can have made the change although its answer was lost."""
    def fail() -> None:
        private_server.fail = {failing: "HTTP 502"}

    if failing == "actions/runners":
        private_server.after("public", 0, fail)
    else:
        fail()
    assert confirmed("public") == 2
    state = "IS" if failing == "actions/runners" else "MAY BE"
    assert (f"HTTP 502. THE REPOSITORY {state} PUBLIC. To make it private at once: {WAY_BACK}"
            in capsys.readouterr().err)


def test_a_public_repository_is_closed_to_runners_without_waiting_for_its_runs(server) -> None:
    """Its services were started, or it was opened by hand: nothing may delay the stop."""
    server.variables["REVIEW_RUNNER"] = REVIEW_LABEL
    server.units = dict.fromkeys(server.units, True)
    server.runs = 3
    server.fail = {"actions/runs": "HTTP 502"}
    assert confirmed("public") == 0
    assert server.changes == TO_PUBLIC[:-1]
    assert server.now >= switch.QUIET_SECONDS


@pytest.mark.parametrize("failing", ("actions/runners", "actions/variables", "contents/"))
def test_a_public_repository_that_cannot_be_read_is_called_public(server, capsys, failing) -> None:
    server.units = dict.fromkeys(server.units, True)
    server.fail = {failing: "HTTP 502"}
    assert confirmed("public") == 2
    error = capsys.readouterr().err
    assert "HTTP 502. THE REPOSITORY IS PUBLIC" in error
    assert WAY_BACK in error
    # The list of runners is not needed to find the services.
    assert server.changes == (TO_PUBLIC[:-1] if failing == "actions/runners" else [])


@pytest.mark.parametrize("failing", (None, "^systemctl --user disable"))
def test_a_public_repository_that_keeps_a_runner_shows_the_way_back(
    server, capsys, failing
) -> None:
    server.units[CI_UNIT] = True
    if failing:
        server.fail = {failing: "HTTP 502"}
    else:
        server.foreign = ["device"]
    assert confirmed("public") == 2
    printed = capsys.readouterr()
    assert "NOTE REVIEW_RUNNER not set" in printed.out
    assert "THE REPOSITORY IS PUBLIC" in printed.err
    assert WAY_BACK in printed.err


def test_a_service_that_cannot_be_stopped_leaves_no_other_one_on(server, capsys) -> None:
    server.units = dict.fromkeys(server.units, True)
    server.fail = {f"^systemctl --user disable --now {re.escape(REVIEW_UNIT)}": "denied"}
    assert confirmed("public") == 2
    assert server.changes == [f"disable {CI_UNIT}"]
    error = capsys.readouterr().err
    assert f"denied; still on after the stop: {REVIEW_UNIT}. THE REPOSITORY IS PUBLIC" in error


def test_a_failed_stop_does_not_say_that_the_services_are_stopped(private_server, capsys) -> None:
    private_server.fail = {"^systemctl --user disable": "denied"}
    assert confirmed("public") == 2
    error = capsys.readouterr().err
    assert f"still on after the stop: {REVIEW_UNIT}, {CI_UNIT}" in error
    assert "The repository is still private, and some of its services may be off" in error


def test_the_quiet_time_is_longer_than_a_restart_of_the_service() -> None:
    unit = (ROOT / ".github/runner/review-runner@.service").read_text("utf-8")
    restart = re.search(r"^RestartSec=(\d+)$", unit, re.M)
    assert restart and switch.QUIET_SECONDS >= 2 * int(restart[1])


@pytest.mark.parametrize("on", (True, False))
def test_check_asks_about_a_variable_that_no_workflow_uses(server, capsys, on) -> None:
    """Its workflow can be on another branch, or gone while its runner still waits for jobs."""
    server.variables |= {"OLD_RUNNER": "old-runner", "REGION": "a value that is not a name"}
    server.units["old-runner.service"] = on
    server.starts_runner = False
    switch.main(["check", "service"])
    assert ("NOTE OLD_RUNNER names old-runner.service, which is on" in
            capsys.readouterr().out) is on


def test_check_finds_the_service_of_a_workflow_that_is_off(server, capsys) -> None:
    server.off.add("tests.yml")
    server.descriptions[CI_UNIT] = "Runs the checks"
    server.units[CI_UNIT] = True
    assert switch.main(["check", "service"]) == 1
    assert f"TODO stop and disable {CI_UNIT}" in capsys.readouterr().out


@pytest.mark.parametrize("leftover", (False, True))
@pytest.mark.parametrize(
    ("value", "reason"),
    (
        (None, "CI_RUNNER not set: a service that it named before is unknown"),
        ("elsewhere", "elsewhere.service of CI_RUNNER is not installed on this server"),
        ("--now", "CI_RUNNER is '--now', which cannot be the name of a service"),
    ),
)
def test_check_says_which_service_it_cannot_tell(server, capsys, value, reason, leftover) -> None:
    """Another service that names the repository, such as an old one, says nothing about it."""
    server.descriptions[CI_UNIT] = "Runs the checks"
    if leftover:
        server.units["old-ci.service"] = False
        server.descriptions["old-ci.service"] = "Old runner for service (CI_RUNNER)"
    server.variables = {"REVIEW_RUNNER": REVIEW_LABEL}
    if value is not None:
        server.variables["CI_RUNNER"] = value
    switch.main(["check", "service"])
    assert f"NOTE {reason}\n" in capsys.readouterr().out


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
        (workflow(ON_PULL_REQUEST, OWN % "DEVICE"), "DEVICE, REVIEW_RUNNER not set: a service"),
    ),
    ids=("label", "label like a hosted one", "expression", "unreadable", "second variable"),
)
@pytest.mark.parametrize("second", (False, True))
def test_check_says_whose_runner_it_cannot_tell(server, capsys, file, reason, second) -> None:
    """Services that are described, as a second one of CI_RUNNER, say nothing about this job."""
    server.files["odd.yml"] = file
    if second:
        server.units["service-ci-2.service"] = False
        server.descriptions["service-ci-2.service"] = "Second runner for service"
    switch.main(["check", "service"])
    assert f"NOTE {reason}" in capsys.readouterr().out


def test_check_does_not_ask_about_a_workflow_that_github_runs_itself(
    server, monkeypatch, capsys
) -> None:
    answer = server._answer

    def with_dependabot(path: str) -> object:
        found = answer(path)
        if path.startswith("/actions/workflows"):
            found["workflows"].append(
                {"path": "dynamic/dependabot/dependabot-updates", "state": "active"}
            )
        return found

    monkeypatch.setattr(server, "_answer", with_dependabot)
    assert switch.main(["check", "service"]) == 0
    out = capsys.readouterr().out
    assert "WORKFLOW dependabot-updates (GitHub)" in out
    assert "NOTE dependabot-updates" not in out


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


@pytest.mark.parametrize("start", ("server", "private_server"))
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
    request, capsys, action, query, start
) -> None:
    """Without the user bus systemctl prints nothing, which does not mean that a service is off."""
    server = request.getfixturevalue(start)
    server.fail = {f"^systemctl --user {query}": NO_BUS}
    confirm = [] if action == "check" else ["--confirm", SLUG]
    assert switch.main([action, "service", *confirm]) == 2
    assert server.changes == []
    assert NO_BUS in capsys.readouterr().err


@pytest.mark.parametrize("gap", ("Id=", "LoadState=", "ActiveState=", "UnitFileState="))
def test_a_gap_in_the_answer_of_systemd_is_an_error(server, monkeypatch, gap) -> None:
    show = server._show
    monkeypatch.setattr(server, "_show", lambda unit: "".join(
        line for line in show(unit).splitlines(True)
        if not line.startswith((gap, "Names=" if gap == "Id=" else gap))
    ))
    assert confirmed("private") == 2
    assert server.changes == []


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
    assert confirmed("private") == 2
    assert confirmed("public") == 2
    assert switch.main(["check", "service"]) == 2
    assert server.changes == []
    assert "'jhw7500/Service': use that name" in capsys.readouterr().err


@pytest.mark.parametrize("action", ("private", "public"))
def test_a_login_without_the_right_to_administer_changes_nothing(server, capsys, action) -> None:
    server.admin = False
    server.units[CI_UNIT] = True
    assert confirmed(action) == 2
    assert server.changes == []
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_an_answer_that_cannot_be_read_changes_nothing(server) -> None:
    for path in ("actions/workflows", "actions/variables", "actions/runs", "pulls", "contents/"):
        server.fail = {path: "HTTP 500"}
        assert confirmed("private") == 2, path
        assert server.changes == []


def test_an_answer_that_cannot_be_read_stops_nothing_and_opens_nothing(private_server) -> None:
    for path in ("actions/workflows", "actions/variables", "actions/runs", "actions/runners",
                 "contents/"):
        private_server.fail = {path: "HTTP 500"}
        assert confirmed("public") == 2, path
        assert private_server.changes == []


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


def test_check_reports_a_service_whose_runner_never_comes_online(private_server, capsys) -> None:
    """As with a service that fails at each start: systemd calls it activating."""
    private_server.labels[CI_UNIT] = "another-label"
    assert switch.main(["check", "service"]) == 1
    out = capsys.readouterr().out
    assert f"TODO see why {CI_UNIT} has no online runner" in out
    assert "SUMMARY todo=1\n" in out


def test_check_reports_a_service_whose_runner_is_registered_but_offline(
    private_server, capsys
) -> None:
    runners = private_server._runners
    private_server._runners = lambda: [{**runner, "status": "offline"} for runner in runners()]
    assert switch.main(["check", "service"]) == 1
    assert f"TODO see why {CI_UNIT} has no online runner" in capsys.readouterr().out


def test_check_waits_for_a_runner_between_two_jobs(private_server, monkeypatch) -> None:
    def sleep(seconds: float) -> None:
        private_server.now += seconds
        private_server.starts_runner = private_server.now >= 60

    private_server.starts_runner = False
    monkeypatch.setattr(switch.time, "sleep", sleep)
    assert switch.main(["check", "service"]) == 0
    assert private_server.now == 60


def test_check_does_not_wait_for_a_service_that_is_off(private_server, capsys) -> None:
    private_server.units[CI_UNIT] = False
    assert switch.main(["check", "service"]) == 1
    assert private_server.now == 0
    assert "SUMMARY todo=1\n" in capsys.readouterr().out


def test_check_reports_a_runner_of_a_public_repository(server, capsys) -> None:
    server.foreign = ["device"]
    assert switch.main(["check", "service"]) == 1
    assert "TODO remove runner device: the repository is public" in capsys.readouterr().out


def test_check_reports_every_service_that_is_on_in_a_public_repository(server, capsys) -> None:
    """Also one that only starts with the server, and one that no variable names."""
    server.variables = {}
    server.enabled = {REVIEW_UNIT}
    server.units[CI_UNIT] = True
    server.starts_runner = False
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
