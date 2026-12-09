"""Tests for scripts/release_check.py.

Check runs are fed as the JSON lines the workflow saves from
`gh api .../check-runs`, so no test talks to GitHub or publishes anything.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import release_check
import yaml

REQUIRED = release_check.REQUIRED_CHECKS


def git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A repo whose `main` holds version 1.2.3, plus a commit off main."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
    git(root, "add", ".")
    git(root, "commit", "-qm", "release")
    git(root, "checkout", "-qb", "side")
    git(root, "commit", "-q", "--allow-empty", "-m", "unmerged")
    git(root, "checkout", "-q", "main")
    return root


def run(check_id, name, conclusion="success", status="completed", app="github-actions"):
    return {
        "id": check_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "app": {"slug": app},
    }


def passing():
    return [run(i, name) for i, name in enumerate(REQUIRED, start=1)]


def check(repo, tmp_path, runs, *, tag="v1.2.3", sha=None):
    path = tmp_path / "check-runs.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in runs))
    sha = sha or git(repo, "rev-parse", "main")
    argv = ["--repo", str(repo), "--tag", tag, "--sha", sha, "--main", "main"]
    return release_check.main([*argv, "--check-runs", str(path)])


def test_eligible_when_version_ancestry_and_all_checks_pass(repo, tmp_path, capsys):
    assert check(repo, tmp_path, passing()) == 0
    assert "eligible" in capsys.readouterr().out


@pytest.mark.parametrize("tag", ["v1.2.4", "1.2.3", "v1.2.3-rc1"])
def test_tag_must_match_package_version(repo, tmp_path, tag, capsys):
    assert check(repo, tmp_path, passing(), tag=tag) == 1
    assert "package version v1.2.3" in capsys.readouterr().err


def test_tagged_commit_must_be_on_main(repo, tmp_path, capsys):
    side = git(repo, "rev-parse", "side")
    assert check(repo, tmp_path, passing(), sha=side) == 1
    assert "not an ancestor of main" in capsys.readouterr().err


@pytest.mark.parametrize(
    "replacement",
    [
        {"conclusion": "failure"},
        {"conclusion": "skipped"},
        {"conclusion": "cancelled"},
        {"status": "in_progress", "conclusion": None},
        {"status": "queued", "conclusion": None},
    ],
)
def test_a_required_check_that_did_not_succeed_blocks(
    repo, tmp_path, replacement, capsys
):
    runs = passing()
    runs[0].update(replacement)
    assert check(repo, tmp_path, runs) == 1
    assert REQUIRED[0] in capsys.readouterr().err


@pytest.mark.parametrize("missing", REQUIRED)
def test_a_missing_required_check_blocks(repo, tmp_path, missing, capsys):
    runs = [r for r in passing() if r["name"] != missing]
    assert check(repo, tmp_path, runs) == 1
    assert f"{missing}: missing" in capsys.readouterr().err


def test_a_same_named_check_from_another_app_does_not_count(repo, tmp_path):
    runs = [r for r in passing() if r["name"] != "quality"]
    runs.append(run(99, "quality", app="some-other-app"))
    assert check(repo, tmp_path, runs) == 1


def test_the_latest_attempt_of_a_check_decides(repo, tmp_path):
    # A rerun gets a new, higher id; a stale success must not outvote it.
    rerun_failed = [*passing(), run(50, "quality", conclusion="failure")]
    assert check(repo, tmp_path, rerun_failed) == 1
    rerun_passed = [run(0, "quality", conclusion="failure"), *passing()]
    assert check(repo, tmp_path, rerun_passed) == 0


def test_required_checks_match_the_workflow_job_names():
    # A CI rename would otherwise block every release, and only a tag push
    # would reveal it. PyYAML ships with pre-commit in the dev environment.
    workflow = Path(release_check.__file__).parents[1]
    jobs = yaml.safe_load(
        (workflow / ".github/workflows/test.yml").read_text(encoding="utf-8")
    )["jobs"]
    names = {f"test ({os})" for os in jobs["test"]["strategy"]["matrix"]["os"]}
    names.add(jobs["quality"].get("name", "quality"))
    assert names == set(REQUIRED)
