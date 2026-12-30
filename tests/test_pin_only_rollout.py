from contextlib import nullcontext
from itertools import repeat
import subprocess
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from scripts import pin_only_rollout as pin
from scripts.prepare_workflow_rollout import FileChange, ManagedResult, RenderPlan
from scripts.validate_change_evidence import validate_text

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
CHECK = dict(AUDIT, workflowName="Station CI", name="unit")
STATUS = dict(__typename="StatusContext", context="ci/build", state="SUCCESS", targetUrl="ci/1")
BASE_REF = ["gh", "api", f"repos/{TARGET.repo}/git/ref/heads/main"]


def with_base(run, bases=None):
    """Answer the base branch read as GitHub does and pass every other command on."""
    bases = iter(bases or repeat(BASE))

    def answer(args):
        if args != BASE_REF:
            return run(args)
        sha = next(bases)
        if isinstance(sha, Exception):
            raise sha
        return pin.json.dumps({"ref": "refs/heads/main", "node_id": "REF_1", "url": "ref/1",
                               "object": {"sha": sha, "type": "commit", "url": "commit/1"}})
    return answer


@pytest.mark.parametrize("diff", [
    dict(headRefOid=BASE), dict(baseRefOid=HEAD), dict(isDraft=True),
    dict(isCrossRepository=True), dict(headRefName="other"), dict(baseRefName="other"),
    dict(title="other"), dict(body="other"), dict(state="CLOSED"), dict(labels=[]),
    dict(labels=PR["labels"] + [{"name": "review:request"}]),
    dict(reviewDecision="CHANGES_REQUESTED"), dict(reviewDecision="REVIEW_REQUIRED"),
    dict(statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="FAILURE")]),
    dict(statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="CANCELLED")]),
    dict(statusCheckRollup=[AUDIT, dict(STATUS, state="ERROR")]),
])
def test_blocked_pr(diff):
    with pytest.raises(pin.Blocked):
        pin.ready_checks(dict(PR, **diff), TARGET)


@pytest.mark.parametrize("diff,names", [
    (dict(headRefOid=BASE), "headRefOid"),
    (dict(title="other", body="other"), "title, body"),
    (dict(labels=[]), "labels"),
    (dict(isDraft=True, reviewDecision="CHANGES_REQUESTED"), "isDraft, reviewDecision"),
    (dict(statusCheckRollup=[AUDIT, dict(CHECK, conclusion="FAILURE"), dict(STATUS, state="ERROR")]),
     "Station CI / unit (FAILURE), ci/build (ERROR)"),
    # A check from a GitHub App has no workflow.
    (dict(statusCheckRollup=[AUDIT, dict(CHECK, workflowName="", conclusion="TIMED_OUT")]), "unit (TIMED_OUT)"),
])
def test_a_blocked_pr_names_what_blocks_it(diff, names):
    with pytest.raises(pin.Blocked) as error:
        pin.ready_checks(dict(PR, **diff), TARGET)
    assert str(error.value).endswith(": " + names)


@pytest.mark.parametrize("checks", [
    [], [dict(AUDIT, conclusion="SKIPPED")], [dict(AUDIT, workflowName="Other")],
    [AUDIT, dict(AUDIT, status="QUEUED", conclusion="")],
    [AUDIT, dict(STATUS, state="PENDING")],
])
def test_wait_for_audit_and_ci(checks):
    assert pin.ready_checks(dict(PR, statusCheckRollup=checks), TARGET) is None


@pytest.mark.parametrize("views,names", [
    ([dict(PR, statusCheckRollup=[AUDIT, dict(CHECK, status="QUEUED", conclusion=""),
                                  dict(STATUS, state="PENDING")])], "Station CI / unit, ci/build"),
    ([dict(PR, statusCheckRollup=[])], "a successful Commit evidence audit"),
    ([dict(PR, mergeStateStatus="BLOCKED")], "mergeStateStatus BLOCKED"),
    ([PR, dict(PR, statusCheckRollup=[AUDIT, CHECK])], "a second equal result"),
    ([PR, pin.fleet_git.FleetGitError("command failed (gh, rc=1)")], "an answer from GitHub"),
])
def test_a_timeout_names_what_was_missing(monkeypatch, views, names):
    now = [0]
    answers(monkeypatch, [view for _ in range(5) for view in views], [])
    monkeypatch.setattr(pin.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    with pytest.raises(pin.Blocked) as error:
        pin.wait_and_merge(TARGET, 12, 4 * pin.INTERVAL)
    assert str(error.value) == "timed out waiting for stable CI: " + names


@pytest.mark.parametrize("bases", [["5" * 40], [BASE, "5" * 40]])
def test_a_moved_base_never_merges_although_the_pull_request_shows_the_old_one(monkeypatch, bases):
    calls = answers(monkeypatch, [PR, PR, MERGED], ["", PARENTS], bases)
    with pytest.raises(pin.Blocked, match="base moved to " + "5" * 40):
        pin.wait_and_merge(TARGET, 12, 300)
    assert calls == ["view", "sleep"] * (len(bases) - 1) + ["view"]


def test_stable_checks_before_merge(monkeypatch):
    extra = dict(PR, statusCheckRollup=[AUDIT, dict(AUDIT, conclusion="SKIPPED")])
    views = iter([PR, extra, extra, dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})])
    calls = []
    monkeypatch.setattr(pin, "view", lambda *args: next(views))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: calls.append(seconds))
    def run(args):
        calls.append(args)
        return '{"parents":[{"sha":"' + BASE + '"},{"sha":"' + HEAD + '"}]}'

    monkeypatch.setattr(pin.fleet_git, "run", with_base(run))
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
    monkeypatch.setattr(pin.fleet_git, "run", with_base(lambda args: pytest.fail("unexpected merge")))
    with pytest.raises(pin.Blocked, match="identity"):
        pin.wait_and_merge(TARGET, 12, 300)


LOST = pin.fleet_git.FleetGitError("command failed (gh, rc=1)")
MERGED = dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})
PARENTS = pin.json.dumps({"parents": [{"sha": BASE}, {"sha": HEAD}]})


def answers(monkeypatch, views, runs, bases=None):
    """Replay GitHub answers in order; an exception stands for a lost answer. Base reads are not recorded."""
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
    monkeypatch.setattr(pin.fleet_git, "run", with_base(replay("run", runs), bases))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: calls.append("sleep"))
    return calls


def test_a_lost_answer_while_waiting_is_read_again(monkeypatch, capsys):
    calls = answers(monkeypatch, [PR, LOST, PR, PR, MERGED], ["", PARENTS])
    pin.wait_and_merge(TARGET, 12, 300)
    # The lost answer also restarts the two equal results that a merge needs.
    assert calls == ["view", "sleep"] * 3 + ["view", "pr", "view", "api"]
    assert "MERGED" in capsys.readouterr().out


def test_a_lost_base_answer_is_read_again_and_never_merges_by_itself(monkeypatch):
    calls = answers(monkeypatch, [PR, PR, PR, PR, MERGED], ["", PARENTS], [BASE, LOST, BASE, BASE])
    pin.wait_and_merge(TARGET, 12, 300)
    assert calls == ["view", "sleep"] * 3 + ["view", "pr", "view", "api"]
    calls = answers(monkeypatch, [PR] * 10, [], [LOST] * 10)
    with pytest.raises(pin.fleet_git.FleetGitError):
        pin.wait_and_merge(TARGET, 12, 300)
    assert calls == ["view", "sleep", "view", "sleep", "view"]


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

REFERENCE = "https://github.com/jhw7500/automation/issues/305"
PREPARE = ["--repo", "example", "--base", "ported", "--from-ref", OLD.ref, "--to-ref", NEW.ref]


def git(path, *args):
    return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                    *args], cwd=path, text=True).strip()


@pytest.fixture
def consumer(monkeypatch, tmp_path):
    """One consumer whose GitHub remote is a local bare repository. Git runs for real."""
    seed, origin = tmp_path / "seed", tmp_path / "origin.git"
    for change in (CONFIG, CALLER):
        path = seed / change.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(change.before)
    (seed / "app.py").write_text("print()\n")
    git(tmp_path, "init", "-q", "-b", "ported", str(seed))
    git(seed, "add", "--all")
    git(seed, "commit", "-q", "--no-gpg-sign", "-m", "base")
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    base = git(seed, "rev-parse", "HEAD")
    config = SimpleNamespace(owner="jhw7500", profiles={"example": SimpleNamespace(
        additional_branches=("ported",))})
    changes = (CONFIG, CALLER)
    catalog = SimpleNamespace(managed_paths={c.path for c in changes}, entries=[
        SimpleNamespace(path=c.path, kind="required") for c in changes])
    state = SimpleNamespace(
        origin=origin, base=base, changes=changes, previous="current", history=(), checked=[],
        old=SimpleNamespace(**vars(OLD), config=config, catalog=catalog),
        new=SimpleNamespace(**vars(NEW), config=config, catalog=catalog))

    def clone(owner, repo, workspace, branch):
        assert (owner, repo) == ("jhw7500", "example")
        path = workspace / repo
        git(workspace, "clone", "-q", "--single-branch", "--branch", branch, str(origin), str(path))
        return pin.fleet_git.RepositorySnapshot(path, "main", git(path, "rev-parse", "HEAD"),
                                                frozenset(), frozenset(), branch)

    def render(snapshot, release, repo, *, bootstrap):
        if release is state.old:
            return SimpleNamespace(status=state.previous)
        return RenderPlan("drift", "pins differ", state.changes, frozenset(), frozenset(),
                          tuple(ManagedResult(c.path, c.after, "100644") for c in state.changes),
                          snapshot.base_sha)

    def remote_branch(snapshot, branch):
        found = git(snapshot.path, "ls-remote", "origin", f"refs/heads/{branch}")
        return found.split()[0] if found else None

    monkeypatch.setattr(pin.fleet_git, "clone_branch", clone)
    monkeypatch.setattr(pin.fleet_git, "remote_branch_sha", remote_branch)
    monkeypatch.setattr(pin.fleet_git, "refetch_branch", lambda snapshot: state.base)
    monkeypatch.setattr(pin.fleet_git, "list_rollout_prs", lambda *args: state.history)
    monkeypatch.setattr(pin.fleet_git, "verify_change_reference", state.checked.append)
    monkeypatch.setattr(pin.fleet, "render_rollout_plan", render)
    monkeypatch.setattr(pin.fleet, "validate_managed_result", lambda *args, **kw: state.checked.append("render"))
    monkeypatch.setattr(pin, "materialize_release_bundle", lambda automation, ref, remote: nullcontext(
        {OLD.ref: state.old, NEW.ref: state.new}[ref]))
    return state


def prepare(target, *flags):
    return pin.main([*PREPARE, "--change-reference", REFERENCE, "--prepare", str(target), *flags])


def test_a_prepared_update_passes_the_check_once_it_is_pushed(consumer, tmp_path, capsys):
    target = tmp_path / "work"
    assert prepare(target) == 0
    clone, body = target / "example", target / "body.md"
    branch = pin.fleet.rollout_branch(NEW.ref, "ported", "main")
    head = git(clone, "rev-parse", "HEAD")
    assert capsys.readouterr().out == f"PREPARED jhw7500/example ported {branch} {consumer.base} {head}\n"
    assert consumer.checked == [REFERENCE, "render"]

    assert git(clone, "symbolic-ref", "HEAD") == f"refs/heads/{branch}"
    assert git(clone, "rev-parse", "HEAD^") == consumer.base
    assert git(clone, "status", "--porcelain") == ""
    assert git(clone, "diff", "--name-only", "HEAD^").splitlines() == sorted(str(c.path) for c in consumer.changes)
    assert all((clone / c.path).read_bytes() == c.after for c in consumer.changes)
    assert git(consumer.origin, "for-each-ref", "--format=%(refname)") == "refs/heads/ported"

    assert validate_text(body.read_text(), kind="pull-request").valid
    assert REFERENCE in body.read_text()
    git(clone, "push", "-q", "origin", branch)
    assert pin.main([*PREPARE, "--base-sha", consumer.base, "--head", head, "--body-file", str(body)]) == 0
    assert capsys.readouterr().out == (
        f"ELIGIBLE jhw7500/example ported {branch} {head} chore: 공용 워크플로를 {NEW.ref}로 갱신한다\n")


@pytest.mark.parametrize("failure,message", [
    ("old drift", "old release must be current"),
    ("other change", "unexpected path: src/app.py"),
    ("moved base", "base moved"),
    ("pushed branch", "already has a branch or a pull request"),
    ("closed pull request", "already has a branch or a pull request"),
    ("pull request as reference", "--change-reference must be an issue URL"),
])
def test_an_update_that_cannot_be_prepared_leaves_nothing_behind(consumer, tmp_path, capsys, failure, message):
    flags = []
    if failure == "old drift":
        consumer.previous = "drift"
    elif failure == "other change":
        consumer.changes += (replace(CALLER, path=PurePosixPath("src/app.py")),)
    elif failure == "moved base":
        flags = ["--base-sha", BASE]
    elif failure == "pushed branch":
        git(consumer.origin, "branch", pin.fleet.rollout_branch(NEW.ref, "ported", "main"), "ported")
    elif failure == "pull request as reference":
        flags = ["--change-reference", "https://github.com/jhw7500/automation/pull/306"]
    else:
        consumer.history = (object(),)
    target = tmp_path / "work"
    assert prepare(target, *flags) == 1
    out = capsys.readouterr().out
    assert out.startswith("BLOCKED ") and message in out
    assert not target.exists()


@pytest.mark.parametrize("flags", [
    ["--prepare", "new"],
    ["--prepare", ".", "--change-reference", REFERENCE],
    ["--prepare", "new", "--change-reference", REFERENCE, "--head", HEAD],
    ["--prepare", "new", "--change-reference", REFERENCE, "--body-file", "body"],
    ["--prepare", "new", "--change-reference", REFERENCE, "--pr", "2", "--confirm"],
    ["--change-reference", REFERENCE, "--base-sha", BASE, "--head", HEAD, "--body-file", "body"],
    ["--head", HEAD, "--body-file", "body"],
    ["--base-sha", BASE, "--body-file", "body"],
    ["--base-sha", BASE, "--head", HEAD],
])
def test_prepare_and_check_take_their_own_arguments(monkeypatch, tmp_path, flags):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pin, "materialize_release_bundle", lambda *args, **kw: pytest.fail("must not start"))
    with pytest.raises(SystemExit) as error:
        pin.main([*PREPARE, *flags])
    assert error.value.code == 2


@pytest.mark.parametrize("parents", [[], [HEAD, BASE], ["5" * 40, HEAD], [BASE, "6" * 40]])
def test_changed_merge_parents_are_not_reported_as_success(monkeypatch, parents, capsys):
    views = iter([PR, PR, dict(state="MERGED", headRefOid=HEAD, mergeCommit={"oid": BASE})])
    monkeypatch.setattr(pin, "view", lambda *args: next(views))
    monkeypatch.setattr(pin.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(pin.fleet_git, "run", with_base(lambda args: pin.json.dumps(
        {"parents": [{"sha": sha} for sha in parents]})))
    with pytest.raises(pin.Blocked, match="parents"):
        pin.wait_and_merge(TARGET, 12, 300)
    assert "MERGED" not in capsys.readouterr().out
