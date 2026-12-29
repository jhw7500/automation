"""Typed, closed inventory for bytes owned by a workflow release."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from typing import Literal


@dataclass(frozen=True)
class ReleaseRoot:
    """One release-owned tree or one exact release-owned regular file."""

    path: PurePosixPath
    kind: Literal["tree", "file"]
    mode: Literal["100644", "100755"] | None = None

    def __post_init__(self) -> None:
        if (
            self.path.is_absolute()
            or ".." in self.path.parts
            or (self.kind == "tree") != (self.mode is None)
        ):
            raise ValueError("invalid release root")


@dataclass(frozen=True)
class ReleaseBlob:
    """One raw blob accepted from the exact commit tree."""

    path: PurePosixPath
    oid: str
    git_mode: Literal["100644", "100755"]

    @property
    def archive_mode(self) -> int:
        return 0o755 if self.git_mode == "100755" else 0o644


CENTRAL_WORKFLOW_ROOT = ReleaseRoot(
    PurePosixPath(".github/workflows"), "tree"
)
SETUP_GEMINI_AUTH_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/setup-gemini-auth/action.yml"),
    "file",
    "100644",
)
CHECK_WORKFLOW_ENABLED_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/check-workflow-enabled/action.yml"),
    "file",
    "100644",
)
CANONICAL_WORKFLOW_ROOT = ReleaseRoot(
    PurePosixPath("examples/baseline-workflows/.github"), "tree"
)
WORKFLOW_CATALOG_ROOT = ReleaseRoot(
    PurePosixPath("scripts/workflow-catalog.json"), "file", "100644"
)
WORKFLOW_CONFIG_ROOT = ReleaseRoot(
    PurePosixPath("scripts/workflow-config.json"), "file", "100644"
)
PREPARE_REVIEW_DIFF_ACTION_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/prepare-review-diff/action.yml"),
    "file",
    "100644",
)
PREPARE_REVIEW_DIFF_HELPER_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/prepare-review-diff/prepare_review_diff.py"),
    "file",
    "100644",
)
CANONICALIZE_REVIEW_ACTION_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/canonicalize-review/action.yml"),
    "file",
    "100644",
)
CANONICALIZE_REVIEW_HELPER_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/canonicalize-review/canonicalize_review.py"),
    "file",
    "100644",
)
REVIEW_SCOPE_HELPER_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/canonicalize-review/review_scope.py"),
    "file",
    "100644",
)
REVIEW_INVOCATION_BUDGET_ACTION_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/review-invocation-budget/action.yml"),
    "file",
    "100644",
)
REVIEW_INVOCATION_BUDGET_HELPER_ROOT = ReleaseRoot(
    PurePosixPath(
        ".github/actions/review-invocation-budget/review_invocation_budget.py"
    ),
    "file",
    "100644",
)
REVIEW_POLICY_ACTION_ROOT = ReleaseRoot(
    PurePosixPath(".github/actions/resolve-review-policy/action.yml"),
    "file",
    "100644",
)
REVIEW_POLICY_HELPER_ROOT = ReleaseRoot(
    PurePosixPath(
        ".github/actions/resolve-review-policy/resolve_review_policy.py"
    ),
    "file",
    "100644",
)

HISTORICAL_RELEASE_ROOTS = (
    CENTRAL_WORKFLOW_ROOT,
    SETUP_GEMINI_AUTH_ROOT,
    CANONICAL_WORKFLOW_ROOT,
    WORKFLOW_CATALOG_ROOT,
    WORKFLOW_CONFIG_ROOT,
)
PREPARE_REVIEW_DIFF_ROOTS = (
    PREPARE_REVIEW_DIFF_ACTION_ROOT,
    PREPARE_REVIEW_DIFF_HELPER_ROOT,
)
CANONICALIZE_REVIEW_ROOTS = (
    CANONICALIZE_REVIEW_ACTION_ROOT,
    CANONICALIZE_REVIEW_HELPER_ROOT,
    REVIEW_SCOPE_HELPER_ROOT,
)
REVIEW_INVOCATION_BUDGET_ROOTS = (
    REVIEW_INVOCATION_BUDGET_ACTION_ROOT,
    REVIEW_INVOCATION_BUDGET_HELPER_ROOT,
)
REVIEW_POLICY_ROOTS = (
    REVIEW_POLICY_ACTION_ROOT,
    REVIEW_POLICY_HELPER_ROOT,
)
OPENCODE_RECOVERY_ROOTS = tuple(
    ReleaseRoot(PurePosixPath(f".github/actions/recover-opencode-review/{name}"), "file", "100644")
    for name in ("evidence.py", "replay.js", "receipt.js", "transport.py")
)
CLAUDE_ROLLOUT_FALLBACK_ROOTS = tuple(
    ReleaseRoot(PurePosixPath(path), "file", "100644")
    for path in (
        ".github/actions/claude-rollout-fallback/action.yml",
        ".github/actions/claude-rollout-fallback/contract.py",
        "scripts/verify_claude_rollout_fallback.py",
    )
)
RELEASE_ROOTS = (
    HISTORICAL_RELEASE_ROOTS
    + PREPARE_REVIEW_DIFF_ROOTS
    + CANONICALIZE_REVIEW_ROOTS
    + REVIEW_INVOCATION_BUDGET_ROOTS
    + REVIEW_POLICY_ROOTS
    + OPENCODE_RECOVERY_ROOTS
    + CLAUDE_ROLLOUT_FALLBACK_ROOTS
    + (CHECK_WORKFLOW_ENABLED_ROOT,)
)
RELEASE_PATHS = tuple(root.path.as_posix() for root in RELEASE_ROOTS)
EXACT_RELEASE_ROOTS = tuple(root for root in RELEASE_ROOTS if root.kind == "file")
TREE_RELEASE_ROOTS = tuple(root for root in RELEASE_ROOTS if root.kind == "tree")

_OID = re.compile(r"[0-9a-f]{40}")
_TREE_FILE_MODES = frozenset({"100644", "100755"})
_RELEASE_REF = re.compile(r"v[0-9]+(?:\.[0-9]+)+")
PREPARE_REVIEW_DIFF_RELEASE = (1, 45)
CANONICALIZE_REVIEW_RELEASE = (1, 46)
REVIEW_INVOCATION_BUDGET_RELEASE = (1, 47)
REVIEW_POLICY_RELEASE = (1, 51)
REVIEW_OPTIN_RELEASE = (1, 59)
REVIEW_ROUNDS_VARIABLE_RELEASE = (1, 60)
SAME_HEAD_CANCEL_RELEASE = (1, 61)
FILTER_REASON_SURFACE_RELEASE = (1, 62)
FINDING_DISMISSAL_RELEASE = (1, 63)
LABEL_REVIEW_TRIGGER_RELEASE = (1, 64)
SKIP_REASON_NOTICE_RELEASE = (1, 65)
LABEL_MISMATCH_DECLINE_RELEASE = (1, 66)
DISPATCH_REVIEW_DIFF_RELEASE = (1, 67)
MANUAL_PR_REVIEW_RETIRED_RELEASE = (1, 68)
OPENCODE_FINDING_ID_RELEASE = (1, 70)
OPENCODE_DISMISSAL_RELEASE = (1, 71)
OPENCODE_CONTEXT_BUDGET_RELEASE = (1, 72)
OPENCODE_ACTIVE_SECTION_ORDER_RELEASE = (1, 73)
EXPANDED_REVIEW_BUDGET_RELEASE = (1, 74)
CLAUDE_WORKFLOW_VALIDATION_RELEASE = (1, 75)
OPENCODE_RECOVERY_RELEASE = (1, 76)
CLAUDE_ROLLOUT_FALLBACK_RELEASE = (1, 78)
OBSERVATIONAL_TOKEN_ESTIMATES_RELEASE = (1, 77)
FILTERED_CANDIDATE_PRESERVATION_RELEASE = (1, 79)
OPENCODE_PROVIDER_ERROR_PRESERVATION_RELEASE = (1, 80)
OPENCODE_PROVIDER_FAILURE_CLASSIFICATION_RELEASE = (1, 81)
OPENCODE_DISMISSAL_COVERAGE_RELEASE = (1, 82)
CLAUDE_CALLER_PIN_DIAGNOSTICS_RELEASE = (1, 83)
GEMINI_FALLBACK_QUOTA_REASON_RELEASE = (1, 84)
OPENCODE_ABANDONED_CHECK_CLEANUP_RELEASE = (1, 85)
REVIEW_OUTCOME_ANNOTATION_RELEASE = (1, 86)
COMMIT_AUDIT_RELEASE = (1, 87)
REVIEW_DIAGNOSTICS_RELEASE = (1, 88)
COMMIT_AUDIT_SUMMARY_RELEASE = (1, 89)
CHECK_WORKFLOW_ENABLED_RELEASE = (1, 90)
OPENCODE_GLM_53_RELEASE = (1, 90)
CLAUDE_FREEFORM_REVIEW_RELEASE = (1, 91)
CLAUDE_CONSUMER_REVIEW_RELEASE = (1, 92)
MODEL_SELECTION_VARIABLES_RELEASE = (1, 93)
CLAUDE_EFFORT_SELECTION_RELEASE = (1, 94)
FAILED_REVIEW_RETRY_RELEASE = (1, 95)
OPENCODE_CARRYOVER_VALIDATION_RELEASE = (1, 96)
CLAUDE_CALLER_404_RELEASE = (1, 97)
CLAUDE_OPUS_56_RELEASE = (1, 98)
REVIEW_RUNNER_SELECTION_RELEASE = (1, 99)
CLAUDE_CHAT_RUNNER_SELECTION_RELEASE = (1, 100)
CARRYOVER_NONE_RELEASE = (1, 79)


def _release_version(ref: str) -> tuple[int, ...]:
    if _RELEASE_REF.fullmatch(ref) is None:
        raise ValueError("invalid release ref")
    return tuple(int(part) for part in ref.removeprefix("v").split("."))


def release_supports_prepare_review_diff(ref: str) -> bool:
    """Return whether ``ref`` owns and may use the shared review-diff action."""

    return _release_version(ref) >= PREPARE_REVIEW_DIFF_RELEASE


def release_supports_canonicalize_review(ref: str) -> bool:
    """Return whether ``ref`` owns and may use the shared canonicalizer."""

    return _release_version(ref) >= CANONICALIZE_REVIEW_RELEASE


def release_supports_review_invocation_budget(ref: str) -> bool:
    """Return whether ``ref`` owns the review invocation-budget action."""

    return _release_version(ref) >= REVIEW_INVOCATION_BUDGET_RELEASE


def release_supports_review_policy(ref: str) -> bool:
    """Return whether ``ref`` owns the deterministic review-policy action."""

    return _release_version(ref) >= REVIEW_POLICY_RELEASE


def release_supports_review_optin(ref: str) -> bool:
    """Return whether ``ref`` resolves an unconfigured automatic review to ``false``."""

    return _release_version(ref) >= REVIEW_OPTIN_RELEASE


def release_supports_review_rounds_variable(ref: str) -> bool:
    """Return whether ``ref`` reads the automatic-round budget from a repository variable."""

    return _release_version(ref) >= REVIEW_ROUNDS_VARIABLE_RELEASE


def release_supports_same_head_cancel_guard(ref: str) -> bool:
    """Return whether ``ref`` cancels a review only when a new commit supersedes it."""

    return _release_version(ref) >= SAME_HEAD_CANCEL_RELEASE


def release_supports_filter_reason_surface(ref: str) -> bool:
    """Return whether ``ref`` surfaces filtered-finding reasons and refuses OpenCode overrides."""

    return _release_version(ref) >= FILTER_REASON_SURFACE_RELEASE


def release_supports_finding_dismissal(ref: str) -> bool:
    """Return whether ``ref`` lets a write collaborator dismiss a finding by comment."""

    return _release_version(ref) >= FINDING_DISMISSAL_RELEASE


def release_supports_label_review_trigger(ref: str) -> bool:
    """Return whether ``ref``'s managed callers start a review when `review:request` is added."""

    return _release_version(ref) >= LABEL_REVIEW_TRIGGER_RELEASE


def release_supports_skip_reason_notice(ref: str) -> bool:
    """Return whether ``ref``'s skipped notices name the reason the review declined."""

    return _release_version(ref) >= SKIP_REASON_NOTICE_RELEASE


def release_supports_label_mismatch_decline(ref: str) -> bool:
    """Return whether ``ref`` declines, rather than fails, an event-triggered label change."""

    return _release_version(ref) >= LABEL_MISMATCH_DECLINE_RELEASE


def release_supports_dispatch_review_diff(ref: str) -> bool:
    """Return whether ``ref``'s manual `/review` reviews a diff instead of the bare checkout."""

    return _release_version(ref) >= DISPATCH_REVIEW_DIFF_RELEASE


def release_supports_opencode_finding_ids(ref: str) -> bool:
    """Return whether ``ref`` stamps a stable `RVW-` identifier on each OpenCode finding."""

    return _release_version(ref) >= OPENCODE_FINDING_ID_RELEASE


def release_supports_opencode_dismissals(ref: str) -> bool:
    """Return whether ``ref`` lets a dismissal retire an OpenCode finding."""

    return _release_version(ref) >= OPENCODE_DISMISSAL_RELEASE


def release_supports_opencode_context_budget(ref: str) -> bool:
    """Return whether ``ref`` gives the previous review its own clipped context budget."""

    return _release_version(ref) >= OPENCODE_CONTEXT_BUDGET_RELEASE


def release_supports_opencode_active_section_order(ref: str) -> bool:
    """Return whether ``ref`` renders a synthesized active section before inactive ones."""

    return _release_version(ref) >= OPENCODE_ACTIVE_SECTION_ORDER_RELEASE


def release_supports_expanded_review_budget(ref: str) -> bool:
    """Return whether ``ref`` allows five automatic and two approved review rounds."""

    return _release_version(ref) >= EXPANDED_REVIEW_BUDGET_RELEASE


def release_supports_claude_workflow_validation(ref: str) -> bool:
    """Return whether Claude checks caller identity before budget admission."""

    return _release_version(ref) >= CLAUDE_WORKFLOW_VALIDATION_RELEASE


def release_supports_opencode_recovery(ref: str) -> bool:
    """Return whether the release owns original-attempt finalization recovery."""
    return _release_version(ref) >= OPENCODE_RECOVERY_RELEASE


def release_supports_observational_token_estimates(ref: str) -> bool:
    """Return whether estimated input tokens are telemetry rather than invocation gates."""

    return _release_version(ref) >= OBSERVATIONAL_TOKEN_ESTIMATES_RELEASE


def release_supports_carryover_none(ref: str) -> bool:
    """Return whether the canonicalizer accepts a lone ``None`` carryover section."""

    return _release_version(ref) >= CARRYOVER_NONE_RELEASE


def release_retires_manual_pr_review(ref: str) -> bool:
    """Return whether ``ref`` has withdrawn the workflow_dispatch pull-request review."""

    return _release_version(ref) >= MANUAL_PR_REVIEW_RETIRED_RELEASE


def release_supports_claude_rollout_fallback(ref: str) -> bool:
    """Return whether the release owns the managed Claude rollout fallback."""
    return _release_version(ref) >= CLAUDE_ROLLOUT_FALLBACK_RELEASE


def release_supports_filtered_candidate_preservation(ref: str) -> bool:
    """Return whether Claude and Gemini also preserve the raw candidate when findings were filtered."""
    return _release_version(ref) >= FILTERED_CANDIDATE_PRESERVATION_RELEASE


def release_supports_opencode_provider_error_preservation(ref: str) -> bool:
    """Return whether OpenCode preserves a redacted provider-error or empty-stream diagnostic."""
    return _release_version(ref) >= OPENCODE_PROVIDER_ERROR_PRESERVATION_RELEASE


def release_supports_opencode_provider_failure_classification(ref: str) -> bool:
    """Return whether OpenCode refines provider_failed into the Gemini provider-failure reasons."""
    return _release_version(ref) >= OPENCODE_PROVIDER_FAILURE_CLASSIFICATION_RELEASE


def release_supports_opencode_dismissal_coverage(ref: str) -> bool:
    """Return whether OpenCode retires severity-less blocks and dismissals on unchanged reuse."""
    return _release_version(ref) >= OPENCODE_DISMISSAL_COVERAGE_RELEASE


def release_supports_claude_caller_pin_diagnostics(ref: str) -> bool:
    """Return whether a Claude caller mismatch names both automation pins."""
    return _release_version(ref) >= CLAUDE_CALLER_PIN_DIAGNOSTICS_RELEASE


def release_supports_gemini_fallback_quota_reason(ref: str) -> bool:
    """Return whether Gemini keeps a primary quota_exhausted over a provider-class fallback failure.

    The same v1.84 bytes also name both caller pins when a dispatch claims state_invalid.
    """
    return _release_version(ref) >= GEMINI_FALLBACK_QUOTA_REASON_RELEASE


def release_supports_opencode_abandoned_check_cleanup(ref: str) -> bool:
    """Return whether OpenCode closes canonical-review check reservations its canonicalizer abandoned."""
    return _release_version(ref) >= OPENCODE_ABANDONED_CHECK_CLEANUP_RELEASE


def release_supports_review_outcome_annotation(ref: str) -> bool:
    """Return whether the Claude, Gemini and OpenCode review workflows emit the review-outcome notice."""
    return _release_version(ref) >= REVIEW_OUTCOME_ANNOTATION_RELEASE


def release_supports_commit_audit(ref: str) -> bool:
    """Return whether the release owns the non-blocking commit-evidence audit."""

    return _release_version(ref) >= COMMIT_AUDIT_RELEASE


def release_supports_review_diagnostics(ref: str) -> bool:
    """Return whether review failures include the bounded v1.88 diagnostics."""

    return _release_version(ref) >= REVIEW_DIAGNOSTICS_RELEASE


def release_supports_commit_audit_summary(ref: str) -> bool:
    """Return whether the commit audit emits the bounded summary log envelope."""

    return _release_version(ref) >= COMMIT_AUDIT_SUMMARY_RELEASE


def release_supports_check_workflow_enabled(ref: str) -> bool:
    """Return whether workflow gates use the action from the same release tree."""

    return _release_version(ref) >= CHECK_WORKFLOW_ENABLED_RELEASE


def release_supports_opencode_glm_53(ref: str) -> bool:
    """Return whether the release uses GLM-5.3 for OpenCode."""

    return _release_version(ref) >= OPENCODE_GLM_53_RELEASE


def release_supports_claude_freeform_review(ref: str) -> bool:
    """Return whether Claude publishes its bounded free-form Markdown review."""

    return _release_version(ref) >= CLAUDE_FREEFORM_REVIEW_RELEASE


def release_supports_claude_consumer_review(ref: str) -> bool:
    """Return whether managed Claude review may run in consumer repositories."""

    return _release_version(ref) >= CLAUDE_CONSUMER_REVIEW_RELEASE


def release_supports_model_selection_variables(ref: str) -> bool:
    """Return whether provider routes accept their dedicated model variables."""

    return _release_version(ref) >= MODEL_SELECTION_VARIABLES_RELEASE


def release_supports_claude_effort_selection(ref: str) -> bool:
    """Return whether Claude routes select independent effort levels."""

    return _release_version(ref) >= CLAUDE_EFFORT_SELECTION_RELEASE


def release_supports_failed_review_retry(ref: str) -> bool:
    """Return whether failed reviews leave their effective diff retryable."""

    return _release_version(ref) >= FAILED_REVIEW_RETRY_RELEASE


def release_supports_opencode_carryover_validation(ref: str) -> bool:
    """Return whether OpenCode validates legacy carryover before retiring it."""

    return _release_version(ref) >= OPENCODE_CARRYOVER_VALIDATION_RELEASE


def release_supports_claude_caller_404_guidance(ref: str) -> bool:
    return _release_version(ref) >= CLAUDE_CALLER_404_RELEASE


def release_supports_claude_opus_56(ref: str) -> bool:
    """Return whether the Claude action installs a Claude Code that supports Opus 5.6."""

    return _release_version(ref) >= CLAUDE_OPUS_56_RELEASE


def release_supports_review_runner_selection(ref: str) -> bool:
    """Return whether private consumers can choose the runner of the review and the audit."""

    return _release_version(ref) >= REVIEW_RUNNER_SELECTION_RELEASE


def release_supports_claude_chat_runner_selection(ref: str) -> bool:
    """Return whether private consumers can choose the runner of the Claude chat."""

    return _release_version(ref) >= CLAUDE_CHAT_RUNNER_SELECTION_RELEASE


def _with_claude_rollout_fallback_roots(
    ref: str, roots: tuple[ReleaseRoot, ...],
) -> tuple[ReleaseRoot, ...]:
    if release_supports_claude_rollout_fallback(ref):
        return roots + CLAUDE_ROLLOUT_FALLBACK_ROOTS
    return roots


def release_roots_for(ref: str) -> tuple[ReleaseRoot, ...]:
    """Select the authenticated inventory that existed at ``ref``'s release line."""
    roots = HISTORICAL_RELEASE_ROOTS
    if release_supports_prepare_review_diff(ref):
        roots += PREPARE_REVIEW_DIFF_ROOTS
    if release_supports_canonicalize_review(ref):
        roots += CANONICALIZE_REVIEW_ROOTS
    if release_supports_review_invocation_budget(ref):
        roots += REVIEW_INVOCATION_BUDGET_ROOTS
    if release_supports_review_policy(ref):
        roots += REVIEW_POLICY_ROOTS
    if release_supports_opencode_recovery(ref):
        roots += OPENCODE_RECOVERY_ROOTS
    roots = _with_claude_rollout_fallback_roots(ref, roots)
    if release_supports_check_workflow_enabled(ref):
        roots += (CHECK_WORKFLOW_ENABLED_ROOT,)
    return roots


def release_paths_for(ref: str) -> tuple[str, ...]:
    return tuple(root.path.as_posix() for root in release_roots_for(ref))


def _exact_by_path(roots: tuple[ReleaseRoot, ...]) -> dict[PurePosixPath, ReleaseRoot]:
    return {root.path: root for root in roots if root.kind == "file"}


def _tree_roots(roots: tuple[ReleaseRoot, ...]) -> tuple[ReleaseRoot, ...]:
    return tuple(root for root in roots if root.kind == "tree")


def _tree_owner(path: PurePosixPath, roots: tuple[ReleaseRoot, ...]) -> ReleaseRoot | None:
    return next(
        (
            root
            for root in _tree_roots(roots)
            if path != root.path and path.is_relative_to(root.path)
        ),
        None,
    )


def validate_release_listing(
    listing: bytes, roots: tuple[ReleaseRoot, ...] = RELEASE_ROOTS
) -> tuple[ReleaseBlob, ...]:
    """Validate raw ``git ls-tree -r -z`` output against the closed inventory."""

    blobs: list[ReleaseBlob] = []
    seen: set[PurePosixPath] = set()
    populated_trees: set[PurePosixPath] = set()
    exact_by_path = _exact_by_path(roots)
    tree_roots = _tree_roots(roots)
    try:
        records = listing.split(b"\0")
        for record in records:
            if not record:
                continue
            metadata, raw_path = record.split(b"\t", 1)
            raw_mode, kind, raw_oid = metadata.split(b" ", 2)
            rendered = raw_path.decode("utf-8")
            path = PurePosixPath(rendered)
            mode = raw_mode.decode("ascii")
            oid = raw_oid.decode("ascii")
            exact = exact_by_path.get(path)
            tree = _tree_owner(path, roots)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
                or rendered != path.as_posix()
                or path in seen
                or kind != b"blob"
                or _OID.fullmatch(oid) is None
                or (
                    exact is not None
                    and (mode != exact.mode or tree is not None)
                )
                or (
                    exact is None
                    and (tree is None or mode not in _TREE_FILE_MODES)
                )
            ):
                raise ValueError
            seen.add(path)
            if tree is not None:
                populated_trees.add(tree.path)
            blobs.append(ReleaseBlob(path, oid, mode))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("invalid release tree listing") from None

    if (
        not {root.path for root in exact_by_path.values()} <= seen
        or populated_trees != {root.path for root in tree_roots}
    ):
        raise ValueError("incomplete release tree listing")
    return tuple(blobs)


def release_file_modes(
    path: PurePosixPath, roots: tuple[ReleaseRoot, ...] = RELEASE_ROOTS
) -> frozenset[int]:
    """Return the allowed archive modes for an owned file."""

    exact = _exact_by_path(roots).get(path)
    if exact is not None:
        assert exact.mode is not None
        return frozenset({0o755 if exact.mode == "100755" else 0o644})
    return (
        frozenset({0o644, 0o755})
        if _tree_owner(path, roots) is not None
        else frozenset()
    )


def release_directory(
    path: PurePosixPath, roots: tuple[ReleaseRoot, ...] = RELEASE_ROOTS
) -> bool:
    """Return whether an archive directory is owned or an owned-path ancestor."""

    exact_by_path = _exact_by_path(roots)
    tree_roots = _tree_roots(roots)
    if path in exact_by_path:
        return False
    return any(
        path == root.path
        or path.is_relative_to(root.path)
        or root.path.is_relative_to(path)
        for root in tree_roots
    ) or any(
        path != root.path and root.path.is_relative_to(path)
        for root in exact_by_path.values()
    )
