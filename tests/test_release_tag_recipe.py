"""Run the documented tag publication against a local remote. The release verifier is a stub that logs its call."""
import os
from pathlib import Path
import subprocess

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs/workflow-fleet-rollout.md"
TAG = "v9.1"
PUBLIC = "https://github.com/jhw7500/automation"
VERIFY = "-m scripts.verify_workflow_release --ref v9.1 --expected-commit"


def git(path, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                          cwd=path, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def publish(tmp_path):
    origin, checkout, tools = tmp_path / "origin.git", tmp_path / "checkout", tmp_path / "bin"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    git(checkout, "switch", "-q", "-c", "main")
    git(checkout, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "release")
    git(checkout, "push", "-q", "origin", "main")
    tools.mkdir()
    (tools / "python3").write_text(f'#!/bin/sh\necho "$@" >>"{tmp_path}/calls"\nexit "${{VERIFY_RC:-0}}"\n')
    (tools / "python3").chmod(0o755)
    section = DOC.read_text(encoding="utf-8").split("### Publish the tag of a release\n", 1)[1]
    block = section.split("```bash\n", 1)[1].split("```\n", 1)[0]

    def run(sha=None, rc="0"):
        script = block.replace("v<major>.<minor>", TAG)
        script = script.replace("<40-character-merge-commit>", sha or git(checkout, "rev-parse", "HEAD"))
        assert "<" not in script and script.count(PUBLIC) == 1
        script = script.replace(PUBLIC, str(origin).removesuffix(".git"))
        done = subprocess.run(["bash", "-c", script], cwd=checkout, capture_output=True, text=True,
                              env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "VERIFY_RC": rc})
        calls = tmp_path / "calls"
        return done.returncode, calls.read_text().splitlines() if calls.exists() else []

    return run, origin, checkout


def test_the_recipe_publishes_one_annotated_tag_and_verifies_it_twice(publish):
    run, origin, checkout = publish
    sha = git(checkout, "rev-parse", "HEAD")
    assert run() == (0, [f"{VERIFY} {sha} --commit-only", f"{VERIFY} {sha} --remote origin"])
    assert git(origin, "cat-file", "-t", TAG) == "tag"
    assert git(origin, "rev-parse", f"{TAG}^{{commit}}") == sha


def test_the_push_carries_no_other_local_tag(publish):
    run, origin, checkout = publish
    git(checkout, "config", "push.followTags", "true")
    git(checkout, "tag", "--annotate", "--no-sign", "-m", "left over", "v9.0")
    assert run()[0] == 0
    assert git(origin, "tag") == TAG


@pytest.mark.parametrize("problem", ["other origin", "other push address", "rewritten fetch address",
                                     "short stored address", "other checkout", "dirty checkout", "main moved",
                                     "tag exists", "bad release"])
def test_the_recipe_stops_before_it_writes(publish, tmp_path, problem):
    run, origin, checkout = publish
    sha, rc = git(checkout, "rev-parse", "HEAD"), "0"
    if problem in ("other origin", "other push address"):
        # Only one of the two addresses is wrong, so each check must stop on its own.
        git(tmp_path, "clone", "-q", "--bare", str(origin), str(tmp_path / "other.git"))
        wrong, right = str(tmp_path / "other.git"), str(origin)
        fetch, push = (wrong, right) if problem == "other origin" else (right, wrong)
        git(checkout, "remote", "set-url", "origin", fetch)
        git(checkout, "remote", "set-url", "--push", "origin", push)
    elif problem == "rewritten fetch address":
        # The stored address stays right, and only reads go to the copy.
        git(tmp_path, "clone", "-q", "--bare", str(origin), str(tmp_path / "other.git"))
        git(checkout, "config", f"url.{tmp_path}/other.git.insteadOf", str(origin))
        git(checkout, "config", f"url.{origin}.pushInsteadOf", str(origin))
    elif problem == "short stored address":
        # Git reads and pushes the right place, but the last verification accepts only the stored public address.
        git(checkout, "config", f"url.{origin}.insteadOf", "short:origin")
        git(checkout, "remote", "set-url", "origin", "short:origin")
    elif problem == "other checkout":
        git(checkout, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "local")
    elif problem == "dirty checkout":
        (checkout / "new").touch()
    elif problem == "main moved":
        other = git(origin, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "next")
        git(origin, "update-ref", "refs/heads/main", other)
    elif problem == "tag exists":
        git(origin, "tag", TAG)
    else:
        rc = "1"
    before = git(origin, "for-each-ref")
    code, calls = run(sha, rc)
    assert code != 0
    assert calls == ([f"{VERIFY} {sha} --commit-only"] if problem == "bad release" else [])
    assert git(origin, "for-each-ref") == before
    assert git(checkout, "tag") == ""


@pytest.mark.parametrize("push_setting", ["", "+refs/tags/*:refs/tags/*"])
def test_the_push_never_replaces_a_tag_that_appeared_meanwhile(publish, tmp_path, push_setting):
    run, origin, checkout = publish
    if push_setting:
        git(checkout, "config", "remote.origin.push", push_setting)
    # The first verification runs after the tag was read. Let another writer take the name there.
    tool = tmp_path / "bin/python3"
    tool.write_text(tool.read_text().replace("exit ", f'git -C "{origin}" tag {TAG} main\nexit '))
    code, calls = run()
    assert code != 0 and len(calls) == 1
    assert git(origin, "cat-file", "-t", TAG) == "commit"
