#!/usr/bin/env python3
"""Show how the managed reviewers did: results, reasons, cost and overlap with Codex.

Reads GitHub through `gh api` and writes nothing to it. A value that could not be read is reported
as unknown, never as zero, and any unknown value makes the exit code 1.

- A run counts once, by its newest attempt, from its `review-outcome` notice. A run whose caller
  skipped the review job counts as skipped.
- Not started: GitHub's own annotation says that it did not start the job, for example because of a
  payment problem. Such a run is not in the number of runs. A cancelled run without a notice is unknown.
- Findings: `accepted_count` for structured reviews; a free-form review has findings unless its text
  is exactly `No issues found.`. OpenCode's findings are not judged.
- Cost: `total_cost_usd` in the job log of a completed Claude review, while GitHub keeps the log.
- Weekly limit: a `provider_failure` whose job log has the provider's 429 and its weekly limit line.
- Same file: the review cites `path:line` in a file Codex commented on. It is a candidate only.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import datetime as dt
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import time
from typing import Sequence


CONFIG = Path(__file__).resolve().parent / "workflow-config.json"
CENTRAL_REPO = "automation"
SUITES_PER_QUERY = 25


@dataclass(frozen=True)
class Reviewer:
    workflow: str
    central_workflow: str
    jobs: frozenset[str]
    marker: str | None  # None: this reviewer's sticky does not say whether it has findings


REVIEWERS = {
    "claude": Reviewer(
        "claude-code-review.yml",
        "_self-claude-review.yml",
        frozenset({"claude-review"}),
        "<!-- automation:claude-code-review:v3 -->",
    ),
    "gemini": Reviewer(
        "gemini-auto-review.yml",
        "_self-gemini-auto-review.yml",
        frozenset({"gemini-review"}),
        "<!-- automation:gemini-auto-review:v3 -->",
    ),
    "opencode": Reviewer(
        "opencode-auto-review.yml",
        "_self-opencode-auto-review.yml",
        frozenset({"opencode-prepare", "opencode-canonicalize"}),
        None,
    ),
}
OUTCOMES = {
    "performed": "완료",
    "reused": "재사용",
    "failed": "실패",
    "refused": "거부",
    "cancelled": "취소",
    "unknown": "확인 불가",
}
CODEX = {"chatgpt-codex-connector", "chatgpt-codex-connector[bot]"}

_NOTICE = re.compile(
    r"reviewer=([a-z]+) outcome=([a-z_]{1,64}) reason=([a-z_]{1,64}) "
    r"head=([0-9a-f]{40}|unknown) pr=([1-9][0-9]{0,9}|unknown)"
)
_STATE = re.compile(r"<!-- automation-state:(\{.*\}) -->")
_PROSE = re.compile(r"^- Reviewed: [0-9a-f]{40}[ \t]*$", re.MULTILINE)
_CITED = re.compile(r"([\w./+-]+):\d+")
_MODEL = re.compile(r'"model":\s*"(claude-[^"]+)"')
_COST = re.compile(r'"total_cost_usd":\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)')
_LIMIT_STATUS = re.compile(r'"api_error_status":\s*429\b')
_WEEKLY_LIMIT = re.compile(r'"(?:text|result|plan_limit_line)":\s*"You\'ve hit your weekly limit · resets ')


class ReadError(RuntimeError):
    """GitHub did not give the value."""


@dataclass(frozen=True)
class Notice:
    outcome: str
    reason: str
    head: str | None
    pr: int | None
    job_id: int | None


CALLER_SKIPPED = Notice("skipped", "caller_skipped", None, None, None)
NOT_STARTED = Notice("not_started", "job_not_started", None, None, None)


@dataclass
class Round:
    repo: str
    reviewer: str
    run_id: int
    created_at: str
    outcome: str
    reason: str
    head: str | None
    pr: int | None
    job_id: int | None
    findings: bool | None = None
    model: str | None = None
    cost_usd: float | None = None
    weekly_limit: bool | None = None  # only for a Claude `provider_failure`
    codex: str | None = None
    same_files: list[str] = field(default_factory=list)


@dataclass
class Result:
    since: str
    until: str
    repos: list[str]
    reviewers: list[str]
    rounds: list[Round] = field(default_factory=list)
    unfinished: int = 0
    foreign: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def incomplete(self) -> bool:
        return bool(self.problems) or any(unread(item) for item in self.rounds)


def may_be_limited(item: Round) -> bool:
    return (item.reviewer, item.outcome, item.reason) == ("claude", "failed", "provider_failure")


def unread(item: Round) -> list[str]:
    """Name the values of one run that should exist but could not be read."""
    if item.outcome == "unknown":
        return ["결과"]
    if may_be_limited(item):
        return ["실패 원인"] if item.weekly_limit is None else []
    if item.outcome != "performed":
        return []
    names = []
    if item.findings is None and REVIEWERS[item.reviewer].marker:
        names.append("지적")
    if item.reviewer == "claude":
        if item.cost_usd is None:
            names.append("비용")
        elif item.model is None:
            names.append("모델")
    return names


# --- reading rules -------------------------------------------------------


def _refused(check: dict) -> bool:
    return any(note["message"].startswith("The job was not started because ") for note in check["annotations"]["nodes"])


def pick_notice(suite: dict | None, reviewer: str) -> Notice:
    """Return what the newest review job (or `Workflow Skipped` job) that ran said."""
    unknown = Notice("unknown", "no_notice", None, None, None)
    if suite is None or suite["checkRuns"]["pageInfo"]["hasNextPage"]:
        return unknown
    names = REVIEWERS[reviewer].jobs | {"Workflow Skipped"}
    checks = suite["checkRuns"]["nodes"]
    started = [check for check in checks if check["conclusion"] != "SKIPPED"]
    ran = [check for check in started if check["name"].split(" / ")[-1] in names]
    if not ran:
        # Nothing was asked of the reviewer: the caller's own condition skipped the review job, or GitHub
        # did not start a job that it needs.
        broken = [check for check in started if check["conclusion"] != "SUCCESS"]
        if len(started) < len(checks) and all(_refused(check) for check in broken):
            return NOT_STARTED if broken else CALLER_SKIPPED
        return unknown
    newest = max(ran, key=lambda check: check["databaseId"])
    for note in reversed(newest["annotations"]["nodes"]):
        match = _NOTICE.fullmatch(note["message"]) if note["title"] == "review-outcome" else None
        if match and match[1] == reviewer and match[2] in {*OUTCOMES, "skipped"} - {"unknown"}:
            return Notice(
                match[2],
                match[3],
                None if match[4] == "unknown" else match[4],
                None if match[5] == "unknown" else int(match[5]),
                newest["databaseId"],
            )
    return NOT_STARTED if _refused(newest) else Notice("unknown", "no_notice", None, None, newest["databaseId"])


def _state(body: str, marker: str) -> dict | None:
    lines = body.splitlines()
    if len(lines) < 3 or lines[1] != marker:
        return None
    match = _STATE.fullmatch(lines[2])
    try:
        state = json.loads(match[1]) if match else None
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def find_body(pull: dict | None, reviewer: str, run_id: int) -> str | None:
    """Return the sticky text a run's newest attempt published; later rounds overwrite it, so read the edits too."""
    marker = REVIEWERS[reviewer].marker
    if pull is None or marker is None:
        return None
    found = []
    for comment in pull["comments"]["nodes"]:
        if (comment["author"] or {}).get("__typename") != "Bot":
            continue
        edits = [edit["diff"] or "" for edit in comment["userContentEdits"]["nodes"]]
        for body in (comment["body"], *edits):
            state = _state(body, marker)
            if state and state.get("run_id") == run_id and state.get("attempt_status") == "success":
                found.append((state.get("run_attempt") or 0, body))
    return max(found, key=lambda item: item[0])[1] if found else None


def has_findings(body: str | None) -> bool | None:
    """Apply the sticky's own quality schema; free-form reviews only say yes or no."""
    lines = (body or "").splitlines()
    state = _state(body or "", lines[1]) if len(lines) > 1 else None
    if state is None:
        return None
    if state.get("quality_schema") == 1:
        accepted = state.get("accepted_count")
        return accepted > 0 if isinstance(accepted, int) else None
    parts = _PROSE.split(body or "", maxsplit=1)
    prose = parts[1].strip() if len(parts) == 2 else ""
    if state.get("quality_schema") != 2 or not prose:
        return None
    return prose != "No issues found."


def codex_verdict(pull: dict | None, head: str | None) -> tuple[str | None, list[str]]:
    """Return Codex's answer for exactly this commit, and the files it commented on."""
    if pull is None or head is None:
        return None, []
    paths = [
        comment["path"]
        for review in pull["reviews"]["nodes"]
        if (review["author"] or {}).get("login") in CODEX
        for comment in review["comments"]["nodes"]
        if (comment["originalCommit"] or {}).get("oid") == head
    ]
    if paths:
        return "findings", list(dict.fromkeys(paths))
    clean = any(
        (comment["author"] or {}).get("login") in CODEX
        and re.search(r"Didn.t find any major issues", comment["body"])
        and f"`{head[:10]}`" in comment["body"]
        for comment in pull["comments"]["nodes"]
    )
    return ("clean" if clean else None), []


def same_files(body: str | None, paths: Sequence[str]) -> list[str]:
    """Return the Codex files that the review also cites with a line; a candidate, not a match."""
    cited = [[part for part in path.split("/") if part not in ("", ".")] for path in _CITED.findall(body or "")]

    def matches(path: str) -> bool:
        parts = path.split("/")
        return any(
            names and names[-len(parts):] == parts[-len(names):] for names in cited
        )

    return [path for path in paths if matches(path)]


def parse_cost(log: str) -> tuple[str | None, float | None]:
    model, costs = _MODEL.search(log), _COST.findall(log)
    return (model[1] if model else None), (float(costs[-1]) if costs else None)


def hit_weekly_limit(log: str) -> bool:
    return bool(_LIMIT_STATUS.search(log) and _WEEKLY_LIMIT.search(log))


# --- GitHub --------------------------------------------------------------


def _gh(arguments: Sequence[str]) -> tuple[int, str, str]:
    result = subprocess.run(
        ["gh", "api", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    return result.returncode, result.stdout, result.stderr


class GitHub:
    """The five reads the scorecard needs. GraphQL calls are queries only."""

    _SUITES = """query($ids: [ID!]!) { nodes(ids: $ids) { ... on CheckSuite {
      checkRuns(first: 50) { pageInfo { hasNextPage } nodes { databaseId name conclusion
        annotations(first: 50) { nodes { title message } } } } } } }"""
    _PULL = """query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) { pullRequest(number: $number) {
        comments(first: 100) { pageInfo { hasNextPage } nodes { author { __typename login } body
          userContentEdits(first: 100) { nodes { diff } } } }
        reviews(first: 100) { pageInfo { hasNextPage } nodes { author { login }
          comments(first: 50) { pageInfo { hasNextPage } nodes { path originalCommit { oid } } } } } } } }"""

    def __init__(self, owner: str) -> None:
        self.owner = owner

    @staticmethod
    def _read(*arguments: str) -> str:
        detail = ""
        for wait in (1, 3, 0):
            try:
                code, output, detail = _gh(arguments)
            except (OSError, subprocess.TimeoutExpired) as error:
                code, output, detail = 1, "", f"{type(error).__name__}: {error}"
            if code == 0:
                return output
            if re.search(r"HTTP (401|404|410)", detail):
                break
            time.sleep(wait)
        raise ReadError(detail.strip().splitlines()[-1][:200] if detail.strip() else "gh failed")

    def _json(self, *arguments: str) -> dict:
        try:
            return json.loads(self._read(*arguments))
        except ValueError as error:
            raise ReadError(f"unexpected answer: {error}") from error

    def workflow_files(self, repo: str) -> set[str]:
        answer = self._json(f"repos/{self.owner}/{repo}/actions/workflows?per_page=100")
        if answer["total_count"] > len(answer["workflows"]):
            raise ReadError(f"{answer['total_count']}개 중 {len(answer['workflows'])}개만 읽음")
        return {Path(item["path"]).name for item in answer["workflows"]}

    def runs(self, repo: str, file: str, since: str, until: str) -> tuple[list[dict], int]:
        found: dict[int, dict] = {}
        page, total = 1, 0
        while True:
            answer = self._json(
                f"repos/{self.owner}/{repo}/actions/workflows/{file}/runs"
                f"?created={since}..{until}&per_page=100&page={page}"
            )
            # GitHub serves at most 1000 runs and then answers `total_count: 0`, so keep the largest.
            total = max(total, answer["total_count"])
            found.update((run["id"], run) for run in answer["workflow_runs"])
            if not answer["workflow_runs"] or len(found) >= total:
                return list(found.values()), total
            page += 1

    def suites(self, ids: Sequence[str]) -> list[dict | None]:
        variables = [part for item in ids for part in ("-f", f"ids[]={item}")]
        answer = self._json("graphql", "-f", f"query={self._SUITES}", *variables)
        return [node if node and "checkRuns" in node else None for node in answer["data"]["nodes"]]

    def pull(self, repo: str, number: int) -> dict:
        answer = self._json(
            "graphql", "-f", f"query={self._PULL}", "-f", f"owner={self.owner}",
            "-f", f"name={repo}", "-F", f"number={number}",
        )
        return answer["data"]["repository"]["pullRequest"]

    def log(self, repo: str, job_id: int) -> str:
        return self._read(f"repos/{self.owner}/{repo}/actions/jobs/{job_id}/logs")


# --- collection ----------------------------------------------------------


def collect(
    github: GitHub,
    owner: str,
    repos: Sequence[str],
    reviewers: Sequence[str],
    since: str,
    until: str,
) -> Result:
    result = Result(since, until, list(repos), list(reviewers))

    def attempt(label: str, read, *arguments):
        try:
            return read(*arguments)
        except ReadError as error:
            result.problems.append(f"{label}: {error}")
            return None

    with ThreadPoolExecutor(8) as pool:
        files = dict(
            zip(repos, pool.map(lambda r: attempt(f"{r} 워크플로 목록", github.workflow_files, r), repos))
        )
        sources = []
        for repo in repos:
            for reviewer in reviewers:
                known = REVIEWERS[reviewer]
                for file in (known.central_workflow, known.workflow):
                    if file in (files[repo] or ()):
                        sources.append((repo, reviewer, file))
                        break
        listings = pool.map(
            lambda s: attempt(f"{s[0]} {s[1]} 실행 목록", github.runs, s[0], s[2], since, until), sources
        )
        runs = []
        for (repo, reviewer, _), listing in zip(sources, listings):
            if listing is None:
                continue
            found, total = listing
            if len(found) < total:
                result.problems.append(f"{repo} {reviewer} 실행 목록: {total}건 중 {len(found)}건만 읽음")
            for run in sorted(found, key=lambda item: item["id"]):
                source = (run["head_repository"] or {}).get("full_name", "")
                if run["status"] != "completed":
                    result.unfinished += 1
                elif source.lower() != f"{owner}/{repo}".lower():
                    result.foreign += 1
                else:
                    runs.append((repo, reviewer, run))

        # A run that skipped every job has no notice to read.
        asked = [item for item in runs if item[2]["conclusion"] != "skipped"]
        batches = [asked[i:i + SUITES_PER_QUERY] for i in range(0, len(asked), SUITES_PER_QUERY)]
        answers = pool.map(
            lambda batch: attempt(
                f"실행 {len(batch)}건의 결과", github.suites, [r["check_suite_node_id"] for *_, r in batch]
            ),
            batches,
        )
        notices = {
            run["id"]: pick_notice(suite, reviewer)
            for batch, suites in zip(batches, answers)
            for (_, reviewer, run), suite in zip(batch, suites or [None] * len(batch))
        }
        result.rounds = [
            Round(repo, reviewer, run["id"], run["created_at"], **asdict(notices.get(run["id"], CALLER_SKIPPED)))
            for repo, reviewer, run in runs
        ]

        performed = [r for r in result.rounds if r.outcome == "performed"]
        numbers = sorted({(r.repo, r.pr) for r in performed if r.pr is not None})
        pulls = dict(
            zip(numbers, pool.map(lambda n: attempt(f"{n[0]}#{n[1]} 리뷰 본문", github.pull, *n), numbers))
        )
        for (repo, number), pull in pulls.items():
            if pull is None:
                continue
            if any(pull[part]["pageInfo"]["hasNextPage"] for part in ("comments", "reviews")):
                result.problems.append(f"{repo}#{number} 리뷰 본문: 댓글이나 리뷰를 앞의 100개만 읽음")
            if any(
                review["comments"]["pageInfo"]["hasNextPage"]
                for review in pull["reviews"]["nodes"]
                if (review["author"] or {}).get("login") in CODEX
            ):
                result.problems.append(f"{repo}#{number} Codex 지적: 리뷰 하나에서 앞의 50개만 읽음")
        billed = [r for r in performed if r.reviewer == "claude"]
        logs = pool.map(lambda r: attempt(f"{r.repo} 실행 {r.run_id} 비용", github.log, r.repo, r.job_id), billed)
        for item, log in zip(billed, logs):
            item.model, item.cost_usd = parse_cost(log or "")
        failures = [r for r in result.rounds if may_be_limited(r)]
        logs = pool.map(
            lambda r: attempt(f"{r.repo} 실행 {r.run_id} 실패 원인", github.log, r.repo, r.job_id), failures
        )
        for item, log in zip(failures, logs):
            item.weekly_limit = None if log is None else hit_weekly_limit(log)

    for item in performed:
        pull = pulls.get((item.repo, item.pr))
        body = find_body(pull, item.reviewer, item.run_id)
        item.findings = has_findings(body)
        item.codex, paths = codex_verdict(pull, item.head)
        item.same_files = same_files(body, paths) if item.findings else []
    return result


# --- output --------------------------------------------------------------


def _counts(counter: Counter) -> str:
    return ", ".join(f"{name} {count}" for name, count in counter.most_common())


def _reviewer_lines(reviewer: str, rounds: list[Round]) -> list[str]:
    ran = [r for r in rounds if r.outcome not in ("skipped", "not_started")]
    outcomes = Counter(r.outcome for r in ran)
    unstarted = sum(r.outcome == "not_started" for r in rounds)
    done, failed = outcomes["performed"], outcomes["failed"]
    lines = [
        f"{reviewer}: 실행 {len(ran)}건 (건너뜀 {len(rounds) - len(ran) - unstarted}"
        + (f" · 시작 못 함 {unstarted})" if unstarted else ")"),
        "  " + (" · ".join(f"{label} {outcomes[key]}" for key, label in OUTCOMES.items() if outcomes[key]) or "없음"),
    ]
    if done + failed:
        lines.append(f"  성공률 {done / (done + failed):.0%} (완료 {done} / 완료+실패 {done + failed})")
    for outcome in ("failed", "refused"):
        if outcomes[outcome]:
            reasons = Counter(r.reason for r in ran if r.outcome == outcome)
            lines.append(f"  {OUTCOMES[outcome]} 사유: {_counts(reasons)}")
    limits = Counter(r.weekly_limit for r in ran if may_be_limited(r))
    if limits[True] or limits[None]:
        lines.append(
            f"  provider_failure 중 Claude 주간 한도 {limits[True]}건"
            + (f" · 확인 불가 {limits[None]}건" if limits[None] else "")
        )
    performed = [r for r in ran if r.outcome == "performed"]
    if not performed:
        return lines
    judged = [r for r in performed if r.findings is not None]
    missing = len(performed) - len(judged)
    if REVIEWERS[reviewer].marker is None:
        lines.append("  지적은 판정하지 않음")
    else:
        lines.append(
            f"  지적 있는 리뷰 {sum(bool(r.findings) for r in judged)} / {len(judged)}"
            + (f" · 확인 불가 {missing}건" if missing else "")
        )
    if reviewer == "claude":
        costs = defaultdict(list)
        for item in performed:
            if item.cost_usd is not None:
                costs[item.model or "모델 확인 불가"].append(item.cost_usd)
        parts = [
            f"{model} {len(values)}건, 중앙값 ${median(values):.2f}, 합계 ${sum(values):.2f}"
            for model, values in sorted(costs.items())
        ]
        missing = sum(r.cost_usd is None for r in performed)
        if missing:
            parts.append(f"비용 확인 불가 {missing}건")
        lines.extend(f"  비용: {part}" for part in parts)
    raised = [r for r in judged if r.codex == "findings"]
    clean = [r for r in judged if r.codex == "clean"]
    if judged:
        lines += [
            f"  Codex 지적 있음 {len(raised)}건 중 {reviewer}도 지적 {sum(bool(r.findings) for r in raised)}건"
            f" (같은 파일 {sum(bool(r.same_files) for r in raised)}건)",
            f"  Codex 지적 없음 {len(clean)}건 중 {reviewer}만 지적 {sum(bool(r.findings) for r in clean)}건",
            f"  Codex 결과를 찾지 못함 {len(judged) - len(raised) - len(clean)}건",
        ]
    return lines


def render(result: Result) -> str:
    lines = [f"리뷰 성적 {result.since} ~ {result.until} (UTC) · 저장소 {len(result.repos)}곳", ""]
    for reviewer in result.reviewers:
        lines += [*_reviewer_lines(reviewer, [r for r in result.rounds if r.reviewer == reviewer]), ""]
    lines.append("저장소별")
    for repo in result.repos:
        for reviewer in result.reviewers:
            own = [r for r in result.rounds if (r.repo, r.reviewer) == (repo, reviewer)]
            if not own:
                continue
            outcomes = Counter(r.outcome for r in own)
            judged = [r for r in own if r.findings is not None]
            findings = f"{sum(bool(r.findings) for r in judged):>3}/{len(judged)}"
            costs = [r.cost_usd for r in own if r.cost_usd is not None]
            missing = Counter(name for r in own for name in unread(r))
            unknown = ", ".join(f"{name} {missing[name]}" for name in ("결과", "실패 원인", "지적", "비용", "모델") if missing[name])
            lines.append(
                f"  {repo:<18}{reviewer:<9} 실행 {len(own) - outcomes['skipped'] - outcomes['not_started']:>3}"
                f"  완료 {outcomes['performed']:>3}  실패 {outcomes['failed']:>3}  건너뜀 {outcomes['skipped']:>3}"
                + (f"  시작 못 함 {outcomes['not_started']:>3}" if outcomes["not_started"] else "")
                + f"  지적 {findings if REVIEWERS[reviewer].marker else '  -'}"
                + (f"  비용 ${sum(costs):.2f}" if costs else "")
                + (f"  [확인 불가: {unknown}]" if unknown else "")
            )
    if result.unfinished or result.foreign:
        lines += ["", f"세지 않은 실행: 진행 중 {result.unfinished}건, 포크 {result.foreign}건"]
    if result.problems:
        lines += ["", f"읽지 못한 것 {len(result.problems)}건"]
        lines += [f"  - {problem}" for problem in result.problems[:20]]
        if len(result.problems) > 20:
            lines.append(f"  - 그 밖에 {len(result.problems) - 20}건 (--json 파일에 모두 있음)")
    return "\n".join(lines) + "\n"


def _day(value: str) -> str:
    return dt.datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")


def main(argv: Sequence[str] | None = None) -> int:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    fleet = [CENTRAL_REPO, *config["repos"]]
    parser = argparse.ArgumentParser(description="관리형 리뷰어의 성적을 GitHub 기록에서 읽어 보여 준다 (읽기 전용)")
    parser.add_argument("--since", type=_day, help="시작일 YYYY-MM-DD, UTC (기본: 종료일 포함 14일)")
    parser.add_argument("--until", type=_day, help="종료일 YYYY-MM-DD, UTC (기본: 오늘)")
    parser.add_argument("--repo", action="append", help="이 저장소만 읽는다 (여러 번 가능)")
    parser.add_argument("--reviewer", action="append", choices=list(REVIEWERS), help="이 리뷰어만 읽는다 (여러 번 가능)")
    parser.add_argument("--json", type=Path, metavar="PATH", help="실행 한 건씩의 기록을 저장할 파일")
    args = parser.parse_args(argv)

    until = args.until or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    since = args.since or (dt.date.fromisoformat(until) - dt.timedelta(days=13)).isoformat()
    if since > until:
        parser.error("--since가 --until보다 늦습니다")
    unknown = sorted(set(args.repo or ()) - set(fleet))
    if unknown:
        parser.error(f"fleet에 없는 저장소: {', '.join(unknown)}")
    if args.json and not args.json.parent.is_dir():
        parser.error(f"폴더가 없습니다: {args.json.parent}")

    owner = config["gh_owner"]
    repos = [repo for repo in fleet if not args.repo or repo in args.repo]
    reviewers = [name for name in REVIEWERS if not args.reviewer or name in args.reviewer]
    result = collect(GitHub(owner), owner, repos, reviewers, since, until)
    print(render(result), end="")
    if args.json:
        args.json.write_text(
            json.dumps({"schema": 1, "incomplete": result.incomplete, **asdict(result)}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    return 1 if result.incomplete else 0


if __name__ == "__main__":
    raise SystemExit(main())
