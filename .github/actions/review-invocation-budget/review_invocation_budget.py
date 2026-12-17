"""Pure, fail-closed state transitions for review invocation budgets."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Mapping, Sequence
from urllib.parse import quote


Reviewer = Literal["claude", "gemini", "opencode"]
Outcome = Literal["success", "provider_failure", "quality_filtered", "checkpoint_failure", "wall_time_exhausted"]
Decision = Literal["claimed", "finalized", "state_invalid", "diff_unavailable", "authenticated_reuse", "duplicate_head", "duplicate_effective_diff", "input_budget_exhausted", "round_budget_exhausted", "total_usage_budget_exhausted"]

SCHEMA = 2
CHECKPOINT_SCHEMA = 1
STATE_PREFIX = "<!-- automation-budget-state:"
STATE_SUFFIX = " -->"
MARKERS = {
    "claude": "<!-- automation:review-invocation-budget:claude:v1 -->",
    "gemini": "<!-- automation:review-invocation-budget:gemini:v1 -->",
    "opencode": "<!-- automation:review-invocation-budget:opencode:v1 -->",
}
WORKFLOWS = {
    "claude": ".github/workflows/claude-code-review.yml",
    "gemini": ".github/workflows/gemini-auto-review.yml",
    "opencode": ".github/workflows/opencode-auto-review.yml",
}
CENTRAL_REPOSITORY = "jhw7500/automation"

_HEAD = re.compile(r"[0-9a-f]{40}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_FINDING = re.compile(r"RVW-[0-9a-f]{12}\Z")
_CALLER_WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9_./-]+\.ya?ml\Z")
_WORKFLOW_REF = re.compile(r"[^\x00-\x20\x7f]{1,256}\Z")
_OUTCOMES = {"success", "provider_failure", "quality_filtered", "checkpoint_failure", "wall_time_exhausted"}
# A collaborator dismisses one finding per comment with this exact grammar. Comment bodies
# stay outside the trust boundary: nothing but the finding ID is read from them, and only
# after the author's repository permission has been fetched from the collaborators API.
_DISMISS_COMMAND = re.compile(r"dismiss (RVW-[0-9a-f]{12}) (\S[^\r\n]*)\Z")
_DISMISS_PERMISSIONS = frozenset({"admin", "maintain", "write"})
MAX_DISMISSED_FINDINGS = 16
# Anyone who can comment can add a permission lookup, so the actor list is bounded too.
MAX_PERMISSION_ACTORS = 16


class BudgetStateError(ValueError):
    """The persisted state or a state-machine input is unsafe to use."""


def _integer(value: object, name: str, *, positive: bool = False, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BudgetStateError(f"{name}_invalid")
    if positive and value <= 0:
        raise BudgetStateError(f"{name}_invalid")
    if minimum is not None and value < minimum:
        raise BudgetStateError(f"{name}_invalid")
    return value


def _string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise BudgetStateError(f"{name}_invalid")
    return value


def _hash(value: object, pattern: re.Pattern[str], name: str) -> str:
    value = _string(value, name)
    if pattern.fullmatch(value) is None:
        raise BudgetStateError(f"{name}_invalid")
    return value


def _exact_keys(value: object, keys: set[str], name: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise BudgetStateError(f"{name}_invalid")
    return value


MAX_ROUNDS_VARIABLE = "REVIEW_MAX_ROUNDS"
MAX_ROUNDS_DEFAULT = 5
MAX_ROUNDS_CEILING = 5
MAX_OVERRIDE_ROUNDS = 2


def configured_max_rounds() -> int:
    """Read the automatic-round budget from the repository variable, fail-safe.

    An absent or empty variable keeps the authenticated default. Anything else that
    is not a plain ASCII decimal integer inside 1..MAX_ROUNDS_CEILING is reported
    and discarded, so a typo lowers cost rather than raising it. str.isdigit() alone
    would accept superscripts and other scripts that int() then rejects.
    """

    raw = os.environ.get(MAX_ROUNDS_VARIABLE, "")
    if raw == "":
        return MAX_ROUNDS_DEFAULT
    value = int(raw) if raw.isascii() and raw.isdigit() else None
    if value is None or not 1 <= value <= MAX_ROUNDS_CEILING:
        print(
            f"{MAX_ROUNDS_VARIABLE}={raw!r} is not an integer in "
            f"1..{MAX_ROUNDS_CEILING}; using {MAX_ROUNDS_DEFAULT}",
            file=sys.stderr,
        )
        return MAX_ROUNDS_DEFAULT
    return value


@dataclass(frozen=True)
class BudgetPolicy:
    max_rounds: int = 5
    max_override_rounds: int = 2
    max_calls_per_round: int = 1
    max_wall_seconds_per_round: int = 600
    max_estimated_tokens_per_round: int = 200_000
    max_estimated_tokens_total: int = 400_000

    @classmethod
    def for_reviewer(cls, reviewer: Reviewer) -> "BudgetPolicy":
        if reviewer not in MARKERS:
            raise BudgetStateError("reviewer_invalid")
        return cls(
            max_rounds=configured_max_rounds(),
            max_calls_per_round={"claude": 1, "gemini": 3, "opencode": 2}[reviewer],
            max_wall_seconds_per_round={
                "claude": 1080, "gemini": 600, "opencode": 600,
            }[reviewer],
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "max_rounds": self.max_rounds,
            "max_override_rounds": self.max_override_rounds,
            "max_calls_per_round": self.max_calls_per_round,
            "max_wall_seconds_per_round": self.max_wall_seconds_per_round,
            "max_estimated_tokens_per_round": self.max_estimated_tokens_per_round,
            "max_estimated_tokens_total": self.max_estimated_tokens_total,
        }

    @classmethod
    def from_dict(cls, value: object) -> "BudgetPolicy":
        keys = set(cls().to_dict())
        value = _exact_keys(value, keys, "budgets")
        return cls(**{key: _integer(value[key], key, positive=True) for key in keys})


@dataclass(frozen=True)
class AuthenticatedReview:
    success: bool
    head_sha: str | None
    full_diff_sha256: str | None
    remaining_finding_ids: tuple[str, ...] = ()

    def covers_hash(self, full_diff_sha256: str) -> bool:
        return self.success and self.full_diff_sha256 == full_diff_sha256


@dataclass(frozen=True)
class OverrideEvent:
    event_id: int
    event: str
    label: str | None
    actor_permission: str | None


@dataclass(frozen=True)
class DismissEvent:
    event_id: int
    finding_id: str
    actor_permission: str | None


@dataclass(frozen=True)
class DismissedFinding:
    finding_id: str
    comment_id: int

    def to_dict(self) -> dict[str, object]:
        return {"comment_id": self.comment_id, "finding_id": self.finding_id}

    @classmethod
    def from_dict(cls, value: object) -> "DismissedFinding":
        if not isinstance(value, dict) or set(value) != {"comment_id", "finding_id"}:
            raise BudgetStateError("dismissed_findings_invalid")
        finding_id = value["finding_id"]
        comment_id = value["comment_id"]
        if (not isinstance(finding_id, str) or _FINDING.fullmatch(finding_id) is None or
                isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0):
            raise BudgetStateError("dismissed_findings_invalid")
        return cls(finding_id, comment_id)


def parse_dismiss_command(body: object) -> str | None:
    """Return the finding ID named by an exact `dismiss RVW-<12 hex> <reason>` comment."""
    if not isinstance(body, str):
        return None
    match = _DISMISS_COMMAND.fullmatch(body.rstrip())
    return None if match is None else match.group(1)


@dataclass(frozen=True)
class RunProvenance:
    repository: str
    pr: int
    head_sha: str
    caller_workflow_path: str
    caller_event: str
    referenced_workflow_path: str
    referenced_workflow_ref: str
    referenced_workflow_sha: str
    run_id: int
    run_attempt: int
    status: str
    conclusion: str | None


@dataclass(frozen=True)
class InvocationRoute:
    kind: Literal[
        "automatic", "authorized_override", "default_branch_rollout_fallback"
    ]
    request_comment_id: int | None = None
    request_nonce: str | None = None
    original_run_id: int | None = None
    original_run_attempt: int | None = None
    expected_base_sha: str | None = None
    release_commit: str | None = None
    managed_diff_sha256: str | None = None
    automatic_comment_id: int | None = None
    automatic_state_sha256: str | None = None

    @classmethod
    def automatic(cls) -> "InvocationRoute":
        return cls(kind="automatic")

    @classmethod
    def from_legacy_event(cls, event: str) -> "InvocationRoute":
        kinds = {
            "pull_request": "automatic",
            "workflow_dispatch": "authorized_override",
        }
        if event not in kinds:
            raise BudgetStateError("invocation_route_invalid")
        return cls(kind=kinds[event])

    def to_dict(self) -> dict[str, object]:
        if self.kind in {"automatic", "authorized_override"}:
            if any(
                value is not None
                for value in (
                    self.request_comment_id, self.request_nonce,
                    self.original_run_id, self.original_run_attempt,
                    self.expected_base_sha, self.release_commit,
                    self.managed_diff_sha256, self.automatic_comment_id,
                    self.automatic_state_sha256,
                )
            ):
                raise BudgetStateError("invocation_route_invalid")
            return {"kind": self.kind}
        payload = {
            "kind": self.kind,
            "request_comment_id": self.request_comment_id,
            "request_nonce": self.request_nonce,
            "original_run_id": self.original_run_id,
            "original_run_attempt": self.original_run_attempt,
            "expected_base_sha": self.expected_base_sha,
            "release_commit": self.release_commit,
            "managed_diff_sha256": self.managed_diff_sha256,
            "automatic_comment_id": self.automatic_comment_id,
            "automatic_state_sha256": self.automatic_state_sha256,
        }
        InvocationRoute.from_dict(payload)
        return payload

    @classmethod
    def from_dict(cls, value: object) -> "InvocationRoute":
        try:
            if not isinstance(value, dict):
                raise BudgetStateError("invocation_route_invalid")
            kind = value.get("kind")
            if kind in {"automatic", "authorized_override"}:
                _exact_keys(value, {"kind"}, "invocation_route")
                return cls(kind=kind)
            if kind != "default_branch_rollout_fallback":
                raise BudgetStateError("invocation_route_invalid")
            keys = {
                "kind", "request_comment_id", "request_nonce", "original_run_id",
                "original_run_attempt", "expected_base_sha", "release_commit",
                "managed_diff_sha256", "automatic_comment_id", "automatic_state_sha256",
            }
            value = _exact_keys(value, keys, "invocation_route")
            return cls(
                kind=kind,
                request_comment_id=_integer(
                    value["request_comment_id"], "request_comment_id", positive=True,
                ),
                request_nonce=_hash(value["request_nonce"], _NONCE, "request_nonce"),
                original_run_id=_integer(
                    value["original_run_id"], "original_run_id", positive=True,
                ),
                original_run_attempt=_integer(
                    value["original_run_attempt"], "original_run_attempt", positive=True,
                ),
                expected_base_sha=_hash(
                    value["expected_base_sha"], _HEAD, "expected_base_sha",
                ),
                release_commit=_hash(value["release_commit"], _HEAD, "release_commit"),
                managed_diff_sha256=_hash(
                    value["managed_diff_sha256"], _HASH, "managed_diff_sha256",
                ),
                automatic_comment_id=_integer(
                    value["automatic_comment_id"], "automatic_comment_id", positive=True,
                ),
                automatic_state_sha256=_hash(
                    value["automatic_state_sha256"], _HASH, "automatic_state_sha256",
                ),
            )
        except (BudgetStateError, KeyError, TypeError) as exc:
            raise BudgetStateError("invocation_route_invalid") from exc


def decode_invocation_route(
    value: object, *, schema: int, caller_event: str,
) -> InvocationRoute:
    if schema == 1:
        return InvocationRoute.from_legacy_event(caller_event)
    if schema == 2:
        return InvocationRoute.from_dict(value)
    raise BudgetStateError("schema_invalid")


@dataclass(frozen=True)
class Invocation:
    run_id: int
    run_attempt: int
    head_sha: str
    full_diff_sha256: str
    caller_workflow_path: str
    caller_event: str
    referenced_workflow_path: str
    referenced_workflow_ref: str
    referenced_workflow_sha: str
    round_number: int
    override_event_id: int | None
    model_route: tuple[str, ...]
    effort: str
    call_unit: str
    call_count: int
    estimated_input_tokens: int
    elapsed_seconds: int
    status: str
    outcome: Outcome | None
    stop_reason: str
    remaining_finding_ids: tuple[str, ...]
    route: InvocationRoute

    def to_dict(self) -> dict[str, object]:
        return {
            "call_count": self.call_count,
            "call_unit": self.call_unit,
            "effort": self.effort,
            "elapsed_seconds": self.elapsed_seconds,
            "full_diff_sha256": self.full_diff_sha256,
            "head_sha": self.head_sha,
            "caller_workflow_path": self.caller_workflow_path,
            "caller_event": self.caller_event,
            "referenced_workflow_path": self.referenced_workflow_path,
            "referenced_workflow_ref": self.referenced_workflow_ref,
            "referenced_workflow_sha": self.referenced_workflow_sha,
            "model_route": list(self.model_route),
            "outcome": self.outcome,
            "override_event_id": self.override_event_id,
            "remaining_finding_ids": list(self.remaining_finding_ids),
            "route": self.route.to_dict(),
            "round_number": self.round_number,
            "run_attempt": self.run_attempt,
            "run_id": self.run_id,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "estimated_input_tokens": self.estimated_input_tokens,
        }

    @classmethod
    def from_dict(cls, value: object, *, schema: int) -> "Invocation":
        keys = {
            "run_id", "run_attempt", "head_sha", "full_diff_sha256",
            "caller_workflow_path", "caller_event", "referenced_workflow_path",
            "referenced_workflow_ref", "referenced_workflow_sha", "round_number",
            "override_event_id", "model_route", "effort", "call_unit", "call_count",
            "estimated_input_tokens", "elapsed_seconds", "status", "outcome", "stop_reason",
            "remaining_finding_ids",
        }
        if schema == 2:
            keys.add("route")
        value = _exact_keys(value, keys, "invocation")
        route = value["model_route"]
        findings = value["remaining_finding_ids"]
        if not isinstance(route, list) or not route or not all(isinstance(item, str) and item for item in route):
            raise BudgetStateError("model_route_invalid")
        if not isinstance(findings, list) or len(findings) > 8 or len(findings) != len(set(findings)):
            raise BudgetStateError("remaining_finding_ids_invalid")
        if not all(isinstance(item, str) and _FINDING.fullmatch(item) for item in findings):
            raise BudgetStateError("remaining_finding_ids_invalid")
        override = value["override_event_id"]
        if override is not None:
            override = _integer(override, "override_event_id", positive=True)
        status = _string(value["status"], "status")
        outcome = value["outcome"]
        if status not in {"claimed", "finalized"} or (status == "claimed") != (outcome is None):
            raise BudgetStateError("status_invalid")
        if status == "claimed" and (value["call_count"] != 0 or value["elapsed_seconds"] != 0 or value["stop_reason"] != "claimed"):
            raise BudgetStateError("status_invalid")
        if outcome is not None and (not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise BudgetStateError("outcome_invalid")
        return cls(
            run_id=_integer(value["run_id"], "run_id", positive=True),
            run_attempt=_integer(value["run_attempt"], "run_attempt", positive=True),
            head_sha=_hash(value["head_sha"], _HEAD, "head_sha"),
            full_diff_sha256=_hash(value["full_diff_sha256"], _HASH, "full_diff_sha256"),
            caller_workflow_path=_string(
                value["caller_workflow_path"], "caller_workflow_path",
            ),
            caller_event=_string(value["caller_event"], "caller_event"),
            referenced_workflow_path=_string(
                value["referenced_workflow_path"], "referenced_workflow_path",
            ),
            referenced_workflow_ref=_string(
                value["referenced_workflow_ref"], "referenced_workflow_ref",
            ),
            referenced_workflow_sha=_hash(
                value["referenced_workflow_sha"], _HEAD, "referenced_workflow_sha",
            ),
            round_number=_integer(value["round_number"], "round_number", positive=True),
            override_event_id=override, model_route=tuple(route), effort=_string(value["effort"], "effort"),
            call_unit=_string(value["call_unit"], "call_unit"),
            call_count=_integer(value["call_count"], "call_count", minimum=0),
            estimated_input_tokens=_integer(value["estimated_input_tokens"], "estimated_input_tokens", minimum=0),
            elapsed_seconds=_integer(value["elapsed_seconds"], "elapsed_seconds", minimum=0),
            status=status, outcome=outcome, stop_reason=_string(value["stop_reason"], "stop_reason"),
            remaining_finding_ids=tuple(findings),
            route=decode_invocation_route(
                value.get("route"), schema=schema,
                caller_event=_string(value["caller_event"], "caller_event"),
            ),
        )


@dataclass(frozen=True)
class DecisionRecord:
    decision: str | None = None
    stop_reason: str | None = None
    run_id: int | None = None
    run_attempt: int | None = None

    def to_dict(self) -> dict[str, object]:
        if self.decision is None:
            return {}
        return {"decision": self.decision, "run_attempt": self.run_attempt, "run_id": self.run_id, "stop_reason": self.stop_reason}

    @classmethod
    def from_dict(cls, value: object) -> "DecisionRecord":
        if value == {}:
            return cls()
        value = _exact_keys(value, {"decision", "stop_reason", "run_id", "run_attempt"}, "last_decision")
        decision = _string(value["decision"], "decision")
        if decision not in {"claimed", "finalized", "state_invalid", "diff_unavailable", "authenticated_reuse", "duplicate_head", "duplicate_effective_diff", "input_budget_exhausted", "round_budget_exhausted", "total_usage_budget_exhausted"}:
            raise BudgetStateError("decision_invalid")
        return cls(decision, _string(value["stop_reason"], "stop_reason"),
                   _integer(value["run_id"], "run_id", positive=True), _integer(value["run_attempt"], "run_attempt", positive=True))


@dataclass(frozen=True)
class Handoff:
    repository: str | None = None
    pr: int | None = None
    reviewer: Reviewer | None = None
    current_head_sha: str | None = None
    current_full_diff_sha256: str | None = None
    current_run_id: int | None = None
    current_run_attempt: int | None = None
    automatic_rounds: int | None = None
    override_rounds: int | None = None
    round_usage: tuple[tuple[int, int, int, int], ...] = ()
    decision: str | None = None
    outcome: Outcome | None = None
    stop_reason: str | None = None
    authenticated_review_head_sha: str | None = None
    authenticated_review_full_diff_sha256: str | None = None
    remaining_finding_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        if self.repository is None:
            return {}
        return {
            "authenticated_review_full_diff_sha256": self.authenticated_review_full_diff_sha256,
            "authenticated_review_head_sha": self.authenticated_review_head_sha,
            "automatic_rounds": self.automatic_rounds,
            "current_full_diff_sha256": self.current_full_diff_sha256,
            "current_head_sha": self.current_head_sha,
            "current_run_attempt": self.current_run_attempt,
            "current_run_id": self.current_run_id,
            "decision": self.decision,
            "outcome": self.outcome,
            "override_rounds": self.override_rounds,
            "pr": self.pr,
            "remaining_finding_ids": list(self.remaining_finding_ids),
            "repository": self.repository,
            "reviewer": self.reviewer,
            "round_usage": [
                {
                    "call_count": call_count,
                    "elapsed_seconds": elapsed_seconds,
                    "estimated_input_tokens": estimated_input_tokens,
                    "round_number": round_number,
                }
                for round_number, call_count, estimated_input_tokens, elapsed_seconds in self.round_usage
            ],
            "stop_reason": self.stop_reason,
        }

    @classmethod
    def from_dict(cls, value: object) -> "Handoff":
        if not isinstance(value, dict):
            raise BudgetStateError("handoff_invalid")
        if not value:
            return cls()
        keys = {
            "authenticated_review_full_diff_sha256", "authenticated_review_head_sha",
            "automatic_rounds", "current_full_diff_sha256", "current_head_sha",
            "current_run_attempt", "current_run_id", "decision", "outcome",
            "override_rounds", "pr", "remaining_finding_ids", "repository", "reviewer",
            "round_usage", "stop_reason",
        }
        value = _exact_keys(value, keys, "handoff")
        reviewer = _string(value["reviewer"], "reviewer")
        if reviewer not in MARKERS:
            raise BudgetStateError("handoff_invalid")
        outcome = value["outcome"]
        if outcome is not None and (not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise BudgetStateError("handoff_invalid")
        authenticated_head = value["authenticated_review_head_sha"]
        authenticated_hash = value["authenticated_review_full_diff_sha256"]
        if (authenticated_head is None) != (authenticated_hash is None):
            raise BudgetStateError("handoff_invalid")
        if authenticated_head is not None:
            authenticated_head = _hash(authenticated_head, _HEAD, "authenticated_review_head_sha")
            authenticated_hash = _hash(authenticated_hash, _HASH, "authenticated_review_full_diff_sha256")
        findings = value["remaining_finding_ids"]
        if (not isinstance(findings, list) or len(findings) > 8 or len(findings) != len(set(findings)) or
                not all(isinstance(item, str) and _FINDING.fullmatch(item) for item in findings)):
            raise BudgetStateError("handoff_invalid")
        usage = value["round_usage"]
        if (
            not isinstance(usage, list)
            or len(usage) > MAX_ROUNDS_CEILING + MAX_OVERRIDE_ROUNDS
        ):
            raise BudgetStateError("handoff_invalid")
        parsed_usage: list[tuple[int, int, int, int]] = []
        for item in usage:
            item = _exact_keys(
                item,
                {"round_number", "call_count", "estimated_input_tokens", "elapsed_seconds"},
                "handoff_round_usage",
            )
            parsed_usage.append((
                _integer(item["round_number"], "round_number", positive=True),
                _integer(item["call_count"], "call_count", minimum=0),
                _integer(item["estimated_input_tokens"], "estimated_input_tokens", minimum=0),
                _integer(item["elapsed_seconds"], "elapsed_seconds", minimum=0),
            ))
        decision = _string(value["decision"], "decision")
        if decision not in {
            "claimed", "finalized", "state_invalid", "diff_unavailable", "authenticated_reuse",
            "duplicate_head", "duplicate_effective_diff", "input_budget_exhausted",
            "round_budget_exhausted", "total_usage_budget_exhausted",
        }:
            raise BudgetStateError("handoff_invalid")
        return cls(
            repository=_string(value["repository"], "repository"),
            pr=_integer(value["pr"], "pr", positive=True), reviewer=reviewer,
            current_head_sha=_hash(value["current_head_sha"], _HEAD, "current_head_sha"),
            current_full_diff_sha256=_hash(
                value["current_full_diff_sha256"], _HASH, "current_full_diff_sha256",
            ),
            current_run_id=_integer(value["current_run_id"], "current_run_id", positive=True),
            current_run_attempt=_integer(
                value["current_run_attempt"], "current_run_attempt", positive=True,
            ),
            automatic_rounds=_integer(value["automatic_rounds"], "automatic_rounds", minimum=0),
            override_rounds=_integer(value["override_rounds"], "override_rounds", minimum=0),
            round_usage=tuple(parsed_usage), decision=decision, outcome=outcome,
            stop_reason=_string(value["stop_reason"], "stop_reason"),
            authenticated_review_head_sha=authenticated_head,
            authenticated_review_full_diff_sha256=authenticated_hash,
            remaining_finding_ids=tuple(findings),
        )


@dataclass(frozen=True)
class LedgerState:
    repository: str
    pr: int
    reviewer: Reviewer
    budgets: BudgetPolicy
    invocations: tuple[Invocation, ...] = ()
    consumed_override_event_ids: tuple[int, ...] = ()
    last_decision: DecisionRecord = field(default_factory=DecisionRecord)
    handoff: Handoff = field(default_factory=Handoff)
    dismissed_findings: tuple[DismissedFinding, ...] = ()

    @classmethod
    def initial(cls, repository: str, pr: int, reviewer: Reviewer, *, invocations: tuple[Invocation, ...] = (),
                consumed_override_event_ids: tuple[int, ...] = ()) -> "LedgerState":
        return cls(repository, pr, reviewer, BudgetPolicy.for_reviewer(reviewer), invocations, consumed_override_event_ids)

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "budgets": self.budgets.to_dict(), "consumed_override_event_ids": list(self.consumed_override_event_ids),
            "handoff": self.handoff.to_dict(), "invocations": [item.to_dict() for item in self.invocations],
            "last_decision": self.last_decision.to_dict(), "pr": self.pr, "repository": self.repository,
            "reviewer": self.reviewer, "schema": SCHEMA,
        }
        # The key is written only when a dismissal exists, so a ledger without one keeps the
        # exact pre-v1.63 bytes and every open pull request stays valid across the upgrade.
        if self.dismissed_findings:
            payload["dismissed_findings"] = [item.to_dict() for item in self.dismissed_findings]
        return payload

    @classmethod
    def from_dict(cls, value: object) -> "LedgerState":
        keys = {"schema", "repository", "pr", "reviewer", "budgets", "invocations", "consumed_override_event_ids", "last_decision", "handoff"}
        if not isinstance(value, dict) or not keys <= set(value) <= keys | {"dismissed_findings"}:
            raise BudgetStateError("ledger_invalid")
        dismissed: list[object] = []
        if "dismissed_findings" in value:
            dismissed = value["dismissed_findings"]
            if not isinstance(dismissed, list) or not dismissed:
                raise BudgetStateError("dismissed_findings_invalid")
        schema = _integer(value["schema"], "schema", positive=True)
        if schema not in {1, SCHEMA}:
            raise BudgetStateError("schema_invalid")
        reviewer = _string(value["reviewer"], "reviewer")
        if reviewer not in MARKERS:
            raise BudgetStateError("reviewer_invalid")
        invocations = value["invocations"]
        consumed = value["consumed_override_event_ids"]
        if not isinstance(invocations, list) or not isinstance(consumed, list):
            raise BudgetStateError("ledger_invalid")
        state = cls(
            repository=_string(value["repository"], "repository"), pr=_integer(value["pr"], "pr", positive=True),
            reviewer=reviewer, budgets=BudgetPolicy.from_dict(value["budgets"]),
            invocations=tuple(Invocation.from_dict(item, schema=schema) for item in invocations),
            consumed_override_event_ids=tuple(_integer(item, "consumed_override_event_id", positive=True) for item in consumed),
            last_decision=DecisionRecord.from_dict(value["last_decision"]), handoff=Handoff.from_dict(value["handoff"]),
            dismissed_findings=tuple(DismissedFinding.from_dict(item) for item in dismissed),
        )
        _validate_state_shape(state)
        return state


@dataclass(frozen=True)
class ClaimRequest:
    repository: str
    pr: int
    reviewer: Reviewer
    run_id: int
    run_attempt: int
    head_sha: str
    full_diff_sha256: str
    estimated_input_tokens: int
    diff_mode: str
    authenticated_review: AuthenticatedReview
    override_events: tuple[OverrideEvent, ...]
    model_route: tuple[str, ...]
    effort: str
    call_unit: str
    force_review: bool = False
    dismiss_events: tuple[DismissEvent, ...] = ()
    route: InvocationRoute = field(default_factory=InvocationRoute.automatic)


@dataclass(frozen=True)
class FinalizeRequest:
    repository: str
    pr: int
    reviewer: Reviewer
    run_id: int
    run_attempt: int
    head_sha: str
    full_diff_sha256: str
    model_route: tuple[str, ...]
    effort: str
    call_count: int
    elapsed_seconds: int
    outcome: Outcome
    stop_reason: str
    authenticated_review: AuthenticatedReview
    remaining_finding_ids: tuple[str, ...]
    dismiss_events: tuple[DismissEvent, ...] = ()
    route: InvocationRoute = field(default_factory=InvocationRoute.automatic)


@dataclass(frozen=True)
class ProvenanceDiagnostic:
    check: str
    fields: tuple[str, ...]
    scope: str
    run_id: int | None
    run_attempt: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "check": self.check,
            "fields": list(self.fields),
            "run_attempt": self.run_attempt,
            "run_id": self.run_id,
            "scope": self.scope,
        }


class ProvenanceError(BudgetStateError):
    """A provenance refusal with bounded, non-payload diagnostic metadata."""

    def __init__(self, diagnostic: ProvenanceDiagnostic):
        super().__init__("provenance_mismatch")
        self.diagnostic = diagnostic


def _provenance_error(
        check: str, fields: tuple[str, ...], scope: str,
        run_id: int | None, run_attempt: int | None) -> ProvenanceError:
    def safe_identity(value: int | None) -> int | None:
        return value if (
            isinstance(value, int) and not isinstance(value, bool)
            and 1 <= value <= 9_007_199_254_740_991
        ) else None

    return ProvenanceError(ProvenanceDiagnostic(
        check=check,
        fields=fields,
        scope=scope,
        run_id=safe_identity(run_id),
        run_attempt=safe_identity(run_attempt),
    ))


def _provenance_diagnostic(exc: BaseException) -> ProvenanceDiagnostic | None:
    return exc.diagnostic if isinstance(exc, ProvenanceError) else None


@dataclass(frozen=True)
class Transition:
    state: LedgerState
    allow_invocation: bool
    decision: str
    stop_reason: str
    round_number: int | None
    invocation_key: str | None
    mutate_comment: bool
    provenance_diagnostic: ProvenanceDiagnostic | None = None


def effective_budgets(state: LedgerState) -> BudgetPolicy:
    """Take the higher of the recorded and configured round budgets.

    Raising the variable therefore reaches pull requests that are already open, and
    lowering it never invalidates a ledger that already spent more rounds.
    """

    return replace(
        state.budgets,
        max_rounds=max(state.budgets.max_rounds, configured_max_rounds()),
        max_override_rounds=max(
            state.budgets.max_override_rounds,
            MAX_OVERRIDE_ROUNDS,
        ),
    )


def _failed_invocation(item: Invocation) -> bool:
    return item.status == "finalized" and item.outcome in {
        "provider_failure", "checkpoint_failure", "wall_time_exhausted",
    }


def _validate_state_shape(state: LedgerState) -> None:
    if state.reviewer not in MARKERS or not isinstance(state.repository, str) or not state.repository:
        raise BudgetStateError("identity_invalid")
    _integer(state.pr, "pr", positive=True)
    BudgetPolicy.from_dict(state.budgets.to_dict())
    budgets = effective_budgets(state)
    variable_budgets = {"max_rounds", "max_override_rounds"}
    recorded = {
        key: value
        for key, value in state.budgets.to_dict().items()
        if key not in variable_budgets
    }
    expected = {
        key: value
        for key, value in BudgetPolicy.for_reviewer(state.reviewer).to_dict().items()
        if key not in variable_budgets
    }
    if (
        recorded != expected
        or not 1 <= state.budgets.max_rounds <= MAX_ROUNDS_CEILING
        or not 1 <= state.budgets.max_override_rounds <= MAX_OVERRIDE_ROUNDS
    ):
        raise BudgetStateError("budgets_invalid")
    if len(state.invocations) > budgets.max_rounds + budgets.max_override_rounds or len(state.consumed_override_event_ids) != len(set(state.consumed_override_event_ids)):
        raise BudgetStateError("ledger_invalid")
    if any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in state.consumed_override_event_ids):
        raise BudgetStateError("consumed_override_event_ids_invalid")
    for item in state.invocations:
        Invocation.from_dict(item.to_dict(), schema=SCHEMA)
        _validate_stored_provenance_identity(item, state.reviewer)
        call_failure = (
            item.status == "finalized" and item.outcome == "checkpoint_failure" and
            item.stop_reason == "call_budget_exhausted"
        )
        wall_failure = (
            item.status == "finalized" and item.outcome == "wall_time_exhausted" and
            item.stop_reason == "wall_time_exhausted"
        )
        if item.call_count > state.budgets.max_calls_per_round and not call_failure:
            raise BudgetStateError("call_budget_exhausted")
        call_first_dual_failure = call_failure and item.call_count > state.budgets.max_calls_per_round
        if (item.elapsed_seconds > state.budgets.max_wall_seconds_per_round and
                not (wall_failure or call_first_dual_failure)):
            raise BudgetStateError("wall_time_exhausted")
    run_keys = {(item.run_id, item.run_attempt) for item in state.invocations}
    if len(run_keys) != len(state.invocations):
        raise BudgetStateError("duplicate_run_identity")
    automatic = [item for item in state.invocations if item.override_event_id is None]
    overrides = [item for item in state.invocations if item.override_event_id is not None]
    if state.reviewer == "opencode" and overrides:
        raise BudgetStateError("override_invalid")
    for attribute, reason in (
        ("head_sha", "duplicate_head"),
        ("full_diff_sha256", "duplicate_effective_diff"),
    ):
        blocked = set()
        for item in state.invocations:
            value = getattr(item, attribute)
            if value in blocked and (
                item.override_event_id is None or item.caller_event != "workflow_dispatch"
            ):
                raise BudgetStateError(reason)
            if attribute == "head_sha" or not _failed_invocation(item):
                blocked.add(value)
    if len(automatic) > budgets.max_rounds or len(overrides) > budgets.max_override_rounds:
        raise BudgetStateError("rounds_invalid")
    if [item.round_number for item in automatic] != list(range(1, len(automatic) + 1)):
        raise BudgetStateError("rounds_invalid")
    if overrides:
        first_override = overrides[0]
        expected_automatic_rounds = (
            range(0, budgets.max_rounds + 1)
            if first_override.caller_event == "workflow_dispatch"
            else range(state.budgets.max_rounds, budgets.max_rounds + 1)
        )
        if (
            len(automatic) not in expected_automatic_rounds
            or tuple(state.invocations) != tuple(automatic + overrides)
            or [item.round_number for item in overrides]
            != list(range(len(automatic) + 1, len(state.invocations) + 1))
            or tuple(item.override_event_id for item in overrides)
            != state.consumed_override_event_ids
        ):
            raise BudgetStateError("override_invalid")
    if len(state.consumed_override_event_ids) != len(overrides):
        raise BudgetStateError("override_invalid")
    if any(
        current <= previous
        for previous, current in zip(
            state.consumed_override_event_ids,
            state.consumed_override_event_ids[1:],
        )
    ):
        raise BudgetStateError("override_invalid")
    _validate_dismissed_findings(state.dismissed_findings)
    DecisionRecord.from_dict(state.last_decision.to_dict())
    handoff = Handoff.from_dict(state.handoff.to_dict())
    if handoff.repository is not None:
        expected_usage = tuple(
            (item.round_number, item.call_count, item.estimated_input_tokens, item.elapsed_seconds)
            for item in state.invocations
        )
        matching_inputs = [
            item for item in state.invocations
            if (item.head_sha == handoff.current_head_sha or
                item.full_diff_sha256 == handoff.current_full_diff_sha256)
        ]
        exact_inputs = [
            item for item in state.invocations
            if (item.run_id, item.run_attempt, item.head_sha, item.full_diff_sha256) == (
                handoff.current_run_id, handoff.current_run_attempt,
                handoff.current_head_sha, handoff.current_full_diff_sha256,
            )
        ]
        if handoff.decision in {"claimed", "finalized"} and len(exact_inputs) != 1:
            raise BudgetStateError("handoff_mismatch")
        outcome_inputs = exact_inputs if exact_inputs else matching_inputs
        expected_outcome = outcome_inputs[-1].outcome if outcome_inputs else None
        if (
            (handoff.repository, handoff.pr, handoff.reviewer) !=
            (state.repository, state.pr, state.reviewer) or
            handoff.automatic_rounds != len(automatic) or
            handoff.override_rounds != len(overrides) or
            handoff.round_usage != expected_usage or
            handoff.decision != state.last_decision.decision or
            handoff.stop_reason != state.last_decision.stop_reason or
            handoff.current_run_id != state.last_decision.run_id or
            handoff.current_run_attempt != state.last_decision.run_attempt or
            handoff.outcome != expected_outcome
        ):
            raise BudgetStateError("handoff_mismatch")
        if set(handoff.remaining_finding_ids) & _dismissed_ids(state):
            raise BudgetStateError("handoff_mismatch")


def _dismissed_ids(state: LedgerState) -> frozenset[str]:
    return frozenset(item.finding_id for item in state.dismissed_findings)


def _validate_dismissed_findings(entries: object) -> None:
    if (not isinstance(entries, tuple) or len(entries) > MAX_DISMISSED_FINDINGS or
            not all(isinstance(item, DismissedFinding) for item in entries)):
        raise BudgetStateError("dismissed_findings_invalid")
    for item in entries:
        DismissedFinding.from_dict(item.to_dict())
    finding_ids = [item.finding_id for item in entries]
    comment_ids = [item.comment_id for item in entries]
    if finding_ids != sorted(set(finding_ids)) or len(comment_ids) != len(set(comment_ids)):
        raise BudgetStateError("dismissed_findings_invalid")


def _validate_dismiss_events(events: object) -> None:
    if not isinstance(events, tuple):
        raise BudgetStateError("dismiss_events_invalid")
    for event in events:
        if (not isinstance(event, DismissEvent) or isinstance(event.event_id, bool) or
                not isinstance(event.event_id, int) or event.event_id <= 0 or
                not isinstance(event.finding_id, str) or _FINDING.fullmatch(event.finding_id) is None or
                (event.actor_permission is not None and not isinstance(event.actor_permission, str))):
            raise BudgetStateError("dismiss_events_invalid")


def choose_dismissals(
        state: LedgerState, events: Sequence[DismissEvent]) -> tuple[DismissedFinding, ...]:
    """Bind each dismissed finding to the earliest authorizing comment, bounded and sorted."""
    _validate_dismiss_events(tuple(events))
    earliest: dict[str, int] = {}
    for event in events:
        if event.actor_permission not in _DISMISS_PERMISSIONS:
            continue
        if event.finding_id not in earliest or event.event_id < earliest[event.finding_id]:
            earliest[event.finding_id] = event.event_id
    chosen = tuple(DismissedFinding(finding_id, earliest[finding_id]) for finding_id in sorted(earliest))
    _validate_dismissed_findings(chosen)
    return chosen


def _apply_dismissals(state: LedgerState, events: Sequence[DismissEvent]) -> LedgerState:
    """Replace the recorded snapshot: a deleted dismissal comment revokes its dismissal.

    The recorded handoff drops the newly dismissed IDs at the same time, so a refusal that
    keeps this state without rebuilding the handoff still satisfies the ledger invariant.
    """
    updated = replace(state, dismissed_findings=choose_dismissals(state, events))
    if updated.handoff.repository is None:
        return updated
    return replace(updated, handoff=replace(
        updated.handoff,
        remaining_finding_ids=_without_dismissed(updated, updated.handoff.remaining_finding_ids),
    ))


def serialize_ledger(state: LedgerState) -> str:
    _validate_state_shape(state)
    return json.dumps(state.to_dict(), ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def parse_ledger(body: str | None, *, repository: str, pr: int, reviewer: Reviewer) -> LedgerState | None:
    if body is None:
        return None
    if reviewer not in MARKERS or not body.startswith(f"{MARKERS[reviewer]}\n{STATE_PREFIX}"):
        raise BudgetStateError("ledger_marker_invalid")
    start = len(MARKERS[reviewer]) + 1 + len(STATE_PREFIX)
    end = body.find(STATE_SUFFIX, start)
    if end < 0 or "\n" in body[start:end]:
        raise BudgetStateError("ledger_marker_invalid")
    payload = body[start:end]
    try:
        raw = json.loads(payload)
        state = LedgerState.from_dict(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise BudgetStateError("ledger_json_invalid") from exc
    if payload != json.dumps(
        raw, ensure_ascii=True, separators=(",", ":"), sort_keys=True,
    ):
        raise BudgetStateError("ledger_json_noncanonical")
    if state.repository != repository or state.pr != pr or state.reviewer != reviewer:
        raise BudgetStateError("ledger_identity_mismatch")
    return state


def estimate_input_tokens(paths: Sequence[Path]) -> int:
    total = 0
    for path in paths:
        stat_result = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(stat_result.st_mode):
            raise BudgetStateError("input_not_regular")
        total += stat_result.st_size
    return math.ceil(total / 4) + 20_000


def _validate_request(request: ClaimRequest) -> None:
    if request.reviewer not in MARKERS or not isinstance(request.repository, str) or not request.repository:
        raise BudgetStateError("identity_invalid")
    _integer(request.pr, "pr", positive=True)
    _integer(request.run_id, "run_id", positive=True)
    _integer(request.run_attempt, "run_attempt", positive=True)
    _integer(request.estimated_input_tokens, "estimated_input_tokens", minimum=0)
    _hash(request.head_sha, _HEAD, "head_sha")
    _hash(request.full_diff_sha256, _HASH, "full_diff_sha256")
    if request.diff_mode not in {"changed", "unchanged"}:
        raise BudgetStateError("diff_mode_invalid")
    if not isinstance(request.force_review, bool):
        raise BudgetStateError("force_review_invalid")
    if request.force_review and request.diff_mode != "changed":
        raise BudgetStateError("force_review_diff_invalid")
    if not isinstance(request.route, InvocationRoute):
        raise BudgetStateError("invocation_route_invalid")
    InvocationRoute.from_dict(request.route.to_dict())
    if (
        request.route.kind == "default_branch_rollout_fallback"
        and (request.reviewer != "claude" or request.force_review)
    ):
        raise BudgetStateError("invocation_route_invalid")
    if request.route.kind == "authorized_override" and not request.force_review:
        raise BudgetStateError("invocation_route_invalid")
    if request.route.kind == "automatic" and request.force_review:
        raise BudgetStateError("invocation_route_invalid")
    if not isinstance(request.authenticated_review, AuthenticatedReview):
        raise BudgetStateError("authenticated_review_invalid")
    review = request.authenticated_review
    if not isinstance(review.success, bool):
        raise BudgetStateError("authenticated_review_invalid")
    if review.success:
        if review.head_sha is None or review.full_diff_sha256 is None:
            raise BudgetStateError("authenticated_review_invalid")
        _hash(review.head_sha, _HEAD, "authenticated_head_sha")
        _hash(review.full_diff_sha256, _HASH, "authenticated_full_diff_sha256")
    elif review.head_sha is not None or review.full_diff_sha256 is not None:
        raise BudgetStateError("authenticated_review_invalid")
    if (len(review.remaining_finding_ids) > 8 or len(review.remaining_finding_ids) != len(set(review.remaining_finding_ids)) or
            not all(isinstance(item, str) and _FINDING.fullmatch(item) for item in review.remaining_finding_ids)):
        raise BudgetStateError("authenticated_review_invalid")
    if not isinstance(request.override_events, tuple):
        raise BudgetStateError("override_events_invalid")
    for event in request.override_events:
        if (not isinstance(event, OverrideEvent) or isinstance(event.event_id, bool) or not isinstance(event.event_id, int) or event.event_id <= 0 or
                not isinstance(event.event, str) or (event.label is not None and not isinstance(event.label, str)) or
                (event.actor_permission is not None and not isinstance(event.actor_permission, str))):
            raise BudgetStateError("override_events_invalid")
    _validate_dismiss_events(request.dismiss_events)
    if not isinstance(request.model_route, tuple) or not request.model_route or not all(isinstance(item, str) and item for item in request.model_route):
        raise BudgetStateError("model_route_invalid")
    _string(request.effort, "effort")
    _string(request.call_unit, "call_unit")


def _expected_referenced_workflow_path(reviewer: Reviewer, sha: str) -> str:
    return f"{CENTRAL_REPOSITORY}/{WORKFLOWS[reviewer]}@{sha}"


def _validate_provenance_identity(
        provenance: RunProvenance, reviewer: Reviewer, *, scope: str) -> None:
    identity = (scope, provenance.run_id, provenance.run_attempt)
    if provenance.caller_event not in {"pull_request", "workflow_dispatch", "issue_comment"}:
        raise _provenance_error("caller_event", ("caller_event",), *identity)
    if (
        not isinstance(provenance.caller_workflow_path, str)
        or _CALLER_WORKFLOW.fullmatch(provenance.caller_workflow_path) is None
        or ".." in Path(provenance.caller_workflow_path).parts
    ):
        raise _provenance_error(
            "caller_workflow_path", ("caller_workflow_path",), *identity,
        )
    if (
        not isinstance(provenance.referenced_workflow_ref, str)
        or _WORKFLOW_REF.fullmatch(provenance.referenced_workflow_ref) is None
    ):
        raise _provenance_error(
            "referenced_workflow_ref", ("referenced_workflow_ref",), *identity,
        )
    if (
        not isinstance(provenance.referenced_workflow_sha, str)
        or _HEAD.fullmatch(provenance.referenced_workflow_sha) is None
    ):
        raise _provenance_error(
            "referenced_workflow_sha", ("referenced_workflow_sha",), *identity,
        )
    if provenance.referenced_workflow_path != _expected_referenced_workflow_path(
            reviewer, provenance.referenced_workflow_sha):
        raise _provenance_error(
            "referenced_workflow_path", ("referenced_workflow_path",), *identity,
        )


def expected_caller_event(request: ClaimRequest | FinalizeRequest) -> str:
    return {
        "automatic": "pull_request",
        "authorized_override": "workflow_dispatch",
        "default_branch_rollout_fallback": "issue_comment",
    }[request.route.kind]


def provenance_head(
        provenance: RunProvenance, request: ClaimRequest | FinalizeRequest) -> str:
    if request.route.kind == "default_branch_rollout_fallback":
        if request.reviewer != "claude" or (
                isinstance(request, ClaimRequest) and request.force_review):
            raise BudgetStateError("invocation_route_invalid")
        return request.head_sha
    return provenance.head_sha


def _validate_route_provenance(
        route: InvocationRoute, provenance: RunProvenance, reviewer: Reviewer, *, scope: str) -> None:
    identity = (scope, provenance.run_id, provenance.run_attempt)
    if route.kind == "default_branch_rollout_fallback":
        if (
            reviewer != "claude"
            or provenance.caller_event != "issue_comment"
            or provenance.caller_workflow_path != ".github/workflows/claude.yml"
        ):
            raise _provenance_error(
                "route_binding", ("reviewer", "caller_event", "caller_workflow_path"),
                *identity,
            )
    elif provenance.caller_event != {
        "automatic": "pull_request",
        "authorized_override": "workflow_dispatch",
    }[route.kind]:
        raise _provenance_error("route_binding", ("caller_event",), *identity)


def _validate_stored_provenance_identity(
        invocation: Invocation, reviewer: Reviewer) -> None:
    provenance = RunProvenance(
            repository="stored/stored",
            pr=1,
            head_sha=invocation.head_sha,
            caller_workflow_path=invocation.caller_workflow_path,
            caller_event=invocation.caller_event,
            referenced_workflow_path=invocation.referenced_workflow_path,
            referenced_workflow_ref=invocation.referenced_workflow_ref,
            referenced_workflow_sha=invocation.referenced_workflow_sha,
            run_id=invocation.run_id,
            run_attempt=invocation.run_attempt,
            status=invocation.status,
            conclusion=invocation.outcome,
        )
    _validate_provenance_identity(provenance, reviewer, scope="stored")
    _validate_route_provenance(invocation.route, provenance, reviewer, scope="stored")


def _validate_one_provenance(
        provenance: RunProvenance, state: LedgerState,
        request: ClaimRequest | FinalizeRequest, *, current: bool,
        invocation: Invocation | None) -> None:
    scope = "current" if current else "historical"
    _validate_provenance_identity(provenance, state.reviewer, scope=scope)
    expected_head = request.head_sha if invocation is None else invocation.head_sha
    expected_run_id = request.run_id if invocation is None else invocation.run_id
    expected_run_attempt = (
        request.run_attempt if invocation is None else invocation.run_attempt
    )
    expected_event = invocation.caller_event if invocation is not None else expected_caller_event(request)
    route = invocation.route if invocation is not None else request.route
    _validate_route_provenance(route, provenance, state.reviewer, scope=scope)
    observed_head = provenance.head_sha if invocation is not None else provenance_head(provenance, request)
    expected_identity = {
        "repository": state.repository,
        "pr": state.pr,
        "head_sha": expected_head,
        "caller_event": expected_event,
        "run_id": expected_run_id,
        "run_attempt": expected_run_attempt,
    }
    observed_identity = {
        "repository": provenance.repository,
        "pr": provenance.pr,
        "head_sha": observed_head,
        "caller_event": provenance.caller_event,
        "run_id": provenance.run_id,
        "run_attempt": provenance.run_attempt,
    }
    mismatched = tuple(
        field for field, expected in expected_identity.items()
        if observed_identity[field] != expected
    )
    if mismatched:
        raise _provenance_error(
            "run_identity", mismatched, scope, expected_run_id, expected_run_attempt,
        )
    if (
        (not current and provenance.status != "completed")
        or (current and provenance.status not in {"in_progress", "completed"})
    ):
        raise _provenance_error(
            "run_status", ("status",), scope, expected_run_id, expected_run_attempt,
        )
    if invocation is not None:
        stored_fields = {
            "caller_workflow_path": invocation.caller_workflow_path,
            "caller_event": invocation.caller_event,
            "referenced_workflow_path": invocation.referenced_workflow_path,
            "referenced_workflow_ref": invocation.referenced_workflow_ref,
            "referenced_workflow_sha": invocation.referenced_workflow_sha,
        }
        stored_mismatched = tuple(
            field for field, expected in stored_fields.items()
            if getattr(provenance, field) != expected
        )
        if stored_mismatched:
            raise _provenance_error(
                "stored_binding", stored_mismatched, scope,
                expected_run_id, expected_run_attempt,
            )


def _validate_provenance(
        state: LedgerState, request: ClaimRequest | FinalizeRequest,
        provenances: Mapping[tuple[int, int], RunProvenance]) -> None:
    for item in state.invocations:
        provenance = provenances.get((item.run_id, item.run_attempt))
        if not isinstance(provenance, RunProvenance):
            scope = (
                "current"
                if (item.run_id, item.run_attempt) == (request.run_id, request.run_attempt)
                else "historical"
            )
            raise _provenance_error(
                "run_missing", ("provenance",), scope, item.run_id, item.run_attempt,
            )
        current = (item.run_id, item.run_attempt) == (request.run_id, request.run_attempt)
        _validate_one_provenance(
            provenance, state, request, current=current, invocation=item,
        )
    current_key = (request.run_id, request.run_attempt)
    if not any(
        (item.run_id, item.run_attempt) == current_key for item in state.invocations
    ):
        provenance = provenances.get(current_key)
        if not isinstance(provenance, RunProvenance):
            raise _provenance_error(
                "run_missing", ("provenance",), "current",
                request.run_id, request.run_attempt,
            )
        _validate_one_provenance(
            provenance, state, request, current=True, invocation=None,
        )


def validate_or_initialize(state: LedgerState | None, request: ClaimRequest,
                           provenances: Mapping[tuple[int, int], RunProvenance]) -> LedgerState:
    _validate_request(request)
    validated = LedgerState.initial(request.repository, request.pr, request.reviewer) if state is None else state
    _validate_state_shape(validated)
    if (validated.repository, validated.pr, validated.reviewer) != (request.repository, request.pr, request.reviewer):
        raise BudgetStateError("identity_mismatch")
    _validate_provenance(validated, request, provenances)
    return validated


def automatic_rounds(state: LedgerState) -> int:
    return sum(item.override_event_id is None for item in state.invocations)


def estimated_total(state: LedgerState) -> int:
    return sum(item.estimated_input_tokens for item in state.invocations)


def _handoff_outcome(state: LedgerState, request: ClaimRequest | FinalizeRequest) -> Outcome | None:
    for item in reversed(state.invocations):
        if item.head_sha == request.head_sha or item.full_diff_sha256 == request.full_diff_sha256:
            return item.outcome
    return None


def _build_handoff(
        state: LedgerState, request: ClaimRequest | FinalizeRequest, *, outcome: Outcome | None = None,
        remaining_finding_ids: tuple[str, ...] | None = None) -> Handoff:
    prior = state.handoff
    review = request.authenticated_review
    if outcome in {"success", "quality_filtered"}:
        authenticated_head = request.head_sha
        authenticated_hash = request.full_diff_sha256
    elif review.success:
        authenticated_head = review.head_sha
        authenticated_hash = review.full_diff_sha256
    else:
        authenticated_head = prior.authenticated_review_head_sha
        authenticated_hash = prior.authenticated_review_full_diff_sha256
    if remaining_finding_ids is None:
        if review.success:
            remaining_finding_ids = review.remaining_finding_ids
        else:
            remaining_finding_ids = prior.remaining_finding_ids
    remaining_finding_ids = _without_dismissed(state, remaining_finding_ids)
    return Handoff(
        repository=state.repository, pr=state.pr, reviewer=state.reviewer,
        current_head_sha=request.head_sha, current_full_diff_sha256=request.full_diff_sha256,
        current_run_id=request.run_id, current_run_attempt=request.run_attempt,
        automatic_rounds=automatic_rounds(state),
        override_rounds=sum(item.override_event_id is not None for item in state.invocations),
        round_usage=tuple(
            (item.round_number, item.call_count, item.estimated_input_tokens, item.elapsed_seconds)
            for item in state.invocations
        ),
        decision=state.last_decision.decision, outcome=outcome, stop_reason=state.last_decision.stop_reason,
        authenticated_review_head_sha=authenticated_head,
        authenticated_review_full_diff_sha256=authenticated_hash,
        remaining_finding_ids=remaining_finding_ids,
    )


def _without_dismissed(state: LedgerState, finding_ids: Sequence[str]) -> tuple[str, ...]:
    dismissed = _dismissed_ids(state)
    return tuple(item for item in finding_ids if item not in dismissed)


def choose_override(state: LedgerState, events: Sequence[OverrideEvent]) -> OverrideEvent | None:
    # The OpenCode canonicalizer only accepts pull_request provenance, so a dispatch
    # round can never publish. Refusing here keeps the override unspent instead of
    # consuming it for a verdict that is then thrown away.
    if state.reviewer == "opencode":
        return None
    if (
        sum(item.override_event_id is not None for item in state.invocations)
        >= effective_budgets(state).max_override_rounds
    ):
        return None
    newest_consumed = max(state.consumed_override_event_ids, default=0)
    eligible: list[OverrideEvent] = []
    for event in events:
        if (isinstance(event, OverrideEvent) and isinstance(event.event_id, int) and not isinstance(event.event_id, bool) and
                event.event_id > 0 and event.event == "labeled" and event.label == "review-budget-override" and
                event.actor_permission in {"admin", "maintain", "write"} and
                event.event_id > newest_consumed):
            eligible.append(event)
    return max(eligible, key=lambda item: item.event_id, default=None)


def _decision_state(state: LedgerState, request: ClaimRequest, decision: str, stop_reason: str) -> LedgerState:
    updated = replace(state, last_decision=DecisionRecord(decision, stop_reason, request.run_id, request.run_attempt))
    return replace(updated, handoff=_build_handoff(updated, request, outcome=_handoff_outcome(updated, request)))


def refuse(state: LedgerState, request: ClaimRequest, decision: str) -> Transition:
    updated = _decision_state(state, request, decision, decision)
    return Transition(updated, False, decision, decision, None, None, True)


def append_claim(
        state: LedgerState, request: ClaimRequest, override: OverrideEvent | None,
        provenance: RunProvenance) -> Transition:
    round_number = len(state.invocations) + 1
    item = Invocation(
        run_id=request.run_id, run_attempt=request.run_attempt, head_sha=request.head_sha,
        full_diff_sha256=request.full_diff_sha256,
        caller_workflow_path=provenance.caller_workflow_path,
        caller_event=provenance.caller_event,
        referenced_workflow_path=provenance.referenced_workflow_path,
        referenced_workflow_ref=provenance.referenced_workflow_ref,
        referenced_workflow_sha=provenance.referenced_workflow_sha,
        round_number=round_number,
        override_event_id=None if override is None else override.event_id, model_route=request.model_route,
        effort=request.effort, call_unit=request.call_unit, call_count=0,
        estimated_input_tokens=request.estimated_input_tokens, elapsed_seconds=0, status="claimed",
        outcome=None, stop_reason="claimed", remaining_finding_ids=(), route=request.route,
    )
    consumed = state.consumed_override_event_ids if override is None else state.consumed_override_event_ids + (override.event_id,)
    updated = replace(state, invocations=state.invocations + (item,), consumed_override_event_ids=consumed)
    updated = _decision_state(updated, request, "claimed", "claimed")
    return Transition(updated, True, "claimed", "claimed", round_number, f"{request.run_id}:{request.run_attempt}", True)


def _invalid_transition(
        state: LedgerState | None, request: ClaimRequest | FinalizeRequest, reason: str,
        provenance_diagnostic: ProvenanceDiagnostic | None = None) -> Transition:
    if state is None:
        try:
            state = LedgerState.initial(request.repository, request.pr, request.reviewer)
        except (AttributeError, BudgetStateError):
            state = LedgerState.initial("invalid/invalid", 1, "claude")
    return Transition(
        state, False, "state_invalid", reason, None, None, False,
        provenance_diagnostic,
    )


def _finalization_refusal(
        state: LedgerState, request: FinalizeRequest, reason: str,
        provenance_diagnostic: ProvenanceDiagnostic | None = None) -> Transition:
    updated = replace(
        state,
        last_decision=DecisionRecord("state_invalid", reason, request.run_id, request.run_attempt),
    )
    updated = replace(
        updated,
        handoff=_build_handoff(updated, request, outcome=_handoff_outcome(updated, request)),
    )
    _validate_state_shape(updated)
    return Transition(
        updated, False, "state_invalid", reason, None, None, False,
        provenance_diagnostic,
    )


def claim(state: LedgerState | None, request: ClaimRequest,
          provenances: Mapping[tuple[int, int], RunProvenance]) -> Transition:
    try:
        validated = validate_or_initialize(state, request, provenances)
        validated = _apply_dismissals(validated, request.dismiss_events)
    except BudgetStateError as exc:
        return _invalid_transition(
            state, request, str(exc), _provenance_diagnostic(exc),
        )
    same_run = [item for item in validated.invocations if (item.run_id, item.run_attempt) == (request.run_id, request.run_attempt)]
    if same_run and any((item.head_sha, item.full_diff_sha256) != (request.head_sha, request.full_diff_sha256) for item in same_run):
        return _invalid_transition(validated, request, "duplicate_run_identity")
    if request.diff_mode == "unchanged":
        if not request.authenticated_review.covers_hash(request.full_diff_sha256):
            return _invalid_transition(validated, request, "unchanged_without_authenticated_review")
        return refuse(validated, request, "authenticated_reuse")
    if not request.force_review and any(
        item.head_sha == request.head_sha for item in validated.invocations
    ):
        if (
            request.authenticated_review.head_sha == request.head_sha
            and request.authenticated_review.covers_hash(request.full_diff_sha256)
        ):
            return refuse(validated, request, "authenticated_reuse")
        return refuse(validated, request, "duplicate_head")
    if not request.force_review and any(
        item.full_diff_sha256 == request.full_diff_sha256
        and (
            not _failed_invocation(item)
            or request.authenticated_review.covers_hash(request.full_diff_sha256)
            or validated.handoff.authenticated_review_full_diff_sha256 == request.full_diff_sha256
        )
        for item in validated.invocations
    ):
        return refuse(validated, request, "duplicate_effective_diff")
    override_count = sum(
        item.override_event_id is not None for item in validated.invocations
    )
    override = None
    needs_override = (
        override_count > 0
        or request.force_review
        or automatic_rounds(validated) >= effective_budgets(validated).max_rounds
    )
    if needs_override:
        if not request.force_review:
            return refuse(validated, request, "round_budget_exhausted")
        override = choose_override(validated, request.override_events)
        if override is None:
            return refuse(validated, request, "round_budget_exhausted")
    return append_claim(
        validated, request, override,
        provenances[(request.run_id, request.run_attempt)],
    )


def _validate_finalize_request(request: FinalizeRequest) -> None:
    if request.reviewer not in MARKERS or not isinstance(request.repository, str) or not request.repository:
        raise BudgetStateError("identity_invalid")
    _integer(request.pr, "pr", positive=True)
    _integer(request.run_id, "run_id", positive=True)
    _integer(request.run_attempt, "run_attempt", positive=True)
    _hash(request.head_sha, _HEAD, "head_sha")
    _hash(request.full_diff_sha256, _HASH, "full_diff_sha256")
    if not isinstance(request.route, InvocationRoute):
        raise BudgetStateError("invocation_route_invalid")
    InvocationRoute.from_dict(request.route.to_dict())
    if request.route.kind == "default_branch_rollout_fallback" and request.reviewer != "claude":
        raise BudgetStateError("invocation_route_invalid")
    _integer(request.call_count, "call_count", minimum=0)
    _integer(request.elapsed_seconds, "elapsed_seconds", minimum=0)
    if (not isinstance(request.model_route, tuple) or not request.model_route or
            not all(isinstance(item, str) and item for item in request.model_route)):
        raise BudgetStateError("model_route_invalid")
    _string(request.effort, "effort")
    if not isinstance(request.outcome, str) or request.outcome not in _OUTCOMES:
        raise BudgetStateError("outcome_invalid")
    if not isinstance(request.stop_reason, str) or not request.stop_reason:
        raise BudgetStateError("stop_reason_invalid")
    if not isinstance(request.authenticated_review, AuthenticatedReview):
        raise BudgetStateError("authenticated_review_invalid")
    review = request.authenticated_review
    if not isinstance(review.success, bool):
        raise BudgetStateError("authenticated_review_invalid")
    if review.success:
        if review.head_sha is None or review.full_diff_sha256 is None:
            raise BudgetStateError("authenticated_review_invalid")
        _hash(review.head_sha, _HEAD, "authenticated_head_sha")
        _hash(review.full_diff_sha256, _HASH, "authenticated_full_diff_sha256")
    elif review.head_sha is not None or review.full_diff_sha256 is not None:
        raise BudgetStateError("authenticated_review_invalid")
    if (len(review.remaining_finding_ids) > 8 or
            len(review.remaining_finding_ids) != len(set(review.remaining_finding_ids)) or
            not all(isinstance(item, str) and _FINDING.fullmatch(item) for item in review.remaining_finding_ids)):
        raise BudgetStateError("authenticated_review_invalid")
    findings = request.remaining_finding_ids
    if (not isinstance(findings, tuple) or len(findings) > 8 or len(findings) != len(set(findings)) or
            not all(isinstance(item, str) and _FINDING.fullmatch(item) for item in findings)):
        raise BudgetStateError("remaining_finding_ids_invalid")
    _validate_dismiss_events(request.dismiss_events)


def _finalize_remaining_ids(state: LedgerState, request: FinalizeRequest) -> tuple[str, ...]:
    if request.outcome in {"success", "quality_filtered"}:
        return request.remaining_finding_ids
    if request.remaining_finding_ids:
        return request.remaining_finding_ids
    if request.authenticated_review.success:
        return tuple(request.authenticated_review.remaining_finding_ids)
    if request.outcome == "provider_failure":
        if state.handoff.repository is not None:
            return state.handoff.remaining_finding_ids
        for item in reversed(state.invocations):
            if item.status == "finalized" and item.remaining_finding_ids:
                return item.remaining_finding_ids
    return ()


def finalize(
        state: LedgerState, request: FinalizeRequest,
        provenances: Mapping[tuple[int, int], RunProvenance]) -> Transition:
    try:
        _validate_finalize_request(request)
        _validate_state_shape(state)
    except BudgetStateError as exc:
        return _invalid_transition(state, request, str(exc))
    try:
        if (state.repository, state.pr, state.reviewer) != (
                request.repository, request.pr, request.reviewer):
            raise BudgetStateError("identity_mismatch")
        _validate_provenance(state, request, provenances)
        state = _apply_dismissals(state, request.dismiss_events)
    except BudgetStateError as exc:
        return _finalization_refusal(
            state, request, str(exc), _provenance_diagnostic(exc),
        )

    exact = [
        (index, item) for index, item in enumerate(state.invocations)
        if (item.run_id, item.run_attempt, item.head_sha, item.full_diff_sha256) == (
            request.run_id, request.run_attempt, request.head_sha, request.full_diff_sha256,
        )
    ]
    if len(exact) != 1:
        same_run = any(
            (item.run_id, item.run_attempt) == (request.run_id, request.run_attempt)
            for item in state.invocations
        )
        return _finalization_refusal(
            state, request, "finalization_identity_mismatch" if same_run else "invocation_not_claimed",
        )
    index, entry = exact[0]
    if entry.status != "claimed":
        return _finalization_refusal(state, request, "invocation_not_claimed")
    # The composite action's historical force-review callers pass the force flag only
    # while claiming. Their finalization uses the default automatic route. The exact
    # same-run ledger entry has already authenticated and consumed the override event,
    # so retain that stored route for this one legacy default instead of stranding the
    # provider call. Explicit non-default routes must still match byte-for-byte.
    final_route = entry.route if (
        entry.route.kind == "authorized_override" and request.route.kind == "automatic"
    ) else request.route
    if final_route.to_dict() != entry.route.to_dict():
        return _finalization_refusal(state, request, "invocation_route_mismatch")
    if request.model_route[0] != entry.model_route[0]:
        return _finalization_refusal(state, request, "model_route_unknown")
    outcome = request.outcome
    stop_reason = request.stop_reason
    if request.call_count > state.budgets.max_calls_per_round:
        outcome, stop_reason = "checkpoint_failure", "call_budget_exhausted"
    elif request.elapsed_seconds > state.budgets.max_wall_seconds_per_round:
        outcome, stop_reason = "wall_time_exhausted", "wall_time_exhausted"
    remaining = _without_dismissed(state, _finalize_remaining_ids(state, request))
    completed = replace(
        entry, status="finalized", outcome=outcome, stop_reason=stop_reason,
        call_count=request.call_count, elapsed_seconds=request.elapsed_seconds,
        model_route=request.model_route, effort=request.effort, remaining_finding_ids=remaining,
    )
    invocations = state.invocations[:index] + (completed,) + state.invocations[index + 1:]
    updated = replace(
        state, invocations=invocations,
        last_decision=DecisionRecord("finalized", stop_reason, request.run_id, request.run_attempt),
    )
    updated = replace(
        updated,
        handoff=_build_handoff(updated, request, outcome=outcome, remaining_finding_ids=remaining),
    )
    try:
        _validate_state_shape(updated)
    except BudgetStateError as exc:
        return _finalization_refusal(state, request, str(exc))
    return Transition(
        updated, False, "finalized", stop_reason, completed.round_number,
        f"{request.run_id}:{request.run_attempt}", True,
    )


def _expected_recovered_invocation(
        state: LedgerState, original_claim: Invocation,
        request: FinalizeRequest) -> Invocation:
    outcome = request.outcome
    stop_reason = request.stop_reason
    if request.call_count > state.budgets.max_calls_per_round:
        outcome, stop_reason = "checkpoint_failure", "call_budget_exhausted"
    elif request.elapsed_seconds > state.budgets.max_wall_seconds_per_round:
        outcome, stop_reason = "wall_time_exhausted", "wall_time_exhausted"
    # Recovery accepts only a successful authenticated publication. Findings come
    # from that original request, never from the entry/handoff being verified.
    remaining = _without_dismissed(state, request.remaining_finding_ids)
    return replace(
        original_claim,
        status="finalized",
        outcome=outcome,
        stop_reason=stop_reason,
        call_count=request.call_count,
        elapsed_seconds=request.elapsed_seconds,
        model_route=request.model_route,
        effort=request.effort,
        remaining_finding_ids=remaining,
    )


def recover_finalize(
        state: LedgerState, original_claim: Invocation, request: FinalizeRequest,
        provenances: Mapping[tuple[int, int], RunProvenance]) -> Transition:
    """Finalize one authenticated original OpenCode claim, idempotently.

    Recovery callers authenticate the evidence before reaching this pure transition.
    This function additionally proves that the supplied original claim still selects
    the latest live ledger generation and that live run provenance remains valid.
    """

    try:
        _validate_finalize_request(request)
        _validate_state_shape(state)
        if not isinstance(original_claim, Invocation):
            raise BudgetStateError("original_claim_invalid")
        Invocation.from_dict(original_claim.to_dict(), schema=SCHEMA)
        if original_claim.status != "claimed" or original_claim.remaining_finding_ids:
            raise BudgetStateError("original_claim_invalid")
    except (AttributeError, BudgetStateError) as exc:
        return _invalid_transition(state, request, str(exc))

    if state.reviewer != "opencode" or request.reviewer != "opencode":
        return _invalid_transition(state, request, "recovery_reviewer_invalid")
    if (state.repository, state.pr, state.reviewer) != (
            request.repository, request.pr, request.reviewer):
        return _invalid_transition(state, request, "identity_mismatch")
    if (request.run_id, request.run_attempt, request.head_sha, request.full_diff_sha256) != (
            original_claim.run_id, original_claim.run_attempt,
            original_claim.head_sha, original_claim.full_diff_sha256):
        return _invalid_transition(state, request, "recovery_request_mismatch")
    if request.route.to_dict() != original_claim.route.to_dict():
        return _invalid_transition(state, request, "invocation_route_mismatch")
    if (request.outcome not in {"success", "quality_filtered"}
            or not request.authenticated_review.success
            or request.authenticated_review.head_sha != request.head_sha
            or request.authenticated_review.full_diff_sha256 != request.full_diff_sha256):
        return _invalid_transition(state, request, "recovery_finalization_conflict")

    matching = [
        (index, item)
        for index, item in enumerate(state.invocations)
        if (item.run_id, item.run_attempt) == (
            original_claim.run_id, original_claim.run_attempt,
        )
    ]
    if len(matching) != 1:
        return _invalid_transition(state, request, "original_claim_mismatch")
    index, current = matching[0]
    if index != len(state.invocations) - 1:
        return _invalid_transition(state, request, "newer_invocation_exists")

    immutable_fields = (
        "run_id", "run_attempt", "head_sha", "full_diff_sha256",
        "caller_workflow_path", "caller_event", "referenced_workflow_path",
        "referenced_workflow_ref", "referenced_workflow_sha", "round_number",
        "override_event_id", "call_unit", "estimated_input_tokens",
    )
    if current.status == "claimed":
        original_matches = current == original_claim
    else:
        original_matches = all(
            getattr(current, field_name) == getattr(original_claim, field_name)
            for field_name in immutable_fields
        )
    if not original_matches:
        return _invalid_transition(state, request, "original_claim_mismatch")

    try:
        _validate_stored_provenance_identity(original_claim, "opencode")
        _validate_provenance(state, request, provenances)
    except BudgetStateError as exc:
        return _invalid_transition(state, request, str(exc))

    if request.model_route[0] != original_claim.model_route[0]:
        return _invalid_transition(state, request, "model_route_unknown")

    if current.status == "claimed":
        return finalize(state, request, provenances)

    if choose_dismissals(state, request.dismiss_events) != state.dismissed_findings:
        return _invalid_transition(state, request, "recovery_finalization_conflict")
    expected = _expected_recovered_invocation(state, original_claim, request)
    if current != expected:
        return _invalid_transition(state, request, "recovery_finalization_conflict")
    return Transition(
        state, False, "finalized", current.stop_reason, current.round_number,
        f"{current.run_id}:{current.run_attempt}", False,
    )


_REVIEWER_TITLES = {"claude": "Claude", "gemini": "Gemini", "opencode": "OpenCode"}


def _summary(state: LedgerState, *, server_url: str) -> str:
    _validate_state_shape(state)
    handoff = state.handoff
    budgets = effective_budgets(state)
    override_limit = 0 if state.reviewer == "opencode" else budgets.max_override_rounds
    if handoff.repository is None:
        raise BudgetStateError("handoff_missing")
    if not isinstance(server_url, str) or not server_url or "\n" in server_url or "\r" in server_url:
        raise BudgetStateError("server_url_invalid")
    base_url = server_url.rstrip('/')
    run_url = f"{base_url}/{state.repository}/actions/runs/{handoff.current_run_id}"
    dismissed = ", ".join(
        f"[{item.finding_id}]({base_url}/{state.repository}/pull/{state.pr}#issuecomment-{item.comment_id})"
        for item in state.dismissed_findings
    ) or "none"
    dismissed_line = f"- Dismissed findings: {dismissed}\n"
    dismissal_guidance = (
        " A collaborator with write permission can dismiss a false positive by commenting "
        "`dismiss RVW-<12 hex> <reason>` on this pull request; the dismissal takes effect on "
        "the next review run and is revoked by deleting that comment."
    )
    return (
        f"## {_REVIEWER_TITLES[state.reviewer]} review invocation budget\n"
        f"- Decision: {handoff.decision}\n"
        f"- Automatic rounds: {handoff.automatic_rounds}/{budgets.max_rounds}\n"
        f"- Override rounds: {handoff.override_rounds}/{override_limit}\n"
        f"- Estimated input tokens: {estimated_total(state)} total\n"
        f"- Current run: {run_url}\n"
        f"- Stop reason: {handoff.stop_reason}\n"
        f"{dismissed_line}\n"
        "Budget exhaustion is not review approval. Use the authenticated review checkpoint and "
        f"remaining finding IDs before merge.{dismissal_guidance}"
    )


def render_summary(state: LedgerState) -> str:
    return _summary(state, server_url="https://github.com")


def render_comment(state: LedgerState, *, server_url: str) -> str:
    state_lines = (
        f"{MARKERS[state.reviewer]}\n"
        f"{STATE_PREFIX}{serialize_ledger(state)}{STATE_SUFFIX}"
    )
    return f"{state_lines}\n\n{_summary(state, server_url=server_url)}"


def render_checkpoint(state: LedgerState) -> bytes:
    _validate_state_shape(state)
    payload = {
        "schema": CHECKPOINT_SCHEMA,
        "ledger": state.to_dict(),
        "handoff": state.handoff.to_dict(),
    }
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii") + b"\n"
    )


def load_checkpoint(payload: bytes) -> LedgerState:
    if not isinstance(payload, bytes):
        raise BudgetStateError("checkpoint_invalid")
    try:
        text = payload.decode("ascii")
        raw = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise BudgetStateError("checkpoint_json_invalid") from exc
    raw = _exact_keys(raw, {"schema", "ledger", "handoff"}, "checkpoint")
    if _integer(raw["schema"], "schema", positive=True) != CHECKPOINT_SCHEMA:
        raise BudgetStateError("checkpoint_schema_invalid")
    source_schema = raw["ledger"].get("schema") if isinstance(raw["ledger"], dict) else None
    state = LedgerState.from_dict(raw["ledger"])
    handoff = Handoff.from_dict(raw["handoff"])
    if handoff != state.handoff:
        raise BudgetStateError("checkpoint_handoff_mismatch")
    expected = render_checkpoint(state) if source_schema == SCHEMA else (
        json.dumps(raw, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii") + b"\n"
    )
    if payload != expected:
        raise BudgetStateError("checkpoint_json_noncanonical")
    return state


_BOT_LOGIN = "github-actions[bot]"
_CALL_UNITS = {
    "claude": "claude-code-action review session",
    "gemini": "generate_content request",
    "opencode": "opencode run session",
}
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_DECIMAL = re.compile(r"[1-9][0-9]*\Z")


class TransportError(BudgetStateError):
    """A GitHub API payload or file transport failed validation."""


def write_private(path: Path, payload: bytes) -> None:
    """Atomically replace one explicitly named output with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.new")
    temporary.write_bytes(payload)
    temporary.chmod(0o600)
    temporary.replace(path)


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, separators=(",", ":"), sort_keys=True,
    ).encode("ascii") + b"\n"


def _read_json(path: Path, name: str) -> object:
    try:
        file_stat = path.lstat()
        if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
            raise TransportError(f"{name}_not_regular")
        return json.loads(path.read_bytes())
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TransportError(f"{name}_invalid") from exc


def _read_pages(path: Path, name: str) -> list[object]:
    """Read one JSON array or gh's concatenated --paginate arrays."""
    try:
        file_stat = path.lstat()
        if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
            raise TransportError(f"{name}_not_regular")
        text = path.read_text(encoding="utf-8")
        decoder = json.JSONDecoder()
        cursor = 0
        decoded_pages = 0
        values: list[object] = []
        while cursor < len(text):
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if cursor == len(text):
                break
            value, cursor = decoder.raw_decode(text, cursor)
            if not isinstance(value, list):
                raise TransportError(f"{name}_invalid")
            decoded_pages += 1
            values.extend(value)
        if decoded_pages == 0:
            raise TransportError(f"{name}_invalid")
        return values
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TransportError(f"{name}_invalid") from exc


def _decimal(value: object, name: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise TransportError(f"{name}_invalid")
    if _DECIMAL.fullmatch(text) is None:
        raise TransportError(f"{name}_invalid")
    parsed = int(text)
    if parsed > 9_223_372_036_854_775_807:
        raise TransportError(f"{name}_invalid")
    return parsed


def _transport_request(path: Path) -> dict[str, object]:
    value = _read_json(path, "request")
    keys = {
        "operation", "repository", "pr", "reviewer", "run_id", "run_attempt",
        "head_sha", "full_diff_sha256", "diff_mode", "input_files_json",
        "authenticated_review_json", "model_route_json", "effort", "actual_call_count",
        "elapsed_seconds", "outcome", "stop_reason", "remaining_finding_ids_json",
        "checkpoint_file", "github_workspace", "server_url",
        "force_review",
        "invocation_route_json",
    }
    value = dict(_exact_keys(value, keys, "request"))
    repository = _string(value["repository"], "repository")
    if _REPOSITORY.fullmatch(repository) is None or os.environ.get("GITHUB_REPOSITORY") != repository:
        raise TransportError("repository_identity_mismatch")
    operation = _string(value["operation"], "operation")
    if operation not in {"claim", "finalize"}:
        raise TransportError("operation_invalid")
    reviewer = _string(value["reviewer"], "reviewer")
    if reviewer not in MARKERS:
        raise TransportError("reviewer_invalid")
    value["repository"] = repository
    value["operation"] = operation
    value["reviewer"] = reviewer
    value["pr"] = _decimal(value["pr"], "pr")
    value["run_id"] = _decimal(value["run_id"], "run_id")
    value["run_attempt"] = _decimal(value["run_attempt"], "run_attempt")
    diff_mode = _string(value["diff_mode"], "diff_mode")
    if diff_mode not in {"full", "delta", "unchanged", "unavailable"}:
        raise TransportError("diff_mode_invalid")
    head_sha = _string(value["head_sha"], "head_sha")
    full_diff_sha256 = _string(value["full_diff_sha256"], "full_diff_sha256")
    if diff_mode == "unavailable":
        if head_sha and _HEAD.fullmatch(head_sha) is None:
            raise TransportError("head_sha_invalid")
        if full_diff_sha256 and _HASH.fullmatch(full_diff_sha256) is None:
            raise TransportError("full_diff_sha256_invalid")
    else:
        head_sha = _hash(head_sha, _HEAD, "head_sha")
        full_diff_sha256 = _hash(full_diff_sha256, _HASH, "full_diff_sha256")
    value["diff_mode"] = diff_mode
    value["head_sha"] = head_sha
    value["full_diff_sha256"] = full_diff_sha256
    force_review = _string(value["force_review"], "force_review")
    if force_review not in {"true", "false"}:
        raise TransportError("force_review_invalid")
    value["force_review"] = force_review == "true"
    for name in (
        "input_files_json", "authenticated_review_json", "invocation_route_json",
        "model_route_json", "effort",
        "outcome", "stop_reason", "remaining_finding_ids_json", "checkpoint_file",
        "github_workspace", "server_url",
    ):
        value[name] = _string(value[name], name)
    return value


def _embedded_json(request: Mapping[str, object], key: str) -> object:
    try:
        return json.loads(_string(request[key], key))
    except json.JSONDecodeError as exc:
        raise TransportError(f"{key}_invalid") from exc


def _authenticated_review(request: Mapping[str, object]) -> AuthenticatedReview:
    value = _exact_keys(
        _embedded_json(request, "authenticated_review_json"),
        {"success", "head_sha", "full_diff_sha256", "remaining_finding_ids"},
        "authenticated_review",
    )
    findings = value["remaining_finding_ids"]
    if not isinstance(findings, list):
        raise TransportError("authenticated_review_invalid")
    return AuthenticatedReview(
        success=value["success"],
        head_sha=value["head_sha"],
        full_diff_sha256=value["full_diff_sha256"],
        remaining_finding_ids=tuple(findings),
    )


def _model_route(request: Mapping[str, object]) -> tuple[str, ...]:
    value = _embedded_json(request, "model_route_json")
    if not isinstance(value, list):
        raise TransportError("model_route_invalid")
    return tuple(value)


def _invocation_route(request: Mapping[str, object]) -> InvocationRoute:
    route = InvocationRoute.from_dict(_embedded_json(request, "invocation_route_json"))
    if request["force_review"] is True and route.kind == "automatic":
        return InvocationRoute(kind="authorized_override")
    return route


def _remaining_findings(request: Mapping[str, object]) -> tuple[str, ...]:
    value = _embedded_json(request, "remaining_finding_ids_json")
    if not isinstance(value, list):
        raise TransportError("remaining_finding_ids_invalid")
    return tuple(value)


def _base_claim_request(
        request: Mapping[str, object], *, estimated_input_tokens: int = 0,
        override_events: tuple[OverrideEvent, ...] = (),
        dismiss_events: tuple[DismissEvent, ...] = ()) -> ClaimRequest:
    return ClaimRequest(
        repository=request["repository"], pr=request["pr"], reviewer=request["reviewer"],
        run_id=request["run_id"], run_attempt=request["run_attempt"],
        head_sha=request["head_sha"], full_diff_sha256=request["full_diff_sha256"],
        estimated_input_tokens=estimated_input_tokens,
        diff_mode="changed" if request["diff_mode"] in {"full", "delta"} else request["diff_mode"],
        authenticated_review=_authenticated_review(request), override_events=override_events,
        route=_invocation_route(request),
        model_route=_model_route(request), effort=request["effort"],
        call_unit=_CALL_UNITS[request["reviewer"]],
        force_review=request["force_review"],
        dismiss_events=dismiss_events,
    )


def _finalize_request(
        request: Mapping[str, object], *, dismiss_events: tuple[DismissEvent, ...] = (),
) -> FinalizeRequest:
    outcome = request["outcome"]
    stop_reason = request["stop_reason"] or outcome
    return FinalizeRequest(
        repository=request["repository"], pr=request["pr"], reviewer=request["reviewer"],
        run_id=request["run_id"], run_attempt=request["run_attempt"],
        head_sha=request["head_sha"], full_diff_sha256=request["full_diff_sha256"],
        model_route=_model_route(request), effort=request["effort"],
        call_count=_decimal_or_zero(request["actual_call_count"], "actual_call_count"),
        elapsed_seconds=_decimal_or_zero(request["elapsed_seconds"], "elapsed_seconds"),
        outcome=outcome, stop_reason=stop_reason,
        authenticated_review=_authenticated_review(request),
        remaining_finding_ids=_remaining_findings(request),
        dismiss_events=dismiss_events,
        route=_invocation_route(request),
    )


def _decimal_or_zero(value: object, name: str) -> int:
    if value in {0, "0"}:
        return 0
    return _decimal(value, name)


def _raw_request(path: Path) -> Mapping[str, object]:
    value = _read_json(path, "request")
    if not isinstance(value, dict):
        raise TransportError("request_invalid")
    return value


def _safe_decimal(value: object) -> int | None:
    try:
        return _decimal(value, "identity")
    except BudgetStateError:
        return None


def _safe_pattern(value: object, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _diagnostic_handoff(
        raw_request: Mapping[str, object], decision: str, stop_reason: str,
) -> dict[str, object]:
    repository = raw_request.get("repository")
    if (
        not isinstance(repository, str) or _REPOSITORY.fullmatch(repository) is None or
        os.environ.get("GITHUB_REPOSITORY") != repository
    ):
        repository = None
    reviewer = raw_request.get("reviewer")
    if reviewer not in MARKERS:
        reviewer = None
    return {
        "current_full_diff_sha256": _safe_pattern(raw_request.get("full_diff_sha256"), _HASH),
        "current_head_sha": _safe_pattern(raw_request.get("head_sha"), _HEAD),
        "current_run_attempt": _safe_decimal(raw_request.get("run_attempt")),
        "current_run_id": _safe_decimal(raw_request.get("run_id")),
        "decision": decision,
        "outcome": "checkpoint_failure",
        "pr": _safe_decimal(raw_request.get("pr")),
        "repository": repository,
        "reviewer": reviewer,
        "stop_reason": stop_reason,
    }


def _write_diagnostic(
        output_directory: Path, raw_request: Mapping[str, object], decision: str,
        stop_reason: str, *, write_external_checkpoint: bool = True,
) -> None:
    if decision not in {"state_invalid", "diff_unavailable"}:
        raise TransportError("diagnostic_decision_invalid")
    if re.fullmatch(r"[a-z0-9_]{1,128}", stop_reason) is None:
        stop_reason = "state_invalid"
    handoff = _diagnostic_handoff(raw_request, decision, stop_reason)
    checkpoint = _json_bytes({
        "schema": CHECKPOINT_SCHEMA, "ledger": None, "handoff": handoff,
    })
    summary = (
        "## Review invocation budget\n"
        f"- Decision: {decision}\n"
        "- Outcome: checkpoint_failure\n"
        f"- Stop reason: {stop_reason}\n\n"
        "No provider or GitHub API action was attempted.\n"
    ).encode("ascii")
    output = {
        "allow-invocation": "false",
        "checkpoint-sha256": hashlib.sha256(checkpoint).hexdigest(),
        "comment-id": "",
        "decision": decision,
        "invocation-key": "",
        "mutate-comment": False,
        "mutation": "none",
        "round": "",
        "dismissed-finding-ids": "",
    }
    write_private(output_directory / "checkpoint.json", checkpoint)
    write_private(output_directory / "summary.md", summary)
    write_private(output_directory / "output.json", _json_bytes(output))
    write_private(output_directory / "preflight.json", _json_bytes({"continue": False}))
    if write_external_checkpoint:
        checkpoint_file = raw_request.get("checkpoint_file")
        if not isinstance(checkpoint_file, str) or not checkpoint_file:
            raise TransportError("checkpoint_file_invalid")
        write_private(Path(checkpoint_file), checkpoint)


def _preflight_request(request: Mapping[str, object]) -> bool:
    candidate = dict(request)
    unavailable = candidate["diff_mode"] == "unavailable"
    if unavailable:
        candidate["head_sha"] = candidate["head_sha"] or "0" * 40
        candidate["full_diff_sha256"] = candidate["full_diff_sha256"] or "0" * 64
        candidate["diff_mode"] = "full"
    request_object = _safe_request_for_refusal(candidate)
    if isinstance(request_object, ClaimRequest):
        _validate_request(request_object)
    else:
        _validate_finalize_request(request_object)
    return not unavailable


def _verify_pr(request: Mapping[str, object], output_directory: Path) -> None:
    value = _read_json(output_directory / "pr.json", "pr")
    if not isinstance(value, dict):
        raise TransportError("pr_invalid")
    head = value.get("head")
    route = _invocation_route(request)
    if (
        value.get("number") != request["pr"] or not isinstance(head, dict) or
        head.get("sha") != request["head_sha"]
    ):
        raise TransportError("pr_head_mismatch")
    if route.kind == "default_branch_rollout_fallback":
        base = value.get("base")
        if not isinstance(base, dict) or base.get("sha") != route.expected_base_sha:
            raise TransportError("pr_base_mismatch")


def _ledger_comment(
        comments_file: Path, request: Mapping[str, object],
    ) -> tuple[LedgerState | None, dict[str, object] | None]:
    comments = _read_pages(comments_file, "comments")
    marker = MARKERS[request["reviewer"]]
    matches = [
        item for item in comments
        if isinstance(item, dict) and isinstance(item.get("body"), str) and
        (item["body"] == marker or item["body"].startswith(f"{marker}\n"))
    ]
    if len(matches) > 1:
        raise TransportError("duplicate_ledger_comments")
    if not matches:
        return None, None
    comment = matches[0]
    user = comment.get("user")
    if not isinstance(user, dict) or user.get("login") != _BOT_LOGIN:
        raise TransportError("ledger_author_invalid")
    comment_id = comment.get("id")
    if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
        raise TransportError("comment_id_invalid")
    state = parse_ledger(
        comment["body"], repository=request["repository"], pr=request["pr"],
        reviewer=request["reviewer"],
    )
    return state, comment


def _is_override_label(item: Mapping[str, object]) -> bool:
    label = item.get("label")
    return (item.get("event") == "labeled" and isinstance(label, dict) and
            label.get("name") == "review-budget-override")


def _dismissed_finding_id(item: Mapping[str, object]) -> str | None:
    if item.get("event") != "commented":
        return None
    return parse_dismiss_command(item.get("body"))


def _timeline_actor_login(item: Mapping[str, object], reason: str) -> str:
    actor = item.get("actor")
    login = actor.get("login") if isinstance(actor, dict) else None
    if not isinstance(login, str) or not login:
        raise TransportError(reason)
    return login


def _timeline_permission_actors(output_directory: Path) -> list[dict[str, object]]:
    """Name every actor whose repository permission must be fetched before a decision.

    Override labels and dismissal comments share one permission lookup, so a comment
    author is only ever trusted through the same collaborators API as a label actor.
    """
    actors: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in _read_pages(output_directory / "timeline.json", "timeline"):
        if not isinstance(item, dict):
            continue
        if _is_override_label(item):
            login = _timeline_actor_login(item, "override_actor_invalid")
        elif _dismissed_finding_id(item) is not None:
            login = _timeline_actor_login(item, "dismiss_actor_invalid")
        else:
            continue
        if login in seen:
            continue
        if len(seen) >= MAX_PERMISSION_ACTORS:
            raise TransportError("permission_actors_exceeded")
        seen.add(login)
        actors.append({"index": len(actors), "login": login, "encoded_login": quote(login, safe="")})
    return actors


def _actor_permissions(output_directory: Path) -> dict[str, str]:
    manifest = _read_json(output_directory / "run-identities.json", "run_identities")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("permission_actors"), list):
        raise TransportError("run_identities_invalid")
    # An actor collection that failed closed left no permissions to bind; surface its own
    # reason instead of the misleading "unknown actor" that would follow.
    if isinstance(manifest.get("error"), str) and manifest["error"]:
        raise TransportError(manifest["error"])
    permissions: dict[str, str] = {}
    for actor in manifest["permission_actors"]:
        actor = _exact_keys(actor, {"index", "login", "encoded_login"}, "permission_actor")
        index = actor["index"]
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise TransportError("permission_actor_invalid")
        payload = _read_json(output_directory / f"permission-{index}.json", "permission")
        if not isinstance(payload, dict) or not isinstance(payload.get("user"), dict):
            raise TransportError("permission_invalid")
        if payload["user"].get("login") != actor["login"] or payload.get("permission") not in {
                "admin", "maintain", "write", "triage", "read", "none"}:
            raise TransportError("permission_invalid")
        permissions[actor["login"]] = payload["permission"]
    return permissions


def _timeline_event_id(item: Mapping[str, object], reason: str) -> int:
    event_id = item.get("id")
    if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id <= 0:
        raise TransportError(reason)
    return event_id


def _override_events(output_directory: Path) -> tuple[OverrideEvent, ...]:
    permissions = _actor_permissions(output_directory)
    events: list[OverrideEvent] = []
    for item in _read_pages(output_directory / "timeline.json", "timeline"):
        if not isinstance(item, dict) or not _is_override_label(item):
            continue
        actor = item.get("actor")
        login = actor.get("login") if isinstance(actor, dict) else None
        event_id = _timeline_event_id(item, "override_event_invalid")
        if not isinstance(login, str) or login not in permissions:
            raise TransportError("override_actor_invalid")
        events.append(OverrideEvent(event_id, "labeled", "review-budget-override", permissions[login]))
    return tuple(events)


def _dismiss_events(output_directory: Path) -> tuple[DismissEvent, ...]:
    permissions = _actor_permissions(output_directory)
    events: list[DismissEvent] = []
    for item in _read_pages(output_directory / "timeline.json", "timeline"):
        if not isinstance(item, dict):
            continue
        finding_id = _dismissed_finding_id(item)
        if finding_id is None:
            continue
        actor = item.get("actor")
        login = actor.get("login") if isinstance(actor, dict) else None
        event_id = _timeline_event_id(item, "dismiss_event_invalid")
        if not isinstance(login, str) or login not in permissions:
            raise TransportError("dismiss_actor_invalid")
        events.append(DismissEvent(event_id, finding_id, permissions[login]))
    return tuple(events)


def _run_provenances(
        state: LedgerState | None, request: Mapping[str, object], output_directory: Path,
    ) -> dict[tuple[int, int], RunProvenance]:
    result: dict[tuple[int, int], RunProvenance] = {}
    stored_by_identity = {} if state is None else {
        (item.run_id, item.run_attempt): item for item in state.invocations
    }
    current_route = _invocation_route(request)
    identities = {(request["run_id"], request["run_attempt"])}
    if state is not None:
        identities.update(
            (invocation.run_id, invocation.run_attempt)
            for invocation in state.invocations
        )
    for run_id, run_attempt in sorted(identities):
        scope = (
            "current"
            if (run_id, run_attempt) == (request["run_id"], request["run_attempt"])
            else "historical"
        )
        path = output_directory / f"run-{run_id}-{run_attempt}.json"
        value = _read_json(path, "run")
        if not isinstance(value, dict):
            raise _provenance_error(
                "run_payload_type", ("run",), scope, run_id, run_attempt,
            )
        repository = value.get("repository")
        pulls = value.get("pull_requests")
        referenced = value.get("referenced_workflows")
        if (
            not isinstance(repository, dict) or not isinstance(pulls, list) or
            not isinstance(referenced, list)
        ):
            fields = tuple(
                field for field, valid in (
                    ("repository", isinstance(repository, dict)),
                    ("pull_requests", isinstance(pulls, list)),
                    ("referenced_workflows", isinstance(referenced, list)),
                ) if not valid
            )
            raise _provenance_error(
                "run_payload_shape", fields, scope, run_id, run_attempt,
            )
        pull_numbers = {
            item.get("number") for item in pulls if isinstance(item, dict) and
            isinstance(item.get("number"), int) and not isinstance(item.get("number"), bool)
        }
        prefix = f"{CENTRAL_REPOSITORY}/{WORKFLOWS[request['reviewer']]}@"
        central = [
            item for item in referenced
            if isinstance(item, dict) and isinstance(item.get("path"), str) and
            item["path"].startswith(prefix)
        ]
        if len(central) != 1:
            raise _provenance_error(
                "central_reference_count", ("referenced_workflows",),
                scope, run_id, run_attempt,
            )
        central = central[0]
        central_ref = central.get("ref") if "ref" in central else central.get("sha")
        stored = stored_by_identity.get((run_id, run_attempt))
        route = stored.route if stored is not None else current_route
        is_detached_event = (
            stored is not None and stored.caller_event in {"workflow_dispatch", "issue_comment"}
        ) or (
            stored is None
            and request["operation"] == "claim"
            and (request["force_review"] or route.kind == "default_branch_rollout_fallback")
            and (run_id, run_attempt) == (request["run_id"], request["run_attempt"])
        )
        reviewed_head = stored.head_sha if stored is not None else request["head_sha"]
        provenance = RunProvenance(
            repository=repository.get("full_name"), pr=request["pr"],
            # Detached caller events are rooted at the caller's default branch, not
            # the reviewed PR. The independently fetched PR payload binds the target
            # head; the Actions payload still binds run/attempt/caller/reusable ref.
            head_sha=reviewed_head if is_detached_event else value.get("head_sha"),
            caller_workflow_path=value.get("path"),
            caller_event=value.get("event"),
            referenced_workflow_path=central.get("path"),
            referenced_workflow_ref=central_ref,
            referenced_workflow_sha=central.get("sha"),
            run_id=value.get("id"), run_attempt=value.get("run_attempt"),
            status=value.get("status"), conclusion=value.get("conclusion"),
        )
        if is_detached_event:
            if value.get("event") != {
                "authorized_override": "workflow_dispatch",
                "default_branch_rollout_fallback": "issue_comment",
            }.get(route.kind):
                raise _provenance_error(
                    "detached_event", ("event",), scope, run_id, run_attempt,
                )
        elif request["pr"] not in pull_numbers:
            raise _provenance_error(
                "pull_request_binding", ("pull_requests",), scope, run_id, run_attempt,
            )
        _validate_provenance_identity(
            provenance, request["reviewer"], scope=scope,
        )
        result[(run_id, run_attempt)] = provenance
    return result


def _validated_input_paths(request: Mapping[str, object]) -> tuple[Path, ...]:
    value = _embedded_json(request, "input_files_json")
    if not isinstance(value, list) or len(value) > 128 or not all(isinstance(item, str) for item in value):
        raise TransportError("input_files_invalid")
    if (
        request.get("operation") == "claim" and
        request.get("diff_mode") in {"full", "delta"} and not value
    ):
        raise TransportError("input_files_empty")
    workspace_value = os.environ.get("GITHUB_WORKSPACE")
    if not workspace_value or request["github_workspace"] != workspace_value:
        raise TransportError("workspace_identity_mismatch")
    workspace = Path(workspace_value)
    try:
        workspace = workspace.resolve(strict=True)
        if not workspace.is_dir():
            raise TransportError("workspace_invalid")
    except OSError as exc:
        raise TransportError("workspace_invalid") from exc
    paths: list[Path] = []
    for item in value:
        candidate = Path(item)
        try:
            file_stat = candidate.lstat()
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(workspace)
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise TransportError("input_path_invalid") from exc
        if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
            raise TransportError("input_not_regular")
        paths.append(resolved)
    return tuple(paths)


def _recorded_refusal(
        state: LedgerState | None, request: ClaimRequest | FinalizeRequest, reason: str,
        provenance_diagnostic: ProvenanceDiagnostic | None = None,
    ) -> Transition:
    if state is None:
        state = LedgerState.initial(request.repository, request.pr, request.reviewer)
    updated = replace(
        state, last_decision=DecisionRecord("state_invalid", reason, request.run_id, request.run_attempt),
    )
    updated = replace(
        updated, handoff=_build_handoff(updated, request, outcome=_handoff_outcome(updated, request)),
    )
    _validate_state_shape(updated)
    return Transition(
        updated, False, "state_invalid", reason, None, None, False,
        provenance_diagnostic,
    )


def _write_transition(
        output_directory: Path, request: Mapping[str, object], transition: Transition,
        prior_state: LedgerState | None, prior_comment: Mapping[str, object] | None,
    ) -> None:
    checkpoint = render_checkpoint(transition.state)
    summary_text = render_summary(transition.state)
    if transition.provenance_diagnostic is not None:
        diagnostic_json = json.dumps(
            transition.provenance_diagnostic.to_dict(),
            ensure_ascii=True, separators=(",", ":"), sort_keys=True,
        )
        summary_text += f"\n- Provenance diagnostic: `{diagnostic_json}`\n"
        print(f"review-budget provenance diagnostic: {diagnostic_json}", flush=True)
    summary = summary_text.encode("utf-8") + b"\n"
    comment = render_comment(transition.state, server_url=request["server_url"]).encode("utf-8")
    comment_id = "" if prior_comment is None else str(prior_comment["id"])
    mutation = "none"
    if transition.mutate_comment:
        mutation = "create" if prior_comment is None else "patch"
    route = _invocation_route(request)
    output = {
        "allow-invocation": "true" if transition.allow_invocation else "false",
        "decision": transition.decision,
        "round": "" if transition.round_number is None else str(transition.round_number),
        "invocation-key": transition.invocation_key or "",
        "checkpoint-sha256": hashlib.sha256(checkpoint).hexdigest(),
        "comment-id": comment_id,
        "mutate-comment": transition.mutate_comment,
        "mutation": mutation,
        "expected-head-sha": request["head_sha"],
        "expected-base-sha": (
            route.expected_base_sha
            if route.kind == "default_branch_rollout_fallback"
            else ""
        ),
        "prior-comment-id": comment_id,
        "prior-comment-body": None if prior_comment is None else prior_comment["body"],
        "marker": MARKERS[request["reviewer"]],
        "dismissed-finding-ids": ",".join(
            item.finding_id for item in transition.state.dismissed_findings
        ),
    }
    write_private(output_directory / "state.json", _json_bytes(transition.state.to_dict()))
    write_private(
        output_directory / "prior-state.json",
        b"null\n" if prior_state is None else _json_bytes(prior_state.to_dict()),
    )
    write_private(output_directory / "comment-body.txt", comment)
    write_private(output_directory / "comment-payload.json", _json_bytes({"body": comment.decode("utf-8")}))
    write_private(output_directory / "checkpoint.json", checkpoint)
    write_private(output_directory / "summary.md", summary)
    write_private(output_directory / "output.json", _json_bytes(output))
    write_private(Path(request["checkpoint_file"]), checkpoint)


def _safe_request_for_refusal(request: Mapping[str, object]) -> ClaimRequest | FinalizeRequest:
    if request["operation"] == "claim":
        return _base_claim_request(request)
    return _finalize_request(request)


def _fallback_request(request: Mapping[str, object]) -> ClaimRequest | FinalizeRequest:
    review = AuthenticatedReview(False, None, None)
    if request["operation"] == "claim":
        return ClaimRequest(
            repository=request["repository"], pr=request["pr"], reviewer=request["reviewer"],
            run_id=request["run_id"], run_attempt=request["run_attempt"],
            head_sha=request["head_sha"], full_diff_sha256=request["full_diff_sha256"],
            estimated_input_tokens=0, diff_mode="changed", authenticated_review=review,
            override_events=(), model_route=("invalid",), effort=request["effort"],
            call_unit=_CALL_UNITS[request["reviewer"]],
            route=InvocationRoute.automatic(),
        )
    return FinalizeRequest(
        repository=request["repository"], pr=request["pr"], reviewer=request["reviewer"],
        run_id=request["run_id"], run_attempt=request["run_attempt"],
        head_sha=request["head_sha"], full_diff_sha256=request["full_diff_sha256"],
        model_route=("invalid",), effort=request["effort"], call_count=0, elapsed_seconds=0,
        outcome="checkpoint_failure", stop_reason="checkpoint_failure",
        authenticated_review=review, remaining_finding_ids=(),
        route=InvocationRoute.automatic(),
    )


def _list_run_identities(
        request: Mapping[str, object], comments_file: Path, output_directory: Path,
    ) -> None:
    error = None
    state = None
    try:
        state, _ = _ledger_comment(comments_file, request)
        actors = _timeline_permission_actors(output_directory)
    except BudgetStateError as exc:
        error = str(exc)
        actors = []
    runs = [] if state is None else [
        {"run_id": item.run_id, "run_attempt": item.run_attempt} for item in state.invocations
    ]
    current = {"run_id": request["run_id"], "run_attempt": request["run_attempt"]}
    if current not in runs:
        runs.append(current)
    if len(runs) > MAX_ROUNDS_CEILING + MAX_OVERRIDE_ROUNDS + 1:
        error = "ledger_invalid"
        runs = []
    write_private(output_directory / "run-identities.json", _json_bytes({
        "error": error, "permission_actors": actors, "runs": runs,
    }))


def _run_transition(
        request: Mapping[str, object], comments_file: Path, output_directory: Path,
    ) -> None:
    state: LedgerState | None = None
    comment: dict[str, object] | None = None
    request_object = _fallback_request(request)
    try:
        request_object = _safe_request_for_refusal(request)
        _verify_pr(request, output_directory)
        state, comment = _ledger_comment(comments_file, request)
        provenances = _run_provenances(state, request, output_directory)
        dismissals = _dismiss_events(output_directory)
        if request["operation"] == "claim":
            events = _override_events(output_directory)
            preliminary_request = _base_claim_request(
                request, override_events=events, dismiss_events=dismissals,
            )
            preliminary = claim(state, preliminary_request, provenances)
            if preliminary.decision in {
                    "claimed", "round_budget_exhausted", "total_usage_budget_exhausted"}:
                estimate = estimate_input_tokens(_validated_input_paths(request))
                request_object = replace(preliminary_request, estimated_input_tokens=estimate)
                transition = claim(state, request_object, provenances)
            else:
                request_object = preliminary_request
                transition = preliminary
        else:
            if state is None:
                raise TransportError("ledger_missing")
            request_object = _finalize_request(request, dismiss_events=dismissals)
            transition = finalize(state, request_object, provenances)
        if transition.state.handoff.repository is None:
            transition = _recorded_refusal(
                state, request_object, transition.stop_reason,
                transition.provenance_diagnostic,
            )
    except (BudgetStateError, KeyError, TypeError) as exc:
        transition = _recorded_refusal(
            state, request_object, str(exc), _provenance_diagnostic(exc),
        )
    _write_transition(output_directory, request, transition, state, comment)


def _cas_failed(
        request: Mapping[str, object], comments_file: Path, output_directory: Path,
    ) -> None:
    del comments_file
    prior = _read_json(output_directory / "prior-state.json", "prior_state")
    prior_state = None if prior is None else LedgerState.from_dict(prior)
    prior_output = _read_json(output_directory / "output.json", "output")
    if not isinstance(prior_output, dict):
        raise TransportError("output_invalid")
    request_object = _safe_request_for_refusal(request)
    transition = _recorded_refusal(prior_state, request_object, "compare_and_swap_failed")
    comment = None
    comment_id = prior_output.get("prior-comment-id")
    comment_body = prior_output.get("prior-comment-body")
    if comment_id:
        comment = {"id": _decimal(comment_id, "comment_id"), "body": comment_body}
    _write_transition(output_directory, request, transition, prior_state, comment)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in ("preflight", "list-run-identities", "claim", "finalize", "cas-failed"):
        command = commands.add_parser(operation, allow_abbrev=False)
        command.add_argument("--request-file", type=Path, required=True)
        command.add_argument("--comments-file", type=Path, required=True)
        command.add_argument("--output-directory", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        raw_request = _raw_request(arguments.request_file)
    except (BudgetStateError, TypeError) as exc:
        _write_diagnostic(
            arguments.output_directory, {}, "state_invalid", str(exc),
            write_external_checkpoint=False,
        )
        return 0
    try:
        request = _transport_request(arguments.request_file)
        if arguments.operation not in {
                request["operation"], "preflight", "list-run-identities", "cas-failed"}:
            raise TransportError("operation_mismatch")
        continue_transport = _preflight_request(request)
    except (BudgetStateError, KeyError, TypeError) as exc:
        _write_diagnostic(
            arguments.output_directory, raw_request, "state_invalid", str(exc),
        )
        return 0
    if not continue_transport:
        _write_diagnostic(
            arguments.output_directory, raw_request, "diff_unavailable", "diff_unavailable",
        )
        return 0
    if arguments.operation == "preflight":
        write_private(
            arguments.output_directory / "preflight.json", _json_bytes({"continue": True}),
        )
    elif arguments.operation == "list-run-identities":
        _list_run_identities(request, arguments.comments_file, arguments.output_directory)
    elif arguments.operation == "cas-failed":
        _cas_failed(request, arguments.comments_file, arguments.output_directory)
    else:
        _run_transition(request, arguments.comments_file, arguments.output_directory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
