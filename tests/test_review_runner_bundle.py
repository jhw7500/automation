"""The self-hosted review runner starts only for a private repository and stays isolated.

`docker` and `gh` are recording stand-ins, and PATH holds nothing that could reach the real ones.
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / ".github/runner"
RUN_ONCE = RUNNER / "run-once.sh"
HOOK = RUNNER / "require-private.sh"
HOOK_IN_IMAGE = "/opt/review-runner/require-private.sh"
KILL_RUNNER = "\tkill -KILL -1\n"
REMOVE = "docker [rm] [-f] [review-runner-service] [review-net-service]"
LOGIN_CHECK = "gh [auth] [token]"
NETWORK_RULES = """\
*filter
:OUTPUT DROP
-A OUTPUT -o lo -j ACCEPT
-A OUTPUT -d 1.1.1.1 -p udp --dport 53 -j ACCEPT
-A OUTPUT -d 1.1.1.1 -p tcp --dport 53 -j ACCEPT
-A OUTPUT -d 8.8.8.8 -p udp --dport 53 -j ACCEPT
-A OUTPUT -d 8.8.8.8 -p tcp --dport 53 -j ACCEPT
-A OUTPUT -d 10.0.0.0/8 -j REJECT
-A OUTPUT -d 100.64.0.0/10 -j REJECT
-A OUTPUT -d 169.254.0.0/16 -j REJECT
-A OUTPUT -d 172.16.0.0/12 -j REJECT
-A OUTPUT -d 192.168.0.0/16 -j REJECT
-A OUTPUT -p tcp --dport 443 -j ACCEPT
-A OUTPUT -j REJECT
COMMIT
"""

STAND_IN = """#!/bin/bash
printf '%s' "${0##*/}" >>"$CALLS"
printf ' [%s]' "$@" >>"$CALLS"
printf '\\n' >>"$CALLS"
"""
DOCKER = STAND_IN + """
case "$*" in
*iptables-restore) cat >"$CALLS.rules"; exit "$RULES_RC" ;;
*"test -x"*) exit "$HOOK_RC" ;;
esac
"""
GH = STAND_IN + """
case "$*" in
"auth token") [ "$LOGIN" = yes ] || { echo 'no oauth token found for github.com' >&2; exit 1; }; echo made-up-token ;;
*generate-jitconfig*) printf '41\\nACTIONS_RUNNER_INPUT_JITCONFIG=one-job\\n' ;;
*DELETE*) ;;
*) [ "$PRIVATE" != error ] || exit 1; printf '%s\\n' "$PRIVATE" ;;
esac
"""


@pytest.fixture
def run_once(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in (("docker", DOCKER), ("gh", GH)):
        (tools / name).write_text(body, encoding="utf-8")
        (tools / name).chmod(0o755)
    for name in ("cat", "date", "head", "mktemp", "rm", "tail"):
        (tools / name).symlink_to(shutil.which(name))
    calls = tmp_path / "calls"

    def run(*arguments: str, private: str = "true", rules_rc: int = 0, hook_rc: int = 0, login: str = "yes"):
        calls.write_text("", encoding="utf-8")
        result = subprocess.run(
            ["/bin/bash", str(RUN_ONCE), *arguments],
            env={
                "PATH": str(tools), "TMPDIR": str(tmp_path), "CALLS": str(calls),
                "PRIVATE": private, "RULES_RC": str(rules_rc), "HOOK_RC": str(hook_rc), "LOGIN": login,
            },
            capture_output=True, text=True, check=False, timeout=30,
        )
        return result, calls.read_text(encoding="utf-8").splitlines()

    return run


def started_jobs(calls: list[str]) -> list[str]:
    return [call for call in calls if "[./run.sh]" in call]


def registrations(calls: list[str]) -> list[str]:
    return [call for call in calls if "generate-jitconfig" in call]


@pytest.mark.parametrize("private", ("false", "null", "", "error"))
def test_nothing_starts_unless_the_repository_is_known_to_be_private(run_once, private):
    result, calls = run_once("example/service", private=private)
    assert result.returncode != 0
    # A runner that a killed run left waiting is removed all the same.
    assert calls == [REMOVE, LOGIN_CHECK, "gh [api] [repos/example/service] [--jq] [.private]"]
    assert result.stderr == "example/service is not known to be private: not starting a runner\n"


@pytest.mark.parametrize("private", ("true", "error"))
def test_a_login_that_cannot_be_read_is_named_as_the_reason(run_once, private):
    """A locked keyring makes GitHub hide a private repository, so nothing may be asked of it first."""
    result, calls = run_once("example/service", login="no", private=private)
    assert result.returncode != 0
    assert calls == [REMOVE, LOGIN_CHECK]
    assert "no oauth token found" in result.stderr
    assert "unlock" in result.stderr
    assert "private" not in result.stderr


@pytest.mark.parametrize(
    "arguments", ((), ("",), ("service",), ("a/b/c",), ("a/b c",), ("a/$(id)",), ("a/b\nc",))
)
def test_a_malformed_repository_is_refused_before_any_call(run_once, arguments):
    result, calls = run_once(*arguments)
    assert result.returncode == 2
    assert calls == []


def test_a_private_repository_gets_one_isolated_job(run_once, tmp_path):
    """The two containers are compared whole: any added option could undo the isolation."""
    result, calls = run_once("example/service")
    assert result.returncode == 0, result.stderr
    assert "made-up-token" not in result.stdout + result.stderr

    [registration] = registrations(calls)
    assert "[labels[]=review-runner-service]" in registration
    assert registration.count("labels[]") == 1

    [job] = started_jobs(calls)
    assert re.sub(r"\[[^]]*/env\]", "[ENV]", job) == (
        "docker [run] [--rm] [--name] [review-runner-service]"
        " [--network] [container:review-net-service] [--env-file] [ENV]"
        f" [--env] [ACTIONS_RUNNER_HOOK_JOB_STARTED={HOOK_IN_IMAGE}]"
        " [--env] [ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=0]"
        " [--cap-drop] [ALL] [--security-opt] [no-new-privileges]"
        " [--cpus] [6] [--memory] [8g] [--pids-limit] [1024] [review-runner] [./run.sh]"
    )
    network = (
        "docker [run] [-d] [--name] [review-net-service]"
        " [--cap-drop] [ALL] [--security-opt] [no-new-privileges]"
        " [--cap-add] [NET_ADMIN] [--user] [root]"
        " [--dns] [1.1.1.1] [--dns] [8.8.8.8] [--dns-option] [timeout:1]"
        " [--sysctl] [net.ipv6.conf.all.disable_ipv6=1]"
        " [--entrypoint] [sleep] [review-runner] [infinity]"
    )
    assert [call for call in calls if call.startswith("docker [run]")] == [network, job]
    assert (tmp_path / "calls.rules").read_text(encoding="utf-8") == NETWORK_RULES

    rules = calls.index("docker [exec] [-i] [review-net-service] [iptables-restore]")
    assert calls.index(network) < rules < calls.index(registration) < calls.index(job)
    assert "gh [api] [-X] [DELETE] [repos/example/service/actions/runners/41]" in calls


@pytest.mark.parametrize("failure", ("rules_rc", "hook_rc"))
def test_nothing_registers_without_the_network_rules_and_the_hook(run_once, failure):
    result, calls = run_once("example/service", **{failure: 1})
    assert result.returncode != 0
    assert registrations(calls) == []
    assert started_jobs(calls) == []


def test_repositories_never_touch_each_others_containers(run_once):
    """`docker rm -f` with a shared name would end another repository's running job."""
    names = {}
    for repository in ("service", "service-net", "wlan-driver-v2", "wlan-driver-runner"):
        _, calls = run_once(f"example/{repository}")
        removed = {
            name.strip("[]")
            for call in calls if call.startswith("docker [rm]")
            for name in call.split(" ")[3:]
        }
        assert len(removed) == 2
        names[repository] = removed
    everything = [name for removed in names.values() for name in removed]
    assert len(everything) == len(set(everything))
    assert not {"wlan-driver-runner", "wlan-driver-runner-net"} & set(everything)


def test_the_service_starts_the_installed_script_for_its_own_repository():
    unit = (RUNNER / "review-runner@.service").read_text(encoding="utf-8")
    assert "ExecStart=%h/.local/share/review-runner/run-once.sh jhw7500/%i\n" in unit
    assert "\nRestart=always\n" in unit


def test_the_image_carries_the_hook_where_the_runner_looks_for_it():
    lines = (RUNNER / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert f"COPY --chmod=755 require-private.sh {HOOK_IN_IMAGE}" in lines
    assert "ENV LANG=C.UTF-8" in lines
    assert lines[-1] == "USER runner"


@pytest.mark.parametrize(
    "needed",
    ({"libtk8.6", "xauth", "xvfb"}, {"gcc", "libc6-dev", "make"}, {"ripgrep", "shellcheck"}),
    ids=("open-a-window", "compile-c", "check-files"),
)
def test_the_image_has_what_a_repository_needs_for_its_tests(needed):
    """A job cannot add these itself: the container refuses sudo."""
    text = (RUNNER / "Dockerfile").read_text(encoding="utf-8")
    [packages] = re.findall(r"apt-get install -y --no-install-recommends (.+) \\\n", text)
    assert needed <= set(packages.split())


@pytest.fixture
def harmless_hook(tmp_path):
    """The hook with its kill replaced. The real one would end every process of this user."""
    source = HOOK.read_text(encoding="utf-8")
    assert source.count("kill") == 1 and source.count(KILL_RUNNER) == 1
    guarded = "if [ -O /proc/1 ]; then\n" + KILL_RUNNER + "fi\nexit 1\n"
    assert source.endswith(guarded)
    copy = tmp_path / "hook.sh"
    copy.write_text(source.replace(guarded, "exit 97\n"), encoding="utf-8")
    return copy


@pytest.mark.parametrize(
    ("event", "expected"),
    (
        ('{"repository": {"private": true}}', 0),
        ('{"repository": {"private": false}}', 97),
        ('{"repository": {"private": null}}', 97),
        ('{"repository": {}}', 97),
        ('{"schedule": "0 0 * * *"}', 97),
        ("not json", 97),
        ("", 97),
        (None, 97),
    ),
)
def test_the_hook_lets_only_a_private_event_through(harmless_hook, tmp_path, event, expected):
    if not Path("/usr/bin/jq").is_file():
        pytest.skip("needs /usr/bin/jq")
    path = tmp_path / "event.json"
    if event is not None:
        path.write_text(event, encoding="utf-8")
    # A `jq` that an earlier job or image change puts first in PATH must not decide.
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "jq").write_text("#!/bin/sh\necho true\n", encoding="utf-8")
    (planted / "jq").chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(harmless_hook)],
        env={"PATH": f"{planted}:/usr/bin:/bin", "GITHUB_EVENT_PATH": str(path)},
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == expected, result.stderr
