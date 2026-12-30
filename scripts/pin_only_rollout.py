"""Prepare and verify consumer pin updates and optionally merge a reviewed release after CI."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from scripts import rollout_workflow_fleet as fleet, workflow_fleet_git as fleet_git
from scripts.check_commit_message import check_message
from scripts.prepare_workflow_rollout import FileChange, RolloutError
from scripts.validate_change_evidence import validate_text
from scripts.workflow_catalog import CatalogError, configured_branch_targets, validate_resolved_branch_targets
from scripts.workflow_release_bundle import ReleaseBundle, materialize_release_bundle
from scripts.verify_workflow_release import ReleaseVerificationError

INTERVAL = 30
READ_ATTEMPTS = 3
READ_ERRORS = (fleet_git.FleetGitError, json.JSONDecodeError)
FIELDS = ("state,isDraft,isCrossRepository,baseRefName,headRefName,headRefOid,baseRefOid,"
          "title,body,labels,reviewDecision,mergeStateStatus,statusCheckRollup,mergeCommit")

# Only what the preparation itself establishes. The operator adds what the release changes for the consumer.
BODY = """### Contract version
v1

### Summary
`{repo}`의 공용 워크플로를 {old}에서 {new}로 갱신한다.

### Changes
{marker}
- 설정의 릴리스 버전과 공용 워크플로 참조만 바꾼다. 공급자 설정과 자동 리뷰 사용 여부는 그대로다.

### Validation
- `python3 -m scripts.pin_only_rollout --prepare`: 이전 릴리스와 일치하고, 버전과 커밋 참조만 바뀌고, 렌더 검사를 통과했다.
- 이 저장소의 시험은 준비 단계에서 실행하지 않았다.

### Impact and risks
- 머지하면 이 저장소의 공용 워크플로가 {new}로 실행된다.
- 문제가 생기면 이 PR을 되돌린다.

### Related issue
Refs {reference}
"""


class Blocked(Exception):
    """The target needs independent review or a new plan."""


@dataclass(frozen=True)
class Target:
    repo: str
    base: str
    base_sha: str
    branch: str
    head: str
    title: str
    body: str


def require_pins(changes: tuple[FileChange, ...], old: ReleaseBundle, new: ReleaseBundle) -> None:
    config = ".github/workflow-config.yml"
    paths = {str(change.path) for change in changes}
    if config not in paths or len(paths) < 2:
        raise Blocked("expected config and workflow pins")
    caller = re.compile(
        rb"(?m)^([ ]+uses: jhw7500/automation/\.github/workflows/[\w.-]+\.yml@)"
        + old.commit.encode() + rb"(?=\r?$)"
    )
    for change in changes:
        before = change.before
        if not before or change.before_mode != "100644" or change.after_mode != "100644":
            raise Blocked(f"file creation, deletion or mode change: {change.path}")
        if str(change.path) == config:
            expected = before
            for name, previous, current in (("automation_ref", old.ref, new.ref),
                                            ("automation_commit", old.commit, new.commit)):
                line = re.compile(rb"(?m)^" + name.encode() + b": " + re.escape(previous.encode()) + rb"(?=\r?$)")
                expected, count = line.subn(f"{name}: {current}".encode(), expected)
                if count != 1:
                    raise Blocked(f"unexpected {name} format")
        elif change.path.parent.as_posix() == ".github/workflows" and change.path.suffix == ".yml":
            expected = caller.sub(lambda m: m[1] + new.commit.encode(), before)
        else:
            raise Blocked(f"unexpected path: {change.path}")
        if expected == before or expected != change.after:
            raise Blocked(f"non-pin change: {change.path}")


def plan_pins(args, old: ReleaseBundle, new: ReleaseBundle, workspace: Path):
    """Clone the base and plan its update. Stop unless only the pins change."""
    if args.repo not in old.config.profiles or args.repo not in new.config.profiles:
        raise Blocked("repository must be configured in both releases")
    snapshot = fleet_git.clone_branch(new.config.owner, args.repo, workspace, args.base)
    if args.base_sha not in (None, snapshot.base_sha):
        raise Blocked("base moved")
    for bundle in (old, new):
        profile = bundle.config.profiles[args.repo]
        targets = tuple((b, snapshot.default_branch, b or snapshot.default_branch)
                        for b in configured_branch_targets(profile))
        validate_resolved_branch_targets(profile, targets)
        if args.base not in {b for _, _, b in targets}:
            raise Blocked("base is outside the fleet")
    previous = fleet.render_rollout_plan(snapshot, old, args.repo, bootstrap=False)
    plan = fleet.render_rollout_plan(snapshot, new, args.repo, bootstrap=False)
    if previous.status != "current" or plan.status != "drift":
        raise Blocked("old release must be current and new release must have a diff")
    require_pins(plan.changes, old, new)
    fleet.validate_managed_result(snapshot.path, new, plan, fleet._resolve_actionlint(args.actionlint),
                                  bootstrap=False)
    return snapshot, plan, fleet.rollout_branch(new.ref, args.base, snapshot.default_branch)


def fleet_marker(args, new: ReleaseBundle) -> str:
    """The Changes line that binds a pull request body to one verified target."""
    return f"- Fleet target `{new.config.owner}/{args.repo}` `{args.base}` `{new.ref}` `{new.commit}`"


def prepare(args, old: ReleaseBundle, new: ReleaseBundle, workspace: Path) -> None:
    """Leave one clone with the rollout commit and a draft body. Nothing is written to GitHub."""
    body = BODY.format(repo=args.repo, old=old.ref, new=new.ref, marker=fleet_marker(args, new),
                       reference=args.change_reference)
    # The commit message accepts a pull request as its reference. The body contract does not.
    if not validate_text(body, kind="pull-request").valid:
        raise Blocked("--change-reference must be an issue URL")
    fleet_git.verify_change_reference(args.change_reference)
    snapshot, plan, branch = plan_pins(args, old, new, workspace)
    if (fleet_git.remote_branch_sha(snapshot, branch) is not None
            or fleet_git.list_rollout_prs(new.config.owner, args.repo, branch)):
        raise Blocked(f"{branch} already has a branch or a pull request")
    commit = fleet.construct_rollout_commit(snapshot, snapshot.base_sha, new.ref, plan, new.catalog,
                                            change_reference=args.change_reference)
    fleet.validate_commit_tree(snapshot, commit.head_sha, snapshot.base_sha, plan)
    # The commit came from a private index. Bring the clone's own index to it.
    fleet_git.run([*fleet.GIT_PREFIX, "reset", "--quiet"], cwd=snapshot.path)
    args.prepare.mkdir(mode=0o700)
    shutil.move(snapshot.path, args.prepare / args.repo)
    (args.prepare / "body.md").write_text(body, encoding="utf-8")
    print("PREPARED", f"{new.config.owner}/{args.repo}", args.base, branch, snapshot.base_sha, commit.head_sha)


def verify(args, old: ReleaseBundle, new: ReleaseBundle, workspace: Path) -> Target:
    snapshot, plan, branch = plan_pins(args, old, new, workspace)
    fleet.validate_existing_branch(snapshot, args.head, args.base_sha, plan, branch=branch)
    # The shared audit is advisory. Check the fetched commit, not the checked-out base.
    commit = subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "commit", args.head],
        cwd=snapshot.path, env=fleet_git.child_env(), capture_output=True,
    )
    if commit.returncode:
        raise Blocked("cannot read the rollout commit")
    evidence = check_message(commit.stdout.partition(b"\n\n")[2].decode("utf-8"))
    if evidence["auto"] or not evidence["valid"]:
        raise Blocked("rollout commit requires a valid title and Change Evidence v1")
    if fleet_git.refetch_branch(snapshot) != args.base_sha:
        raise Blocked("base moved during validation")
    body = args.body_file.read_text(encoding="utf-8")
    if not validate_text(body, kind="pull-request").valid:
        raise Blocked("invalid Change Evidence PR body")
    repo = f"{new.config.owner}/{args.repo}"
    if body.count("- Fleet target ") != 1 or f"\n### Changes\n{fleet_marker(args, new)}\n" not in body:
        raise Blocked("PR body does not identify the verified fleet target")
    return Target(repo, args.base, args.base_sha, branch, args.head,
                  f"chore: 공용 워크플로를 {new.ref}로 갱신한다", body)


def ready_checks(pr: dict, target: Target) -> str | None:
    expected = dict(state="OPEN", baseRefName=target.base, headRefName=target.branch,
                    baseRefOid=target.base_sha, headRefOid=target.head, title=target.title)
    labels = {label["name"] for label in pr["labels"]}
    differs = [name for name, value in expected.items() if pr.get(name) != value]
    differs += [name for name, wrong in (
        ("isDraft", pr["isDraft"] is not False),
        ("isCrossRepository", pr["isCrossRepository"] is not False),
        ("body", pr["body"].replace("\r\n", "\n").rstrip("\n") != target.body.rstrip("\n")),
        ("labels", "review:skip" not in labels or "review:request" in labels),
        ("reviewDecision", pr["reviewDecision"] not in ("", "APPROVED")),
    ) if wrong]
    if differs:
        raise Blocked("PR identity, review decision or skip label mismatch: " + ", ".join(differs))
    if missing_for_merge(pr):
        return None
    return json.dumps(pr["statusCheckRollup"], sort_keys=True)


def missing_for_merge(pr: dict) -> list[str]:
    """Name what the merge still waits for. A failed check stops it."""
    waiting, failed, audit = [], [], False
    for check in pr["statusCheckRollup"]:
        if check["__typename"] == "StatusContext":
            name, result = check["context"], check["state"]
            if result in ("PENDING", "EXPECTED"):
                waiting.append(name)
            elif result != "SUCCESS":
                failed.append(f"{name} ({result})")
        elif check["__typename"] == "CheckRun":
            name, result = " / ".join(filter(None, (check["workflowName"], check["name"]))), check["conclusion"]
            if check["status"] != "COMPLETED":
                waiting.append(name)
            elif result not in ("SUCCESS", "SKIPPED", "NEUTRAL"):
                failed.append(f"{name} ({result})")
            elif (check["workflowName"] == "Commit evidence audit" and check["name"] == "audit / audit"
                  and result == "SUCCESS"):
                audit = True
        else:
            raise Blocked("unknown CI result")
    if failed:
        raise Blocked("CI failed: " + ", ".join(failed))
    if not audit:
        waiting.append("a successful Commit evidence audit")
    if pr["mergeStateStatus"] != "CLEAN":
        waiting.append(f"mergeStateStatus {pr['mergeStateStatus']}")
    return waiting


def view(target: Target, number: int) -> dict:
    return json.loads(fleet_git.run(["gh", "pr", "view", str(number), "--repo", target.repo,
                                     "--json", FIELDS]))


def base_head(target: Target) -> str:
    """Read the branch itself. The pull request's `baseRefOid` can stay old after the branch moved."""
    ref = json.loads(fleet_git.run(["gh", "api", f"repos/{target.repo}/git/ref/heads/{target.base}"]))
    return ref["object"]["sha"]


def read_after_merge(read):
    """Retry a read once the merge command succeeded, and never report a lost answer as a failed merge."""
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            return read()
        except READ_ERRORS as error:
            if attempt == READ_ATTEMPTS:
                raise Blocked("merge command succeeded but GitHub could not be read, "
                              "inspect GitHub before retry") from error
            time.sleep(INTERVAL)


def wait_and_merge(target: Target, number: int, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    previous, lost, missing = None, 0, []
    while time.monotonic() < deadline:
        try:
            pr = view(target, number)
            base = base_head(target)
        except READ_ERRORS:
            lost += 1
            if lost == READ_ATTEMPTS:
                raise
            current, missing = None, ["an answer from GitHub"]
        else:
            lost = 0
            current = ready_checks(pr, target)
            missing = missing_for_merge(pr) or ["a second equal result"]
            if base != target.base_sha:
                raise Blocked(f"base moved to {base}, plan again")
        if current and current == previous and time.monotonic() < deadline:
            try:
                fleet_git.run(["gh", "pr", "merge", str(number), "--repo", target.repo,
                               "--merge", "--match-head-commit", target.head])
            except fleet_git.FleetGitError as error:
                raise Blocked("merge command failed and may still have merged, "
                              "inspect GitHub before retry") from error
            result = read_after_merge(lambda: view(target, number))
            if result["state"] != "MERGED" or result["headRefOid"] != target.head:
                raise Blocked("merge not confirmed, inspect GitHub before retry")
            oid = (result["mergeCommit"] or {}).get("oid", "")
            if not re.fullmatch("[a-f0-9]{40}", oid):
                raise Blocked("invalid merge commit, inspect GitHub before retry")
            commit = read_after_merge(lambda: json.loads(
                fleet_git.run(["gh", "api", f"repos/{target.repo}/git/commits/{oid}"])))
            if [p["sha"] for p in commit["parents"]] != [target.base_sha, target.head]:
                raise Blocked("merge already occurred with unexpected parents, audit immediately")
            print("MERGED", target.repo, number, oid)
            return
        previous = current
        time.sleep(min(INTERVAL, max(0, deadline - time.monotonic())))
    raise Blocked("timed out waiting for stable CI: " + ", ".join(missing))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "base", "from-ref", "to-ref"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--base-sha")
    parser.add_argument("--head")
    parser.add_argument("--body-file", type=Path)
    parser.add_argument("--prepare", type=Path, metavar="DIR",
                        help="commit the update in a new DIR and draft its body, without writing to GitHub")
    parser.add_argument("--change-reference", metavar="URL", help="issue of the rollout, for --prepare")
    parser.add_argument("--automation", type=Path, default=fleet.ROOT)
    parser.add_argument("--actionlint", type=Path)
    parser.add_argument("--pr", type=int)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--timeout", type=int, default=2700)
    args = parser.parse_args(argv)
    if args.confirm != (args.pr is not None) or (args.pr is not None and args.pr <= 0):
        parser.error("merge requires both a positive --pr and --confirm")
    if args.prepare:
        if not args.change_reference or args.head or args.body_file or args.confirm:
            parser.error("--prepare needs --change-reference and makes the head and the body itself")
        if args.prepare.exists():
            parser.error("--prepare needs a directory that does not exist yet")
    elif args.change_reference or not (args.base_sha and args.head and args.body_file):
        parser.error("the check needs --base-sha, --head and --body-file, and no --change-reference")
    if not all(re.fullmatch("[a-f0-9]{40}", value) for value in (args.base_sha, args.head) if value):
        parser.error("expected full base and head SHAs")
    if not all(fleet.VERSION_REF.fullmatch(ref) for ref in (args.from_ref, args.to_ref)):
        parser.error("expected release tags")
    if tuple(map(int, args.from_ref[1:].split("."))) >= tuple(map(int, args.to_ref[1:].split("."))):
        parser.error("only forward updates are eligible")
    try:
        with (materialize_release_bundle(args.automation, args.from_ref, remote="origin") as old,
              materialize_release_bundle(args.automation, args.to_ref, remote="origin") as new,
              tempfile.TemporaryDirectory() as directory):
            workspace = Path(directory)
            (workspace / fleet.WORKSPACE_MARKER).touch()
            if args.prepare:
                prepare(args, old, new, workspace)
                return 0
            target = verify(args, old, new, workspace)
        print("ELIGIBLE", target.repo, target.base, target.branch, target.head, target.title)
        if args.confirm:
            wait_and_merge(target, args.pr, args.timeout)
    except (Blocked, fleet.CommandError, fleet_git.FleetGitError, RolloutError, CatalogError,
            ReleaseVerificationError, OSError, KeyError, ValueError, TypeError) as exc:
        print("BLOCKED", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
