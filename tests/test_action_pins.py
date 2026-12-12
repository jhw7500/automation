#!/usr/bin/env python3
"""Immutable reference checks for actions used by managed workflows."""

from pathlib import Path
import re
import sys
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.prepare_workflow_rollout import CHECKOUT_SHA as FLEET_CHECKOUT_SHA
from scripts.verify_workflow_release import CHECKOUT_ACTION, CLAUDE_CODE_ACTION


CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
CACHE_SHA = "55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
SETUP_PYTHON_SHA = "5fda3b95a4ea91299a34e894583c3862153e4b97"
OPENCODE_VERSION = "1.18.17"
OPENCODE_ARCHIVE_SHA256 = (
    "3f14a4c61c7f6b0d3b6d933d1d212e64e19683eba6fa453ad98e46303afe144a"
)
MANAGED_WORKFLOW_ROOTS = (
    ROOT / ".github" / "workflows",
    ROOT / "examples" / "baseline-workflows" / ".github" / "workflows",
)


def workflow_paths() -> list[Path]:
    return sorted(
        path
        for directory in MANAGED_WORKFLOW_ROOTS
        for path in directory.glob("*.y*ml")
    )


class ActionPinsTest(unittest.TestCase):
    def test_release_and_fleet_gates_use_the_source_checkout_pin(self) -> None:
        self.assertEqual(CHECKOUT_SHA, FLEET_CHECKOUT_SHA)
        self.assertEqual(f"actions/checkout@{CHECKOUT_SHA}", CHECKOUT_ACTION)

    def test_all_managed_checkout_references_use_the_approved_sha(self) -> None:
        references: list[tuple[Path, int, str]] = []
        offenders: list[str] = []
        pattern = re.compile(r"uses:\s*['\"]?actions/checkout@([^'\"\s]+)")

        for path in workflow_paths():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                match = pattern.search(line)
                if match is None:
                    continue
                ref = match.group(1)
                references.append((path, lineno, ref))
                if ref != CHECKOUT_SHA:
                    relative = path.relative_to(ROOT)
                    offenders.append(f"{relative}:{lineno}: {ref}")

        self.assertGreater(len(references), 0, "no managed checkout references found")
        self.assertEqual([], offenders)

    def test_fleet_tool_ci_uses_the_approved_setup_python_sha(self) -> None:
        workflow = yaml.load(
            (ROOT / ".github/workflows/test-fleet-tools.yml").read_text(
                encoding="utf-8"
            ),
            Loader=yaml.BaseLoader,
        )
        references = [
            step["uses"]
            for step in workflow["jobs"]["pytest"]["steps"]
            if step.get("uses", "").startswith("actions/setup-python@")
        ]

        self.assertEqual([f"actions/setup-python@{SETUP_PYTHON_SHA}"], references)

    def test_fleet_tool_ci_locks_the_setup_python_runtime_after_install(self) -> None:
        workflow = yaml.load(
            (ROOT / ".github/workflows/test-fleet-tools.yml").read_text(
                encoding="utf-8"
            ),
            Loader=yaml.BaseLoader,
        )
        steps = {
            step.get("name"): step
            for step in workflow["jobs"]["pytest"]["steps"]
        }
        script = steps["Install test dependencies"]["run"]

        install = "python -m pip install pytest PyYAML"
        recursive_lock = 'sudo chmod -R go-w "$runtime"'
        self.assertIn(install, script)
        self.assertIn('"${RUNNER_TOOL_CACHE:?}"', script)
        self.assertIn('"$cache"/Python/*/x64', script)
        self.assertIn(recursive_lock, script)
        self.assertIn(
            'sudo chmod go-w /opt "$cache" "$cache/Python" "$(dirname "$runtime")"',
            script,
        )
        self.assertLess(script.index(install), script.index(recursive_lock))

    def test_managed_workflows_do_not_contain_empty_github_expressions(self) -> None:
        offenders: list[str] = []
        pattern = re.compile(r"\$\{\{\s*\}\}")
        for path in workflow_paths():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{lineno}")
        self.assertEqual([], offenders)

    def test_all_managed_claude_actions_use_the_approved_commit(self) -> None:
        references: list[tuple[Path, str, str]] = []
        for path in workflow_paths():
            workflow = yaml.load(
                path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
            )
            for job in workflow.get("jobs", {}).values():
                for step in job.get("steps", []):
                    uses = step.get("uses", "")
                    if isinstance(uses, str) and uses.lower().startswith(
                        "anthropics/claude-code-action@"
                    ):
                        references.append((path, step.get("name"), uses))

        self.assertEqual(
            [
                (
                    ROOT / ".github/workflows/claude-code-review.yml",
                    "Run Claude Code Review",
                    CLAUDE_CODE_ACTION,
                ),
                (
                    ROOT / ".github/workflows/claude.yml",
                    "Run Claude Code",
                    CLAUDE_CODE_ACTION,
                ),
            ],
            references,
        )

    def test_claude_router_uses_only_repository_local_fallback_targets(self) -> None:
        workflow = yaml.load(
            (ROOT / ".github/workflows/claude.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )

        self.assertEqual(
            "$/.github/actions/claude-rollout-fallback",
            workflow["jobs"]["classify-request"]["steps"][0]["uses"],
        )
        self.assertEqual(
            "$/.github/workflows/claude-code-review.yml",
            workflow["jobs"]["managed-rollout-review"]["uses"],
        )

    def test_manual_claude_path_exposes_full_output_behind_a_repository_variable(
        self,
    ) -> None:
        """The manual @claude path must be diagnosable without defaulting to on.

        `claude.yml` receives the trigger comment as its prompt and pins no
        allowed-tools list, so its output is not equivalent to the review path's.
        Gate it on the repository debug variables this repository already uses,
        so a failure can be reproduced on demand while staying off by default.
        """

        workflow = yaml.load(
            (ROOT / ".github/workflows/claude.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        steps = [
            step
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if str(step.get("uses", "")).startswith("anthropics/claude-code-action@")
        ]
        self.assertEqual(1, len(steps))
        self.assertEqual(
            "${{ vars.CLAUDE_DEBUG == 'true' "
            "|| vars.ACTIONS_STEP_DEBUG == 'true' }}",
            steps[0].get("with", {}).get("show_full_output"),
        )

    def test_opencode_workflows_pin_cli_archive_and_cache_action(self) -> None:
        for filename, job_name, run_name in (
            ("opencode.yml", "opencode", "Run opencode"),
            ("opencode-auto-review.yml", "opencode-review", "Run OpenCode PR review"),
        ):
            with self.subTest(workflow=filename):
                path = ROOT / ".github" / "workflows" / filename
                text = path.read_text(encoding="utf-8")
                workflow = yaml.load(text, Loader=yaml.BaseLoader)
                job = workflow["jobs"][job_name]
                self.assertNotIn("anomalyco/opencode/github@", text)
                self.assertEqual(OPENCODE_VERSION, job["env"]["OPENCODE_VERSION"])
                self.assertEqual(
                    OPENCODE_ARCHIVE_SHA256,
                    job["env"]["OPENCODE_ARCHIVE_SHA256"],
                )
                cache_step = next(
                    step
                    for step in job["steps"]
                    if step.get("name") == "Cache pinned OpenCode CLI archive"
                )
                self.assertEqual(f"actions/cache@{CACHE_SHA}", cache_step["uses"])
                self.assertIn(
                    'releases/download/v${OPENCODE_VERSION}/opencode-linux-x64.tar.gz',
                    text,
                )
                self.assertIn("sha256sum --check -", text)
                self.assertIn('"$install_dir/opencode" --version', text)
                run_step = next(
                    step for step in job["steps"] if step.get("name") == run_name
                )
                if filename == "opencode-auto-review.yml":
                    self.assertNotIn("opencode github run", run_step["run"])
                    self.assertIn(
                        'opencode run --model "$REVIEW_MODEL" '
                        '--format json "$@"',
                        run_step["run"],
                    )
                    self.assertNotIn("--file", run_step["run"])
                    self.assertIn(
                        'python3 - "$initial_prompt" review-full.diff review-scope.json',
                        run_step["run"],
                    )
                    self.assertIn(
                        'run_opencode "$initial_prompt" "$RUNNER_TEMP/opencode-review.jsonl"',
                        run_step["run"],
                    )
                    self.assertEqual(1, run_step["run"].count("env -i"))
                    self.assertEqual(3, run_step["run"].count("run_opencode"))
                    self.assertEqual("true", run_step["env"]["OPENCODE_PURE"])
                    self.assertEqual(
                        "true", run_step["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"]
                    )
                    self.assertFalse(
                        {"GITHUB_TOKEN", "GH_TOKEN", "USE_GITHUB_TOKEN"}
                        & set(run_step["env"])
                    )
                else:
                    self.assertEqual("opencode github run", run_step["run"])
                    self.assertEqual("true", run_step["env"]["USE_GITHUB_TOKEN"])
                    self.assertEqual(
                        "${{ needs.check-enabled.outputs.model }}",
                        run_step["env"]["MODEL"],
                    )


if __name__ == "__main__":
    unittest.main()
