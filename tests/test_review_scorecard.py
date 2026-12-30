from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/review_scorecard.py"

SPEC = importlib.util.spec_from_file_location("review_scorecard", SCRIPT)
assert SPEC and SPEC.loader
card = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = card
SPEC.loader.exec_module(card)

HEAD = "a" * 40
OTHER = "b" * 40
CLAUDE = "<!-- automation:claude-code-review:v3 -->"


def notice(outcome="performed", reason="success", *, reviewer="claude", head=HEAD, pr=7) -> str:
    return f"reviewer={reviewer} outcome={outcome} reason={reason} head={head} pr={pr}"


def check(number, name, conclusion="SUCCESS", message=None) -> dict:
    nodes = [{"title": "", "message": "runner note"}]
    if message is not None:
        nodes.append({"title": "review-outcome", "message": message})
    return {
        "databaseId": number,
        "name": name,
        "conclusion": conclusion,
        "annotations": {"nodes": nodes},
    }


def blocked(number, name) -> dict:
    """A job that GitHub refused to start, with the text it put on one on 2026-12-29."""
    text = (
        "The job was not started because recent account payments have failed or your spending limit needs to be "
        "increased. Please check the 'Billing & plans' section in your settings"
    )
    return {**check(number, name, "FAILURE"), "annotations": {"nodes": [{"title": "", "message": text}]}}


def suite(*checks, more=False) -> dict:
    return {"checkRuns": {"pageInfo": {"hasNextPage": more}, "nodes": list(checks)}}


def sticky(run_id, prose, *, status="success", quality=2, accepted=None, marker=CLAUDE, attempt=1) -> str:
    state = {
        "schema": 3,
        "run_id": run_id,
        "run_attempt": attempt,
        "attempt_status": status,
        "quality_schema": quality,
        "accepted_count": accepted,
    }
    return (
        f"## Claude Code Review (latest)\n{marker}\n"
        f"<!-- automation-state:{json.dumps(state, separators=(',', ':'))} -->\n\n"
        f"- Status: {status}\n- Reviewed: {HEAD}\n\n{prose}\n"
    )


def comment(body, *, author="github-actions", kind="Bot", edits=()) -> dict:
    return {
        "author": {"__typename": kind, "login": author},
        "body": body,
        "userContentEdits": {"nodes": [{"diff": text} for text in edits]},
    }


def pull(*comments, inline=(), more=False) -> dict:
    page = {"pageInfo": {"hasNextPage": more}}
    nodes = [
        {"path": path, "originalCommit": {"oid": oid}}
        for path, oid in inline
    ]
    reviews = [{"author": {"login": "chatgpt-codex-connector"}, "comments": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}}]
    return {
        "comments": {**page, "nodes": list(comments)},
        "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": reviews if inline else []},
    }


def receipt(head=HEAD) -> dict:
    return comment(
        f"Codex Review: Didn't find any major issues. Nice work!\n\n**Reviewed commit:** `{head[:10]}`",
        author="chatgpt-codex-connector",
    )


# --- reading rules -------------------------------------------------------


def test_notice_comes_from_the_newest_check_run_that_ran() -> None:
    found = card.pick_notice(
        suite(
            check(1, "claude-review / claude-review", "FAILURE", notice("failed", "provider_failure")),
            check(5, "claude-review / claude-review", "SUCCESS", notice()),
            check(9, "claude-review / Workflow Skipped", "SKIPPED"),
        ),
        "claude",
    )
    assert found == card.Notice("performed", "success", HEAD, 7, 5)


def test_missing_notice_is_unknown_even_when_the_job_succeeded() -> None:
    found = card.pick_notice(suite(check(5, "claude-review / claude-review")), "claude")
    assert found.outcome == "unknown"
    assert found.job_id == 5


def test_an_older_notice_does_not_stand_in_for_a_newer_attempt_without_one() -> None:
    found = card.pick_notice(
        suite(
            check(1, "claude-review / claude-review", "SUCCESS", notice()),
            check(5, "claude-review / claude-review", "CANCELLED"),
        ),
        "claude",
    )
    assert found.outcome == "unknown"


@pytest.mark.parametrize(
    "message",
    [
        notice(reviewer="gemini"),
        notice("exploded"),
        notice() + " extra=1",
        "outcome=performed",
    ],
)
def test_malformed_or_foreign_notice_is_unknown(message: str) -> None:
    found = card.pick_notice(
        suite(check(5, "claude-review / claude-review", message=message)), "claude"
    )
    assert found.outcome == "unknown"


def test_a_notice_without_a_commit_keeps_its_outcome() -> None:
    message = notice("failed", "review_context_unavailable", head="unknown", pr="unknown")
    found = card.pick_notice(
        suite(check(5, "claude-review / claude-review", message=message)), "claude"
    )
    assert found == card.Notice("failed", "review_context_unavailable", None, None, 5)


def test_notice_in_another_job_is_ignored() -> None:
    found = card.pick_notice(suite(check(5, "tests / unit", message=notice())), "claude")
    assert found.outcome == "unknown"


def test_a_truncated_or_missing_suite_is_unknown() -> None:
    ran = check(5, "claude-review / claude-review", message=notice())
    assert card.pick_notice(suite(ran), "claude").outcome == "performed"
    assert card.pick_notice(suite(ran, more=True), "claude").outcome == "unknown"
    assert card.pick_notice(None, "claude").outcome == "unknown"


def test_a_run_whose_caller_skipped_the_review_was_not_asked() -> None:
    # automation's own callers run `check-secret` and then skip the reusable workflow as one job.
    skipped = check(6, "opencode-review", "SKIPPED")
    found = card.pick_notice(suite(check(5, "check-secret"), skipped), "opencode")
    assert (found.outcome, found.reason) == ("skipped", "caller_skipped")
    broken = card.pick_notice(suite(check(5, "check-secret", "FAILURE"), skipped), "opencode")
    assert broken.outcome == "unknown"
    assert card.pick_notice(suite(check(5, "check-secret")), "opencode").outcome == "unknown"
    assert card.pick_notice(suite(), "opencode").outcome == "unknown"


def test_a_review_that_github_did_not_start_is_not_a_review_with_an_unknown_result() -> None:
    gate, review = "gemini-review / Check if enabled", "gemini-review / gemini-review"
    skipped = check(6, review, "SKIPPED")
    found = card.pick_notice(suite(blocked(5, gate), skipped), "gemini")
    assert found == card.Notice("not_started", "job_not_started", None, None, None)
    # The same refusal can hit the review job itself, also on a later attempt.
    message = notice(reviewer="gemini")
    assert card.pick_notice(suite(check(5, gate), blocked(6, review)), "gemini").outcome == "not_started"
    assert card.pick_notice(suite(check(5, review, message=message), blocked(6, review)), "gemini").outcome == "not_started"
    assert card.pick_notice(suite(blocked(5, review), check(6, review, message=message)), "gemini").outcome == "performed"


def test_any_other_run_without_a_notice_stays_unknown() -> None:
    gate, skipped = "gemini-review / Check if enabled", check(6, "gemini-review / gemini-review", "SKIPPED")
    for others in ([check(5, gate, "CANCELLED")], [check(5, gate, "FAILURE")], [blocked(4, "x / lint"), check(5, gate, "FAILURE")]):
        assert card.pick_notice(suite(*others, skipped), "gemini").outcome == "unknown"
    # Without a skipped review job the suite says nothing about a review.
    assert card.pick_notice(suite(blocked(5, "x / lint")), "gemini").outcome == "unknown"


def test_opencode_notice_is_read_from_either_job() -> None:
    message = notice("failed", "quota_exhausted", reviewer="opencode")
    found = card.pick_notice(
        suite(
            check(3, "opencode-review / opencode-prepare", "SUCCESS"),
            check(4, "opencode-review / opencode-canonicalize", "FAILURE", message),
        ),
        "opencode",
    )
    assert (found.outcome, found.reason) == ("failed", "quota_exhausted")


def test_an_overwritten_review_is_found_in_the_edit_history() -> None:
    old, new = sticky(11, "### 1. bug\n`src/a.py:3`"), sticky(12, "No issues found.")
    data = pull(comment(new, edits=[new, old]))
    assert card.has_findings(card.find_body(data, "claude", 11)) is True
    assert card.has_findings(card.find_body(data, "claude", 12)) is False
    assert card.find_body(data, "claude", 13) is None


def test_a_rerun_is_judged_by_its_newest_attempt() -> None:
    first, second = sticky(11, "`a.py:1` leaks"), sticky(11, "No issues found.", attempt=2)
    for data in (pull(comment(first), comment(second)), pull(comment(second, edits=[first, second]))):
        assert card.has_findings(card.find_body(data, "claude", 11)) is False


def test_a_person_quoting_the_marker_is_not_a_review() -> None:
    pasted = comment(sticky(11, "No issues found."), author="someone", kind="User")
    quoted = comment("look:\n" + sticky(11, "No issues found."))
    assert card.find_body(pull(pasted, quoted), "claude", 11) is None


def test_a_failed_attempt_has_no_findings_verdict() -> None:
    body = sticky(11, "No issues found.", status="failure")
    assert card.find_body(pull(comment(body)), "claude", 11) is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (sticky(1, "No issues found."), False),
        (sticky(1, "No issues found. But `a.py:1` leaks."), True),
        (sticky(1, "## 리뷰\n`a.py:1`에서 값이 틀립니다."), True),
        (sticky(1, ""), None),
        (sticky(1, "No validated blocking issues found.", quality=1, accepted=0), False),
        (sticky(1, "[HIGH] x", quality=1, accepted=2), True),
        (sticky(1, "[HIGH] x", quality=1, accepted=None), None),
        (sticky(1, "x", quality=9), None),
        (None, None),
    ],
)
def test_findings_rule(body, expected) -> None:
    assert card.has_findings(body) is expected


def test_codex_verdict_is_tied_to_the_commit() -> None:
    assert card.codex_verdict(pull(inline=[("src/a.py", HEAD)]), HEAD) == ("findings", ["src/a.py"])
    assert card.codex_verdict(pull(inline=[("src/a.py", OTHER)]), HEAD) == (None, [])
    assert card.codex_verdict(pull(receipt()), HEAD) == ("clean", [])
    assert card.codex_verdict(pull(receipt(OTHER)), HEAD) == (None, [])
    assert card.codex_verdict(pull(receipt(), inline=[("a.py", HEAD)]), HEAD)[0] == "findings"
    assert card.codex_verdict(None, HEAD) == (None, [])


def test_deleted_users_and_missing_values_do_not_stop_the_reading() -> None:
    data = pull(comment(sticky(12, "No issues found."), edits=[None, sticky(11, "`a.py:1` leaks")]), inline=[("a.py", HEAD)])
    data["comments"]["nodes"].insert(0, {**receipt(), "author": None})
    data["reviews"]["nodes"].insert(0, {"author": None, "comments": {"nodes": []}})
    data["reviews"]["nodes"][1]["comments"]["nodes"].insert(0, {"path": "gone.py", "originalCommit": None})
    assert card.has_findings(card.find_body(data, "claude", 11)) is True
    assert card.codex_verdict(data, HEAD) == ("findings", ["a.py"])
    data["reviews"]["nodes"] = []
    assert card.codex_verdict(data, HEAD) == (None, [])


def test_same_file_needs_a_cited_line_in_the_same_path() -> None:
    body = sticky(1, "`src/a.py:3`, `b.sh:10`, `postinst_test.py:5`, and pkg/postinst")
    assert card.same_files(body, ["src/a.py", "lib/src/b.sh", "pkg/postinst", "other/a.py"]) == [
        "src/a.py",
        "lib/src/b.sh",
    ]


def test_cost_is_the_last_one_in_the_log_and_missing_is_unknown() -> None:
    log = (
        '2026-12-22T00:00:01Z   "model": "claude-opus-5-6",\n'
        '2026-12-22T00:00:02Z   "total_cost_usd": 0.1,\n'
        '2026-12-22T00:00:03Z   "total_cost_usd": 0.2616784,\n'
    )
    assert card.parse_cost(log) == ("claude-opus-5-6", 0.2616784)
    assert card.parse_cost("no numbers here") == (None, None)


# Lines from the log of wlan-package run 50004234259 (2026-12-17).
WEEKLY = """2026-12-17T07:51:00Z         "text": "You've hit your weekly limit · resets 5am (UTC)"
2026-12-17T07:51:00Z   "api_error_status": 429,
2026-12-17T07:51:00Z     "plan_limit_line": "You've hit your weekly limit · resets 5am (UTC)"
"""


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (WEEKLY, True),
        (WEEKLY.replace("429", "529"), False),
        (WEEKLY.replace("weekly limit", "session limit"), False),
        ("the diff says: You've hit your weekly limit · resets 5am\n\"api_error_status\": 429,", False),
        ("", False),
    ],
    ids=["weekly", "other-status", "other-limit", "quoted-in-text", "empty"],
)
def test_weekly_limit_needs_the_status_and_the_providers_own_line(log, expected) -> None:
    assert card.hit_weekly_limit(log) is expected


# --- collection and output ----------------------------------------------


class FakeGitHub:
    """Answers with the shapes the real API returned on 2026-12-23."""

    def __init__(self, repos: dict) -> None:
        self.repos = repos
        self.unreadable: set[str] = set()

    def workflow_files(self, repo):
        if f"{repo}:workflows" in self.unreadable:
            raise card.ReadError("HTTP 503")
        return {run["file"] for run in self.repos[repo]["runs"]}

    def runs(self, repo, file, since, until):
        found = [run for run in self.repos[repo]["runs"] if run["file"] == file]
        return found, self.repos[repo].get("total", len(found))

    def suites(self, ids):
        if self.unreadable & set(ids):
            raise card.ReadError("HTTP 504")
        by_id = {run["check_suite_node_id"]: run["suite"] for r in self.repos.values() for run in r["runs"]}
        return [by_id[i] for i in ids]

    def pull(self, repo, number):
        if f"{repo}#{number}" in self.unreadable:
            raise card.ReadError("HTTP 502")
        return self.repos[repo]["pulls"][number]

    def log(self, repo, job_id):
        if f"{repo}:{job_id}" in self.unreadable:
            raise card.ReadError("HTTP 410")
        return self.repos[repo]["logs"][job_id]


def run(number, message, *, file="claude-code-review.yml", repo="alpha", conclusion="success", status="completed", source=None):
    job = {"claude-code-review.yml": "claude-review", "gemini-auto-review.yml": "gemini-review"}[file]
    return {
        "id": number,
        "file": file,
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-20T00:00:00Z",
        "check_suite_node_id": f"CS_{number}",
        "head_repository": {"full_name": source or f"owner/{repo}"},
        "suite": suite(check(number * 10, f"x / {job}", message=message)),
    }


COST = '"model": "claude-opus-5-6",\n"total_cost_usd": {},\n'


@pytest.fixture
def github() -> FakeGitHub:
    found = sticky(1, "### 1. bug\n`src/a.py:3`")
    clean = sticky(2, "No issues found.")
    return FakeGitHub(
        {
            "alpha": {
                "runs": [
                    run(1, notice(pr=7)),
                    run(2, notice(pr=7, head=OTHER)),
                    run(3, notice("failed", "provider_failure", pr=7)),
                    run(4, notice("skipped", "review_auto_false", pr=7)),
                    run(5, None),
                    run(6, notice(pr=7), conclusion="skipped"),
                    run(7, notice(pr=7), status="in_progress", conclusion=None),
                    run(8, notice(pr=7), source="stranger/alpha"),
                    run(9, notice("failed", "publication_failed", reviewer="gemini"), file="gemini-auto-review.yml"),
                ],
                "pulls": {7: pull(comment(clean, edits=[clean, found]), receipt(OTHER), inline=[("src/a.py", HEAD)])},
                "logs": {10: COST.format("1.5"), 20: COST.format("0.5"), 30: WEEKLY},
            }
        }
    )


def collect(github, **options):
    return card.collect(
        github, "owner", ["alpha"], ["claude", "gemini"], "2026-12-08", "2026-12-22", **options
    )


def test_collect_reads_each_run_once(github) -> None:
    result = collect(github)
    assert [(r.run_id, r.outcome) for r in result.rounds] == [
        (1, "performed"),
        (2, "performed"),
        (3, "failed"),
        (4, "skipped"),
        (5, "unknown"),
        (6, "skipped"),
        (9, "failed"),
    ]
    assert result.rounds[5].reason == "caller_skipped"
    first, second = result.rounds[:2]
    assert (first.findings, first.codex, first.same_files, first.cost_usd) == (True, "findings", ["src/a.py"], 1.5)
    assert (second.findings, second.codex, second.cost_usd) == (False, "clean", 0.5)
    assert (result.unfinished, result.foreign) == (1, 1)
    assert result.problems == []


def test_unreadable_parts_are_unknown_and_reported(github) -> None:
    github.unreadable = {"alpha#7", "alpha:10"}
    result = collect(github)
    first = result.rounds[0]
    assert (first.outcome, first.findings, first.codex, first.cost_usd) == ("performed", None, None, None)
    assert len(result.problems) == 2
    text = card.render(result)
    assert "  비용: 비용 확인 불가 1건" in text
    assert "지적 있는 리뷰 0 / 0 · 확인 불가 2건" in text
    assert "HTTP 410" in text and "HTTP 502" in text


def test_a_failed_batch_keeps_its_runs_as_unknown(github) -> None:
    github.unreadable = {"CS_1"}
    result = collect(github)
    assert [r.run_id for r in result.rounds] == [1, 2, 3, 4, 5, 6, 9]
    assert {r.outcome for r in result.rounds if r.run_id != 6} == {"unknown"}
    assert any("HTTP 504" in problem for problem in result.problems)


def test_every_batch_is_read(github) -> None:
    github.repos["alpha"]["runs"] = [run(n, notice("refused", "duplicate_head")) for n in range(1, 61)]
    result = collect(github)
    assert [(r.run_id, r.outcome) for r in result.rounds] == [(n, "refused") for n in range(1, 61)]


def test_a_run_from_a_deleted_repository_is_not_counted(github) -> None:
    github.repos["alpha"]["runs"][0]["head_repository"] = None
    result = collect(github)
    assert 1 not in [r.run_id for r in result.rounds]
    assert result.foreign == 2


@pytest.mark.parametrize("part", ["comments", "reviews"])
def test_a_truncated_pull_request_is_reported(github, part) -> None:
    github.repos["alpha"]["pulls"][7][part]["pageInfo"]["hasNextPage"] = True
    assert any("alpha#7" in problem and "100" in problem for problem in collect(github).problems)


def test_truncated_codex_comments_are_reported(github) -> None:
    review = github.repos["alpha"]["pulls"][7]["reviews"]["nodes"][0]
    review["comments"]["pageInfo"]["hasNextPage"] = True
    result = collect(github)
    assert any("alpha#7" in problem and "Codex" in problem and "50" in problem for problem in result.problems)
    for author in ({"login": "someone"}, None):
        review["author"] = author
        assert collect(github).problems == []


def test_a_listing_shorter_than_its_total_is_reported(github) -> None:
    github.repos["alpha"]["total"] = 1200
    assert any("1200" in problem for problem in collect(github).problems)


def test_an_unreadable_repository_is_reported_not_shown_as_quiet(github) -> None:
    github.unreadable = {"alpha:workflows"}
    result = collect(github)
    assert result.rounds == []
    assert any("alpha" in problem and "HTTP 503" in problem for problem in result.problems)


def test_table_shows_rates_reasons_cost_and_overlap(github) -> None:
    text = card.render(collect(github))
    assert "claude: 실행 4건" in text
    assert "완료 2 · 실패 1 · 확인 불가 1" in text
    assert "(건너뜀 2)" in text
    assert "성공률 67% (완료 2 / 완료+실패 3)" in text
    assert "provider_failure 1" in text
    assert "지적 있는 리뷰 1 / 2" in text
    assert "claude-opus-5-6 2건, 중앙값 $1.00, 합계 $2.00" in text
    assert "Codex 지적 있음 1건 중 claude도 지적 1건 (같은 파일 1건)" in text
    assert "Codex 지적 없음 1건 중 claude만 지적 0건" in text
    assert "gemini: 실행 1건" in text
    assert "publication_failed 1" in text


def test_reviews_that_did_not_start_are_counted_apart(github) -> None:
    before = card.render(collect(github))
    assert "시작 못 함" not in before
    broken = next(r for r in github.repos["alpha"]["runs"] if r["id"] == 5)
    broken["suite"] = suite(blocked(50, "x / Check if enabled"), check(51, "x / claude-review", "SKIPPED"))
    result = collect(github)
    text = card.render(result)
    assert "claude: 실행 3건 (건너뜀 2 · 시작 못 함 1)" in text
    assert "완료 2 · 실패 1\n" in text
    row = next(line for line in text.splitlines() if line.startswith("  alpha") and "claude" in line)
    assert "실행   3" in row and "건너뜀   2  시작 못 함   1" in row
    assert "확인 불가" not in text
    assert result.incomplete is False


def test_a_failure_caused_by_the_weekly_limit_is_named(github) -> None:
    result = collect(github)
    assert [r.weekly_limit for r in result.rounds if r.outcome == "failed"] == [True, None]
    assert "  provider_failure 중 Claude 주간 한도 1건\n" in card.render(result)
    github.repos["alpha"]["logs"][30] = "some other error"
    assert "주간 한도" not in card.render(collect(github))


def test_an_unreadable_failure_log_is_unknown_not_another_cause(github) -> None:
    github.unreadable = {"alpha:30"}
    result = collect(github)
    assert result.incomplete
    assert any("alpha" in problem and "HTTP 410" in problem for problem in result.problems)
    text = card.render(result)
    assert "  provider_failure 중 Claude 주간 한도 0건 · 확인 불가 1건\n" in text
    assert "[확인 불가: 결과 1, 실패 원인 1]" in text


def test_repository_rows_show_what_could_not_be_read(github) -> None:
    row = next(line for line in card.render(collect(github)).splitlines() if line.startswith("  alpha") and "claude" in line)
    assert "지적   1/2" in row and "비용 $2.00" in row and "건너뜀   2" in row
    assert row.endswith("[확인 불가: 결과 1]")
    github.unreadable = {"alpha#7", "alpha:10"}
    row = next(line for line in card.render(collect(github)).splitlines() if line.startswith("  alpha") and "claude" in line)
    assert "지적   0/0" in row and "비용 $0.50" in row
    assert row.endswith("[확인 불가: 결과 1, 지적 2, 비용 1]")


def test_a_cost_without_its_model_is_named_in_the_repository_row(github) -> None:
    github.repos["alpha"]["logs"][20] = '"total_cost_usd": 0.5,'
    row = next(line for line in card.render(collect(github)).splitlines() if line.startswith("  alpha") and "claude" in line)
    assert row.endswith("[확인 불가: 결과 1, 모델 1]")


def test_opencode_findings_are_not_judged_rather_than_zero() -> None:
    done = card.Round("alpha", "opencode", 1, "2026-12-20T00:00:00Z", "performed", "success", HEAD, 7, 5)
    result = card.Result("2026-12-08", "2026-12-22", ["alpha"], ["opencode"], [done])
    text = card.render(result)
    assert "지적은 판정하지 않음" in text
    assert "지적   -" in text
    assert "확인 불가" not in text
    assert result.incomplete is False


@pytest.mark.parametrize(
    ("changes", "incomplete"),
    [
        ({}, False),
        ({"outcome": "unknown"}, True),
        ({"findings": None}, True),
        ({"cost_usd": None}, True),
        ({"model": None}, True),
        ({"outcome": "failed", "findings": None, "cost_usd": None}, False),
        ({"reviewer": "gemini", "cost_usd": None}, False),
    ],
)
def test_an_unknown_value_makes_the_result_incomplete(changes, incomplete) -> None:
    values = {
        "repo": "alpha", "reviewer": "claude", "run_id": 1, "created_at": "2026-12-20T00:00:00Z",
        "outcome": "performed", "reason": "success", "head": HEAD, "pr": 7, "job_id": 5,
        "findings": False, "model": "claude-opus-5-6", "cost_usd": 0.5,
    }
    result = card.Result("2026-12-08", "2026-12-22", ["alpha"], ["claude"], [card.Round(**{**values, **changes})])
    assert result.incomplete is incomplete


def test_main_writes_json_and_returns_one_when_something_was_unread(github, monkeypatch, tmp_path, capsys) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"gh_owner": "owner", "repos": {"alpha": {}}}), encoding="utf-8")
    monkeypatch.setattr(card, "CONFIG", config)
    monkeypatch.setattr(card, "GitHub", lambda owner: github)
    path = tmp_path / "out.json"
    arguments = ["--since", "2026-12-08", "--until", "2026-12-22", "--repo", "alpha", "--json", str(path)]
    assert card.main(arguments) == 1  # run 5 left no notice
    github.repos["alpha"]["runs"] = [r for r in github.repos["alpha"]["runs"] if r["id"] != 5]
    assert card.main(arguments) == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["since"] == "2026-12-08"
    assert saved["rounds"][0]["cost_usd"] == 1.5
    github.unreadable = {"alpha:10"}
    assert card.main(arguments) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["rounds"][0]["cost_usd"] is None
    assert "alpha" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [
        ["--since", "12/08"],
        ["--since", "2026-12-22", "--until", "2026-12-08"],
        ["--repo", "not-in-fleet"],
    ],
)
def test_bad_arguments_stop_before_reading(arguments, monkeypatch) -> None:
    monkeypatch.setattr(card, "GitHub", lambda owner: pytest.fail("GitHub was read"))
    with pytest.raises(SystemExit) as stopped:
        card.main(arguments)
    assert stopped.value.code == 2


def test_listing_reads_every_page_and_retries_only_what_can_recover(monkeypatch) -> None:
    calls = []

    def fake(arguments):
        calls.append(arguments)
        page = int(arguments[-1].rsplit("page=", 1)[1])
        size = {1: 100, 2: 12}[page]
        return 0, json.dumps({"total_count": 112, "workflow_runs": [{"id": page * 1000 + i} for i in range(size)]}), ""

    monkeypatch.setattr(card, "_gh", fake)
    monkeypatch.setattr(card.time, "sleep", lambda seconds: None)
    found, total = card.GitHub("owner").runs("alpha", "x.yml", "2026-12-08", "2026-12-22")
    assert (len(found), total, len(calls)) == (112, 112, 2)

    def windowed(arguments):  # GitHub serves at most 1000 runs, then answers total_count 0
        page = int(arguments[-1].rsplit("page=", 1)[1])
        items = [{"id": page * 1000 + i} for i in range(100)] if page <= 10 else []
        return 0, json.dumps({"total_count": 2500 if page <= 10 else 0, "workflow_runs": items}), ""

    monkeypatch.setattr(card, "_gh", windowed)
    found, total = card.GitHub("owner").runs("alpha", "x.yml", "2026-12-08", "2026-12-22")
    assert (len(found), total) == (1000, 2500)

    def moving(arguments):  # a new run pushes the last one of page 1 onto page 2
        page = int(arguments[-1].rsplit("page=", 1)[1])
        items = {1: range(151, 51, -1), 2: range(52, 1, -1)}.get(page, ())
        return 0, json.dumps({"total_count": 151, "workflow_runs": [{"id": i} for i in items]}), ""

    monkeypatch.setattr(card, "_gh", moving)
    found, total = card.GitHub("owner").runs("alpha", "x.yml", "2026-12-08", "2026-12-22")
    assert (len(found), len({r["id"] for r in found}), total) == (150, 150, 151)

    files = {"total_count": 1, "workflows": [{"path": ".github/workflows/x.yml"}]}
    monkeypatch.setattr(card, "_gh", lambda arguments: (0, json.dumps(files), ""))
    assert card.GitHub("owner").workflow_files("alpha") == {"x.yml"}
    files["total_count"] = 101
    with pytest.raises(card.ReadError, match="101"):
        card.GitHub("owner").workflow_files("alpha")

    answers = [(1, "", "gh: Bad gateway (HTTP 502)"), (0, "text", "")]
    monkeypatch.setattr(card, "_gh", lambda arguments: answers.pop(0))
    assert card.GitHub("owner").log("alpha", 1) == "text"

    gone = [(1, "", "gh: Server Error (HTTP 410)")]
    monkeypatch.setattr(card, "_gh", lambda arguments: gone.pop(0))
    with pytest.raises(card.ReadError, match="410"):
        card.GitHub("owner").log("alpha", 1)
