"""Tests for hooks/review-gate.py.

The silent cases carry the weight: a Stop gate that blocked on the default
branch, a detached HEAD or a pause request would trap the user.
"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from conftest import run_git

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "review-gate.py"

_spec = importlib.util.spec_from_file_location("review_gate", HOOK)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
gate.load_recorder()
recorder = gate.load_script("review_gate_record")


@pytest.fixture
def repo(git_repo):
    run_git(git_repo, "checkout", "-qb", "feature")
    return git_repo


def missing(cwd):
    state = gate.branch_state(cwd)
    if not state:
        return []
    return gate.missing(state, gate.branch_events(state[2], state[0]))


def commit(repo, name):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(name)
    run_git(repo, "add", "-f", name)
    run_git(repo, "commit", "-qm", name)


def log_lines(repo):
    return (repo / ".git" / "review-gate.log").read_text().splitlines()


def hook(payload, repo, monkeypatch, capsys) -> dict | None:
    payload = {"cwd": str(repo), "session_id": "s", **payload}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["review-gate.py"])
    gate.main()
    text = capsys.readouterr().out.strip()
    return json.loads(text) if text else None


@pytest.fixture
def stop(repo, monkeypatch, capsys):
    session = uuid.uuid4().hex  # claim markers live in the shared temp dir

    def call(**extra):
        return hook(
            {"hook_event_name": "Stop", "session_id": session, **extra},
            repo,
            monkeypatch,
            capsys,
        )

    return call


def test_record_appends_branch_kind_sha(repo):
    gate.record(repo, "simplify")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True)
    assert log_lines(repo) == [f"feature\tsimplify\t{head.strip()}"]


def test_required_kinds_code_and_prose():
    assert gate.required_kinds(["a.py"]) == ("code-review", "simplify")
    assert gate.required_kinds(["p.tex", "README.md"]) == (
        "narrative-review",
        "results-review",
    )
    assert gate.required_kinds(["README.md"]) == ()


def test_missing_none_when_both_recorded_in_order(repo):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert missing(repo) == []


def test_missing_simplify_before_code_review_counts_as_missing(repo):
    commit(repo, "a.py")
    gate.record(repo, "simplify")
    gate.record(repo, "code-review")
    assert missing(repo) == ["simplify"]


def test_records_before_last_handoff_do_not_count(repo):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    gate.record(repo, "handoff")
    assert missing(repo) == ["code-review", "simplify"]


def test_skill_post_hook_records_code_review(repo, monkeypatch, capsys):
    for skill in ("code-review:code-review", "simplify", "other"):
        hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Skill",
                "tool_input": {"skill": skill},
            },
            repo,
            monkeypatch,
            capsys,
        )
    assert [ln.split("\t")[1] for ln in log_lines(repo)] == ["code-review", "simplify"]


def test_not_a_repo_missing_empty(tmp_path):
    assert missing(tmp_path) == []


def test_docs_superpowers_only_branch_requires_nothing(repo):
    commit(repo, "docs/superpowers/plan.py")
    assert missing(repo) == []


def test_no_default_branch_passes(repo):
    commit(repo, "a.py")
    run_git(repo, "branch", "-m", "main", "trunk")
    assert missing(repo) == []


def test_detached_head_passes(repo):
    commit(repo, "a.py")
    run_git(repo, "checkout", "-q", "--detach")
    assert missing(repo) == []


def test_records_are_scoped_per_branch(repo):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    run_git(repo, "checkout", "-qb", "other", "main")
    commit(repo, "b.py")
    assert missing(repo) == ["code-review", "simplify"]
    gate.record(repo, "handoff")
    run_git(repo, "checkout", "-q", "feature")
    assert missing(repo) == []


def test_bare_code_review_alias_records(repo, monkeypatch, capsys):
    hook(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Skill",
            "tool_input": {"skill": "code-review"},
        },
        repo,
        monkeypatch,
        capsys,
    )
    assert log_lines(repo)[0].split("\t")[1] == "code-review"


def test_block_reason_has_escape_clause(repo, stop):
    commit(repo, "a.py")
    reason = stop()["reason"]
    assert "say so in one line and stop" in reason


def test_stop_active_with_complete_records_records_handoff(repo, stop):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop(stop_hook_active=True) is None
    assert log_lines(repo)[-1].split("\t")[1] == "handoff"


def test_new_commits_do_not_reblock_within_a_cycle(repo, stop):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    commit(repo, "b.py")
    assert stop() is None


def test_next_cycle_blocks_once_after_handoff(repo, stop):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None
    commit(repo, "b.py")
    assert stop()["decision"] == "block"
    commit(repo, "c.py")
    assert stop() is None


def test_no_handoff_appended_when_nothing_required(repo, stop):
    commit(repo, "notes.md")
    assert stop() is None
    assert not (repo / ".git" / "review-gate.log").exists()


def test_unknown_kind_exits_2(repo):
    with pytest.raises(SystemExit) as exc:
        recorder.main(["-C", str(repo), "bogus"])
    assert exc.value.code == 2


def test_recorder_records_in_the_dir_given_by_C(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # not a repo: only -C can find one
    assert recorder.main(["-C", str(repo), "simplify"]) == 0
    assert log_lines(repo)[0].split("\t")[:2] == ["feature", "simplify"]


def test_stop_blocks_once_when_missing(repo, stop):
    commit(repo, "a.py")
    reply = stop()
    assert reply["decision"] == "block"
    assert "code-review" in reply["reason"] and "simplify" in reply["reason"]
    assert stop() is None


def test_stop_active_passes(repo, stop):
    commit(repo, "a.py")
    assert stop(stop_hook_active=True) is None


def test_stop_on_default_branch_passes(git_repo, monkeypatch, capsys):
    commit(git_repo, "a.py")
    assert hook({"hook_event_name": "Stop"}, git_repo, monkeypatch, capsys) is None


def test_stop_records_handoff_when_complete(repo, stop):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None
    assert log_lines(repo)[-1].split("\t")[1] == "handoff"


def test_follow_up_after_handoff_blocks_again(repo, stop):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    stop()
    commit(repo, "b.py")
    assert stop()["decision"] == "block"


def test_subagent_stop_passes(repo, stop):
    commit(repo, "a.py")
    assert stop(agent_id="a1") is None


def test_stop_after_handoff_at_same_head_passes(repo, stop):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None
    assert stop() is None  # nothing changed since the hand-off
    commit(repo, "b.py")
    assert stop()["decision"] == "block"


def test_malformed_log_line_does_not_disable_the_gate(repo):
    commit(repo, "a.py")
    log = repo / ".git" / "review-gate.log"
    log.write_text("garbage\nfeature\tcode-review\n")
    assert missing(repo) == ["code-review", "simplify"]


def skill_call(repo, monkeypatch, capsys, skill, **tool_input):
    hook(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Skill",
            "tool_input": {"skill": skill, **tool_input},
        },
        repo,
        monkeypatch,
        capsys,
    )


@pytest.mark.parametrize(
    ("tool_input", "recorded"),
    [
        ({"args": "low"}, False),
        ({"args": "medium src/"}, False),
        ({"args": "high"}, True),
        ({"args": "xhigh 12"}, True),
        ({"args": "max"}, True),
        ({"args": "ultra"}, True),
        ({"args": ""}, True),
        ({"args": "123"}, True),
        ({"args": "--comment"}, True),
        ({"args": "src/"}, True),
        ({"args": "medium"}, False),
        ({}, True),
    ],
)
def test_code_review_refuses_only_low_and_medium_effort(
    repo, monkeypatch, capsys, tool_input, recorded
):
    skill_call(repo, monkeypatch, capsys, "code-review", **tool_input)
    log = repo / ".git" / "review-gate.log"
    assert log.exists() == recorded


@pytest.mark.parametrize(("args", "recorded"), [("low", False), ("high", True)])
def test_plugin_code_review_applies_the_effort_check(
    repo, monkeypatch, capsys, args, recorded
):
    skill_call(repo, monkeypatch, capsys, "code-review:code-review", args=args)
    assert (repo / ".git" / "review-gate.log").exists() == recorded


def test_broken_recorder_script_exits_silently(repo, monkeypatch, capsys):
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copy(gate.SCRIPTS / "gitutil.py", scripts)
    (scripts / "review_gate_record.py").write_text("def (:\n")
    monkeypatch.setattr(gate, "SCRIPTS", scripts)
    assert hook({"hook_event_name": "Stop"}, repo, monkeypatch, capsys) is None


def test_dirty_worktree_at_the_handed_off_head_blocks_once(repo, stop):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None  # hand-off logged
    (repo / "a.py").write_text("edited")
    assert stop()["decision"] == "block"
    assert stop() is None


def test_dirty_but_unchanged_since_handoff_passes(repo, stop):
    commit(repo, "a.py")
    (repo / "a.py").write_text("edited before review")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None  # hand-off logged with the dirty state
    # The cycle now has no reviews, so only the fingerprint match passes.
    assert stop() is None


def test_untracked_file_does_not_block_after_handoff(repo, stop):
    commit(repo, "a.py")
    gate.record(repo, "code-review")
    gate.record(repo, "simplify")
    assert stop() is None
    (repo / "notes.txt").write_text("x")
    assert stop() is None


def test_missing_recorder_script_exits_silently(repo, monkeypatch, capsys):
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copy(gate.SCRIPTS / "gitutil.py", scripts)
    monkeypatch.setattr(gate, "SCRIPTS", scripts)
    assert hook({"hook_event_name": "Stop"}, repo, monkeypatch, capsys) is None


def test_simplify_records_whatever_its_args(repo, monkeypatch, capsys):
    skill_call(repo, monkeypatch, capsys, "simplify", args="low")
    assert log_lines(repo)[0].split("\t")[1] == "simplify"
