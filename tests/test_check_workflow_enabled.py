"""Exercise the config gate in a consumer workspace, with and without yq."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "opencode-auto-review"


@pytest.fixture(params=["yq", "fallback"])
def command_path(tmp_path, request):
    path = tmp_path / "bin"
    path.mkdir()
    for command in ("awk", "grep", "sed", "tr"):
        path.joinpath(command).symlink_to(shutil.which(command))
    if request.param == "yq":
        yq = shutil.which("yq")
        if yq is None:
            pytest.skip("Mike Farah yq is not installed")
        path.joinpath("yq").symlink_to(yq)
    return path


def _run_check(tmp_path, command_path, contents, force_run="false"):
    action = yaml.load(
        (ROOT / ".github/actions/check-workflow-enabled/action.yml").read_bytes(),
        Loader=yaml.BaseLoader,
    )
    step = action["runs"]["steps"][0]
    inputs = {"${{ inputs.workflow-name }}": WORKFLOW, "${{ inputs.force-run }}": force_run}
    script = step["run"]
    for expression, value in inputs.items():
        script = script.replace(expression, value)

    if contents is not None:
        settings = tmp_path / ".github/workflow-config.yml"
        settings.parent.mkdir()
        settings.write_text(contents, encoding="utf-8")
    output = tmp_path / "github-output"
    environment = {
        "PATH": str(command_path),
        "GITHUB_OUTPUT": str(output),
        **{key: inputs.get(value, value) for key, value in step.get("env", {}).items()},
    }
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    return output.read_text(encoding="utf-8"), result.stdout


@pytest.mark.parametrize(
    ("contents", "enabled", "config"),
    [
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    enabled: false\n",
            "false", {"enabled": False}, id="explicitly-disabled",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    enabled: true\n",
            "true", {"enabled": True}, id="explicitly-enabled",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    enabled: False\n",
            "false", {"enabled": False}, id="yaml-false-spelling",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    enabled: TRUE\n",
            "true", {"enabled": True}, id="yaml-true-spelling",
        ),
        pytest.param(
            'workflows:\n  opencode-auto-review:\n    enabled: "false"\n',
            "false", {"enabled": "false"}, id="quoted-false",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    description: Review\n"
            "  gemini-auto-review:\n    enabled: false\n",
            "true", {"description": "Review"}, id="missing-flag-before-disabled-sibling",
        ),
        pytest.param(
            "workflows:\n  gemini-auto-review:\n    enabled: false\n"
            "other:\n  opencode-auto-review:\n    enabled: false\n",
            "true", {}, id="missing-workflow",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    description: Review\n"
            + "    # configuration note\n" * 6
            + "    enabled: false  # disabled in this repository\n",
            "false", {"description": "Review", "enabled": False}, id="comments-before-flag",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    options:\n      enabled: false\n",
            "true", {"options": {"enabled": False}}, id="nested-flag-is-not-workflow-flag",
        ),
        pytest.param(
            "workflows:\n  opencode-auto-review:\n    enabled: null\n",
            "true", {"enabled": None}, id="explicit-null-defaults-to-enabled",
        ),
    ],
)
def test_check_workflow_enabled(tmp_path, command_path, contents, enabled, config):
    output, stdout = _run_check(tmp_path, command_path, contents)
    flag, config_output = output.split("\nconfig<<EOF\n")
    assert flag == f"enabled={enabled}"
    notice = "is enabled" if enabled == "true" else "is disabled in config"
    assert f"::notice::Workflow '{WORKFLOW}' {notice}\n" in stdout
    assert config_output.endswith("\nEOF\n")
    assert json.loads(config_output.removesuffix("\nEOF\n")) == (
        config if (command_path / "yq").exists() else {}
    )


def test_force_run_overrides_disabled_setting(tmp_path, command_path):
    output, stdout = _run_check(
        tmp_path,
        command_path,
        "workflows:\n  opencode-auto-review:\n    enabled: false\n",
        force_run="true",
    )
    assert output == "enabled=true\nconfig={}\n"
    assert "::notice::Workflow forced to run" in stdout


def test_missing_config_defaults_to_enabled(tmp_path, command_path):
    output, stdout = _run_check(tmp_path, command_path, None)
    assert output == "enabled=true\nconfig={}\n"
    assert "Config file not found, defaulting to enabled" in stdout
