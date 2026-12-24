import subprocess
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from scripts import pin_only_rollout as pin
from scripts.prepare_workflow_rollout import FileChange

OLD = SimpleNamespace(ref="v1.96", commit="1" * 40)
NEW = SimpleNamespace(ref="v1.97", commit="2" * 40)
BASE, HEAD = "3" * 40, "4" * 40
CONFIG = FileChange(
    PurePosixPath(".github/workflow-config.yml"),
    f"automation_ref: {OLD.ref}\nautomation_commit: {OLD.commit}\n".encode(),
    f"automation_ref: {NEW.ref}\nautomation_commit: {NEW.commit}\n".encode(),
    "100644", "100644",
)
USES = b"    uses: jhw7500/automation/.github/workflows/claude.yml@"
CALLER = FileChange(
    PurePosixPath(".github/workflows/claude.yml"),
    USES + OLD.commit.encode() + b"\n", USES + NEW.commit.encode() + b"\n",
    "100644", "100644",
)


def test_only_pins():
    pin.require_pins((CONFIG, CALLER), OLD, NEW)


@pytest.mark.parametrize("change", [
    replace(CALLER, before=None), replace(CALLER, after=None),
    replace(CALLER, before_mode="100755"), replace(CALLER, after_mode="100755"),
    replace(CALLER, after=CALLER.after + b"# changed\n"),
    replace(CALLER, after=CALLER.after.replace(b"claude", b"gemini")),
    replace(CALLER, path=PurePosixPath("src/app.py")),
    replace(CALLER, before=b"# " + CALLER.before, after=b"# " + CALLER.after),
    replace(CONFIG, after=CONFIG.after + b"enabled: true\n"),
])
def test_extra_change_needs_review(change):
    with pytest.raises(pin.Blocked):
        pin.require_pins((CONFIG, CALLER, change), OLD, NEW)


AUDIT = dict(__typename="CheckRun", name="audit / audit", workflowName="Commit evidence audit",
             status="COMPLETED", conclusion="SUCCESS", detailsUrl="audit/1")
TARGET = pin.Target("jhw7500/example", "main", BASE, "automation/common-workflows-v1.97", HEAD,
                    "title", "body")
PR = dict(state="OPEN", isDraft=False, isCrossRepository=False, baseRefName="main",
          headRefName=TARGET.branch, baseRefOid=BASE, headRefOid=HEAD, title="title",
          body="body\r\n", labels=[{"name": "review:skip"}], reviewDecision="",
          mergeStateStatus="CLEAN", statusCheckRollup=[AUDIT])


@pytest.mark.parametrize("diff", [
    dict(headRefOid=BASE), dict(baseRefOid=HEAD), dict(isDraft=True),
    dict(isCrossRepository=True), dict(headRefName="other"), dict(baseRefName="other"),
    dict(title="other"), dict(body="other"), dict(state="CLOSED"), dict(labels=[]),
    dict(labels=PR["labels"] + [{"name": "review:request"}]),
    dict(reviewDecision="CHANGES_REQUESTED"), dict(reviewDecision="REVIEW_REQUIRED"),
    dict(statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="FAILURE")]),
    dict(statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="CANCELLED")]),
    dict(statusCheckRollup=[AUDIT, dict(__typename="StatusContext", state="ERROR")]),
])
def test_blocked_pr(diff):
    with pytest.raises(pin.Blocked):
        pin.ready_checks(dict(PR, **diff), TARGET)


@pytest.mark.parametrize("checks", [
    [], [dict(AUDIT, conclusion="SKIPPED")], [dict(AUDIT, workflowName="Other")],
    [AUDIT, dict(AUDIT, status="QUEUED", conclusion="")],
    [AUDIT, dict(__typename="StatusContext", state="PENDING")],
])
def test_wait_for_audit_and_ci(checks):
    assert pin.ready_checks(dict(PR, statusCheckRollup=checks), TARGET) is None


def test_stable_checks_before_merge(monkeypatch):
    extra = dict(PR, statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="SKIPPED")])
    views = iter([PR, extra, extra, dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})])
    calls = []
    monkeypatch.setattr(pin, "view", lambda *args: next(views))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: calls.append(seconds))
    def run(args):
        calls.append(args)
        return '{"parents":[{"sha":"' + BASE + '"},{"sha":"' + HEAD + '"}]}'

    monkeypatch.setattr(pin.fleet_git, "run", run)
    pin.wait_and_merge(TARGET, 12, 300)
    assert calls[:2] == [pin.INTERVAL, pin.INTERVAL]
    assert calls[2] == ["gh", "pr", "merge", "12", "--repo", TARGET.repo,
                        "--merge", "--match-head-commit", HEAD]
    assert calls[3] == ["gh", "api", f"repos/{TARGET.repo}/git/commits/{BASE}"]
    assert len(calls) == 4



def test_changed_head_during_ci_never_merges(monkeypatch):
    views = iter([PR, dict(PR, headRefOid=BASE)])
    monkeypatch.setattr(pin, "view", lambda *args: next(views))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(pin.fleet_git, "run", lambda args: pytest.fail("unexpected merge"))
    with pytest.raises(pin.Blocked, match="identity"):
        pin.wait_and_merge(TARGET, 12, 300)


LOST = pin.fleet_git.FleetGitError("command failed (gh, rc=1)")
MERGED = dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})
PARENTS = pin.json.dumps({"parents": [{"sha": BASE}, {"sha": HEAD}]})


def answers(monkeypatch, views, runs):
    """Replay GitHub answers in order; an exception stands for a lost answer."""
    calls = []

    def replay(name, items):
        items = iter(items)

        def answer(*args):
            calls.append(name if name == "view" else args[0][1])
            item = next(items)
            if isinstance(item, Exception):
                raise item
            return item
        return answer

    monkeypatch.setattr(pin, "view", replay("view", views))
    monkeypatch.setattr(pin.fleet_git, "run", replay("run", runs))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: calls.append("sleep"))
    return calls


def test_a_lost_answer_while_waiting_is_read_again(monkeypatch, capsys):
    calls = answers(monkeypatch, [PR, LOST, PR, PR, MERGED], ["", PARENTS])
    pin.wait_and_merge(TARGET, 12, 300)
    # The lost answer also restarts the two equal results that a merge needs.
    assert calls == ["view", "sleep"] * 3 + ["view", "pr", "view", "api"]
    assert "MERGED" in capsys.readouterr().out


def test_an_unreadable_pull_request_stops_without_merging(monkeypatch):
    calls = answers(monkeypatch, [LOST] * 10, [])
    with pytest.raises(pin.fleet_git.FleetGitError):
        pin.wait_and_merge(TARGET, 12, 300)
    assert calls == ["view", "sleep", "view", "sleep", "view"]


@pytest.mark.parametrize("views,runs", [
    ([PR, PR, LOST, MERGED], ["", PARENTS]),
    ([PR, PR, MERGED], ["", LOST, PARENTS]),
])
def test_a_lost_answer_after_the_merge_is_read_again(monkeypatch, capsys, views, runs):
    calls = answers(monkeypatch, views, runs)
    pin.wait_and_merge(TARGET, 12, 300)
    assert calls.count("pr") == 1
    assert "MERGED" in capsys.readouterr().out


@pytest.mark.parametrize("views,runs,message", [
    ([PR, PR] + [LOST] * 10, [""], "merge command succeeded"),
    ([PR, PR, MERGED], ["", *[LOST] * 10], "merge command succeeded"),
    ([PR, PR], [LOST], "merge command failed"),
    ([PR, PR, dict(MERGED, mergeCommit=None)], [""], "invalid merge commit"),
])
def test_an_unconfirmed_merge_says_so_and_is_not_repeated(monkeypatch, capsys, views, runs, message):
    calls = answers(monkeypatch, views, runs)
    with pytest.raises(pin.Blocked, match=message):
        pin.wait_and_merge(TARGET, 12, 300)
    assert calls.count("pr") == 1
    assert "MERGED" not in capsys.readouterr().out


@pytest.mark.parametrize("flags", [["--confirm"], ["--pr", "2"], ["--pr", "0", "--confirm"]])
def test_no_partial_authorization(flags):
    args = ["--repo", "example", "--base", "main", "--base-sha", BASE, "--head", HEAD,
            "--from-ref", OLD.ref, "--to-ref", NEW.ref, "--body-file", "body"]
    with pytest.raises(SystemExit) as error:
        pin.main(args + flags)
    assert error.value.code == 2


@pytest.mark.parametrize("failure", ["none", "old drift", "new change", "base moved", "unknown base",
                                     "wrong ref", "wrong commit", "wrong repo", "wrong branch",
                                     "invalid message", "auto message"])
def test_verify_binds_render_and_remote_branch(monkeypatch, tmp_path, failure):
    profile = SimpleNamespace(additional_branches=("ported",))
    config = SimpleNamespace(owner="jhw7500", profiles={"example": profile})
    old = SimpleNamespace(**vars(OLD), config=config)
    new = SimpleNamespace(**vars(NEW), config=config)
    body = tmp_path / "body"
    body.write_text("""### Contract version
v1

### Summary
Update the workflow pins.

### Changes
- Update release references.

### Validation
- Checked the rendered workflow bytes.

### Impact and risks
The consumer will use the new workflow version.

### Related issue
Refs https://github.com/jhw7500/automation/issues/168
""")
    marker = f"- Fleet target `jhw7500/example` `ported` `{NEW.ref}` `{NEW.commit}`"
    wrong = {"wrong ref": NEW.ref, "wrong commit": NEW.commit, "wrong repo": "example",
             "wrong branch": "ported"}
    if failure in wrong:
        marker = marker.replace(wrong[failure], "other")
    body.write_text(body.read_text().replace("### Changes", "### Changes\n" + marker))
    args = SimpleNamespace(repo="example", base="other" if failure == "unknown base" else "ported",
                           base_sha=BASE, head=HEAD, actionlint=None, body_file=body)
    def git(*cmd):
        return subprocess.check_output(["git", *cmd], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    message = pin.fleet_git.commit_message(NEW.ref, change_reference="https://github.com/jhw7500/automation/pull/269")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "--allow-empty", "--no-gpg-sign", "-m", message)
    if failure in ("invalid message", "auto message"):
        invalid = "Merge branch 'other'" if failure == "auto message" else "ci: missing evidence"
        git("-c", "user.name=Test", "-c", "user.email=test@example.com",
            "commit", "--allow-empty", "--no-gpg-sign", "-m", invalid)
    args.head = git("rev-parse", "HEAD")
    git("checkout", "-q", "--detach", "HEAD^" if failure in ("invalid message", "auto message") else "HEAD")
    snap = SimpleNamespace(path=tmp_path, default_branch="main", base_sha=BASE)
    monkeypatch.setattr(pin.fleet_git, "clone_branch", lambda *a: snap)
    monkeypatch.setattr(pin.fleet_git, "refetch_branch", lambda s: HEAD if failure == "base moved" else BASE)
    changes = (CONFIG, replace(CALLER, after=b"other") if failure == "new change" else CALLER)
    plan = SimpleNamespace(status="drift", changes=changes)
    previous = SimpleNamespace(status="drift" if failure == "old drift" else "current")
    calls = []

    def render(snapshot, release, repo, *, bootstrap):
        assert not bootstrap
        return previous if release is old else plan

    monkeypatch.setattr(pin.fleet, "render_rollout_plan", render)
    monkeypatch.setattr(pin.fleet, "validate_managed_result", lambda *a, **kw: calls.append(a[2]))
    monkeypatch.setattr(pin.fleet, "validate_existing_branch",
                        lambda *a, **kw: calls.append((a, kw["branch"])))
    if failure != "none":
        with pytest.raises(pin.Blocked):
            pin.verify(args, old, new, tmp_path)
        return
    result = pin.verify(args, old, new, tmp_path)
    assert result.branch == pin.fleet.rollout_branch(NEW.ref, "ported", "main")
    assert calls == [plan, ((snap, args.head, BASE, plan), result.branch)]
    assert result.body == body.read_text()

@pytest.mark.parametrize("parents", [[], [HEAD, BASE], ["5" * 40, HEAD], [BASE, "6" * 40]])
def test_changed_merge_parents_are_not_reported_as_success(monkeypatch, parents, capsys):
    views = iter([PR, PR, dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})])
    monkeypatch.setattr(pin, "view", lambda *args: next(views))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(pin.fleet_git, "run", lambda args: pin.json.dumps(
        {"parents": [{"sha": sha} for sha in parents]}))
    with pytest.raises(pin.Blocked, match="parents"):
        pin.wait_and_merge(TARGET, 12, 300)
    assert "MERGED" not in capsys.readouterr().out
