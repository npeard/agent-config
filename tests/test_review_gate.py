"""Tests for hooks/review-gate.py.

The silent cases carry the weight: a Stop gate that blocked on the default
branch, a detached HEAD or a pause request would trap the user.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from conftest import init_repo, run_git

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "review-gate.py"

_spec = importlib.util.spec_from_file_location("review_gate", HOOK)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
gitutil = gate.load_script("gitutil")
recorder = gate.load_script("review_gate_record")


@pytest.fixture
def repo(git_repo):
    run_git(git_repo, "checkout", "-qb", "feature")
    return git_repo


def snap(cwd):
    return recorder.snapshot(cwd, time.monotonic() + recorder.GIT_BUDGET)


def missing(cwd):
    current = snap(cwd)
    if not current or current.branch == current.default:
        return []
    return recorder.missing(
        recorder.required_kinds(current.changed, current.small),
        current,
        recorder.branch_events(current.git_dir, current.branch),
    )


def commit(repo, name, lines=recorder.SMALL_CHANGE_LINES + 1):
    """Commit a new file, by default one too long for the small-change path."""
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(f"{name}\n" * lines)
    run_git(repo, "add", "-f", name)
    run_git(repo, "commit", "-qm", name)


def log_lines(repo):
    return (repo / ".git" / "review-gate.log").read_text().splitlines()


def hook(payload, repo, monkeypatch, capsys, flags=()) -> dict | None:
    payload = {"cwd": str(repo), "session_id": "s", **payload}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["review-gate.py", *flags])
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


def log_text(repo):
    path = repo / ".git" / "review-gate.log"
    return path.read_text() if path.exists() else ""


@pytest.fixture
def prompt(repo, monkeypatch, capsys):
    def call(text="looks good, thanks", **extra):
        reply = hook(
            {"hook_event_name": "UserPromptSubmit", "prompt": text, **extra},
            repo,
            monkeypatch,
            capsys,
        )
        assert reply is None  # never blocks, never prints
        return log_text(repo)

    return call


def record(repo, kind, *, from_state=None):
    current = snap(repo)
    recorder.record(current, kind, from_state=from_state or current.state)


def review(repo):
    record(repo, "code-review")
    record(repo, "simplify")
    record(repo, "verify")


def test_required_kinds_code_and_prose():
    full = ("code-review", "simplify", "verify")
    assert recorder.required_kinds(["a.py"], small=False) == full
    assert recorder.required_kinds(["a.py"], small=True) == ("code-review", "verify")
    for small in (True, False):
        assert recorder.required_kinds(["p.tex", "README.md"], small) == (
            "narrative-review",
            "results-review",
        )
        assert recorder.required_kinds(["README.md"], small) == ()


def test_a_small_change_needs_one_review_and_a_verified_final_tree(repo, stop):
    commit(repo, "a.py", lines=3)
    assert missing(repo) == ["code-review", "verify"]
    with pytest.raises(ValueError, match="Verification"):
        record(repo, "verify")
    record(repo, "code-review")
    (repo / "a.py").write_text("fixed\n")  # acting on the findings
    assert missing(repo) == ["verify"]
    record(repo, "verify")
    assert missing(repo) == []
    assert stop() is None
    (repo / "a.py").write_text("edited after verification\n")
    assert missing(repo) == ["verify"]


def test_new_work_after_the_review_of_a_small_change_needs_another(repo):
    commit(repo, "a.py", lines=1)
    record(repo, "code-review")
    commit(repo, "fix.py", lines=recorder.FIX_LINES)
    assert missing(repo) == ["verify"]
    commit(repo, "b.py", lines=1)
    assert missing(repo) == ["code-review", "verify"]


def test_records_from_an_older_recorder_still_satisfy_the_gate(repo):
    """A project pinning an older release logs no size, and its verify needs
    the full sequence, while the machine-wide hook runs this checkout."""
    commit(repo, "a.py", lines=1)
    current = snap(repo)
    assert current.state.count(":") == 1
    for kind, state in (
        ("code-review", current.state),
        ("simplify", f"{current.state}>{current.state}"),
        ("verify", current.state),
    ):
        recorder.append(current.git_dir, current.branch, kind, state)
    assert missing(repo) == []
    (repo / "a.py").write_text("edited\n")
    assert missing(repo) == ["code-review", "verify"]


def test_a_moved_merge_base_needs_another_review(repo):
    commit(repo, "a.py", lines=1)
    record(repo, "code-review")
    run_git(repo, "checkout", "-q", "main")
    commit(repo, "upstream.py", lines=1)
    run_git(repo, "checkout", "-q", "feature")
    run_git(repo, "rebase", "-q", "main")
    assert missing(repo) == ["code-review", "verify"]


def test_verification_must_follow_the_review_of_a_small_change(repo):
    commit(repo, "a.py", lines=3)
    record(repo, "code-review")
    record(repo, "verify")
    record(repo, "code-review")
    assert missing(repo) == ["verify"]


def test_growing_past_the_limit_brings_back_the_full_review(repo):
    commit(repo, "a.py", lines=recorder.SMALL_CHANGE_LINES)
    record(repo, "code-review")
    record(repo, "verify")
    assert missing(repo) == []
    commit(repo, "b.py", lines=1)
    assert missing(repo) == list(recorder.CODE_REVIEWS)


@pytest.mark.parametrize("tracked", [True, False])
def test_only_code_outside_tests_counts_towards_the_limit(repo, tracked):
    many = recorder.SMALL_CHANGE_LINES + 1
    for name in ("tests/helpers.py", "pkg/test_a.py", "conftest.py", "data.csv"):
        commit(repo, name, lines=many)
    for name in ("test/runtests.jl", "web/a.spec.ts", "b_test.py"):
        commit(repo, name, lines=many)
    commit(repo, "a.py", lines=2)
    assert snap(repo).small
    (repo / "pkg" / "new.py").write_text("x\n" * many)
    if tracked:
        run_git(repo, "add", "-A")
    assert not snap(repo).small


def test_deleted_lines_count_towards_the_limit(git_repo):
    commit(git_repo, "old.py")
    run_git(git_repo, "checkout", "-qb", "feature")
    run_git(git_repo, "rm", "-q", "old.py")
    assert not snap(git_repo).small


@pytest.mark.parametrize("tracked", [True, False])
def test_a_file_above_the_hash_limit_is_not_small_and_not_read(
    repo, monkeypatch, tracked
):
    monkeypatch.setattr(recorder, "HASH_LIMIT", 10)
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail(f"read {self}"))
    (repo / "big.yaml").write_text("x" * 11)
    if tracked:
        run_git(repo, "add", "-A")
    assert not snap(repo).small


def test_an_unreadable_code_path_is_not_small(repo):
    (repo / "loop.py").symlink_to("loop.py")
    assert not snap(repo).small


def test_a_change_touching_a_report_is_never_small(repo):
    commit(repo, "a.py", lines=1)
    commit(repo, "report.typ", lines=1)
    assert not snap(repo).small


def test_missing_none_when_reviewed_simplified_and_verified(repo):
    commit(repo, "a.py")
    record(repo, "code-review")
    assert missing(repo) == ["simplify", "verify"]
    record(repo, "simplify")
    assert missing(repo) == ["verify"]
    record(repo, "verify")
    assert missing(repo) == []


def test_simplify_before_code_review_is_refused(repo):
    commit(repo, "a.py")
    with pytest.raises(ValueError, match="completed local review"):
        record(repo, "simplify")
    record(repo, "code-review")
    assert "simplify" in missing(repo)


def test_legacy_code_events_and_pr_reviews_do_not_count(repo):
    commit(repo, "a.py")
    current = snap(repo)
    head = current.state.split(":")[0]
    for kind, state in (
        ("code-review", head),
        ("simplify", head),
        ("pr-review", current.state),
    ):
        recorder.append(current.git_dir, current.branch, kind, state)
    assert missing(repo) == list(recorder.CODE_REVIEWS)
    with pytest.raises(ValueError, match="completed local review"):
        record(repo, "simplify", from_state=head)


def test_records_before_last_handoff_do_not_count(repo):
    commit(repo, "a.py")
    review(repo)
    record(repo, "handoff")
    assert missing(repo) == list(recorder.CODE_REVIEWS)


def test_claude_skill_launch_never_attests_completion(repo, monkeypatch, capsys):
    for args in ("high", "high 123", "high --comment"):
        skill_call(repo, monkeypatch, capsys, "code-review", args=args)
    skill_call(repo, monkeypatch, capsys, "code-review:code-review", args="high")
    skill_call(repo, monkeypatch, capsys, "simplify-changes")
    assert not log_text(repo)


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
    review(repo)
    run_git(repo, "checkout", "-qb", "other", "main")
    commit(repo, "b.py")
    assert missing(repo) == list(recorder.CODE_REVIEWS)
    with pytest.raises(ValueError, match="completed review"):
        record(repo, "handoff")
    run_git(repo, "checkout", "-q", "feature")
    assert missing(repo) == []


def test_new_commits_do_not_reblock_within_a_cycle(repo, stop):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    commit(repo, "b.py")
    assert stop() is None


def test_next_cycle_blocks_once_after_handoff(repo, stop, prompt):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    review(repo)
    assert stop() is None
    prompt()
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
    assert recorder.main(["-C", str(repo), "results-review"]) == 0
    assert log_lines(repo)[0].split("\t")[:2] == ["feature", "results-review"]


def test_stop_blocks_once_when_missing(repo, stop):
    commit(repo, "a.py")
    reply = stop()
    assert reply["decision"] == "block"
    assert "code-review" in reply["reason"] and "simplify" in reply["reason"]
    assert "say so in one line and stop" in reply["reason"]
    assert stop() is None


def test_block_is_traced_only_where_a_trace_file_opts_in(repo, monkeypatch, capsys):
    """The client-smoke observable: a block appends one line to an existing
    trace file, and a repo without one never gains it."""
    commit(repo, "a.py")
    trace = repo / ".git" / "agent-config-hook-trace"

    def block():
        # A fresh session each time, since a session is blocked only once.
        payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
        return hook(payload, repo, monkeypatch, capsys)["decision"]

    assert block() == "block"
    assert not trace.exists()
    trace.write_text("")
    assert block() == "block"
    assert trace.read_text() == "review-gate\tStop\tblock\n"


def test_unevaluable_block_is_traced(repo, monkeypatch, capsys):
    """The cannot-evaluate block is a block too: client-smoke must see it."""
    commit(repo, "a.py")
    (repo / ".git" / "agent-config-hook-trace").write_text("")

    def unreadable(*args):
        raise recorder.SnapshotError("boom")

    monkeypatch.setattr(recorder, "snapshot_of", unreadable)
    monkeypatch.setattr(gate, "load_script", lambda name: recorder)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, repo, monkeypatch, capsys)["decision"] == "block"
    trace = repo / ".git" / "agent-config-hook-trace"
    assert trace.read_text() == "review-gate\tStop\tblock-unevaluable\n"


def git_dir_probes(monkeypatch, stall=()):
    """Record every `rev-parse --absolute-git-dir` call; git commands holding
    every word of `stall` time out instead of running."""
    probes = []
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if cmd[0] == "git" and "--absolute-git-dir" in cmd:
            probes.append(cmd)
        if stall and cmd[0] == "git" and all(word in cmd for word in stall):
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return probes


def test_no_probe_after_a_git_timeout(tmp_path, monkeypatch, capsys):
    (tmp_path / ".git").write_text("gitdir: elsewhere\n")  # a worktree's file

    def stalled(cwd, deadline):
        raise subprocess.TimeoutExpired("git", 1)

    probes = git_dir_probes(monkeypatch)
    monkeypatch.setattr(recorder, "checkout", stalled)
    monkeypatch.setattr(gate, "load_script", lambda name: recorder)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, tmp_path, monkeypatch, capsys)["decision"] == "block"
    assert probes == []


def test_no_probe_when_the_branch_query_stalled_and_the_recorder_cannot_load(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / ".git").write_text("gitdir: elsewhere\n")  # a worktree's file
    real_load = gate.load_script

    def broken(name):
        if name == "review_gate_record":
            raise ImportError(name)
        return real_load(name)

    probes = git_dir_probes(monkeypatch, stall=("symbolic-ref", "HEAD"))
    monkeypatch.setattr(gate, "load_script", broken)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, tmp_path, monkeypatch, capsys)["decision"] == "block"
    assert probes == []


def test_trace_failure_never_costs_the_block(repo, monkeypatch, capsys):
    commit(repo, "a.py")

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(gate.hook_lib, "trace", broken)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, repo, monkeypatch, capsys)["decision"] == "block"


def test_unevaluable_block_is_traced_when_the_recorder_cannot_load(
    repo, monkeypatch, capsys
):
    commit(repo, "a.py")
    trace = repo / ".git" / "agent-config-hook-trace"
    trace.write_text("")

    def broken(name):
        raise ImportError(name)

    monkeypatch.setattr(gate, "load_script", broken)
    monkeypatch.setattr(gate, "on_feature_branch", lambda cwd: True)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, repo, monkeypatch, capsys)["decision"] == "block"
    assert trace.read_text() == "review-gate\tStop\tblock-unevaluable\n"


def test_stop_on_default_branch_passes(git_repo, monkeypatch, capsys):
    commit(git_repo, "a.py")
    assert hook({"hook_event_name": "Stop"}, git_repo, monkeypatch, capsys) is None


@pytest.mark.parametrize(
    ("reviewed", "active"), [(False, True), (True, True), (True, False)]
)
def test_stop_passes_when_active_or_complete(repo, stop, reviewed, active):
    commit(repo, "a.py")
    if reviewed:
        review(repo)
    assert stop(stop_hook_active=active) is None
    # Stop never logs a hand-off, whatever the reviews say.
    assert "handoff" not in log_text(repo)


def test_subagent_stop_passes(repo, stop):
    commit(repo, "a.py")
    assert stop(agent_id="a1") is None


@pytest.mark.parametrize("dirty", [False, True])
def test_stop_after_handoff_at_same_head_passes(repo, stop, prompt, dirty):
    commit(repo, "a.py")
    if dirty:  # the hand-off fingerprint then includes the uncommitted edit
        (repo / "a.py").write_text("edited before review")
    review(repo)
    prompt()
    assert stop() is None
    assert stop() is None  # nothing changed since the hand-off
    commit(repo, "b.py")
    assert stop()["decision"] == "block"


@pytest.mark.parametrize("event", ["Stop", "UserPromptSubmit"])
def test_git_timeout_is_not_a_silent_pass(repo, monkeypatch, capsys, event):
    commit(repo, "a.py")
    review(repo)
    real_run = subprocess.run

    def stalled(cmd, *args, **kwargs):
        if cmd[0] == "git":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", stalled)
    payload = {
        "cwd": str(repo),
        "hook_event_name": event,
        "prompt": "thanks",
        "session_id": uuid.uuid4().hex,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["review-gate.py"])
    gate.main()
    out, err = capsys.readouterr()
    assert "gate not evaluated" in err
    if event == "Stop":
        assert "could not read git state" in json.loads(out)["reason"]
    assert "handoff" not in log_text(repo)


def test_malformed_log_line_does_not_disable_the_gate(repo):
    commit(repo, "a.py")
    log = repo / ".git" / "review-gate.log"
    log.write_text("garbage\nfeature\tcode-review\n")
    assert missing(repo) == list(recorder.CODE_REVIEWS)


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


def test_dirty_worktree_at_the_handed_off_head_blocks_once(repo, stop, prompt):
    commit(repo, "a.py")
    review(repo)
    prompt()  # hand-off logged
    (repo / "a.py").write_text("edited")
    assert stop()["decision"] == "block"
    assert stop() is None


def test_untracked_code_invalidates_handoff(repo, stop, prompt):
    commit(repo, "a.py")
    review(repo)
    prompt()
    (repo / "b.py").write_text("x")
    assert stop()["decision"] == "block"


@pytest.mark.parametrize(
    "recorder_source", ["def (:\n", None], ids=["broken", "missing"]
)
def test_unloadable_recorder_script_is_not_a_silent_pass(
    repo, monkeypatch, capsys, recorder_source
):
    commit(repo, "a.py")
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copy(gate.SCRIPTS / "gitutil.py", scripts)
    if recorder_source:
        (scripts / "review_gate_record.py").write_text(recorder_source)
    monkeypatch.setattr(gate, "SCRIPTS", scripts)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    reply = hook(payload, repo, monkeypatch, capsys)
    assert "did not check" in reply["reason"]
    assert hook(payload, repo, monkeypatch, capsys) is None  # blocks once


@pytest.mark.parametrize("where", ["not-a-repo", "default-branch"])
def test_unloadable_recorder_passes_where_the_gate_does_not_apply(
    git_repo, tmp_path_factory, monkeypatch, capsys, where
):
    monkeypatch.setattr(gate, "SCRIPTS", tmp_path_factory.mktemp("no-recorder"))
    cwd = tmp_path_factory.mktemp("plain") if where == "not-a-repo" else git_repo
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert hook(payload, cwd, monkeypatch, capsys) is None


def test_failed_script_load_leaves_nothing_registered(tmp_path, monkeypatch):
    (tmp_path / "broken_script.py").write_text("def (:\n")
    monkeypatch.setattr(gate, "SCRIPTS", tmp_path)
    with pytest.raises(SyntaxError):
        gate.load_script("broken_script")
    assert "broken_script" not in sys.modules


def test_branch_changed_files_falls_back_to_remote_default(repo, tmp_path, monkeypatch):
    commit(repo, "a.py")
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "-q", "--bare", str(remote))
    run_git(repo, "remote", "add", "origin", str(remote))
    run_git(repo, "push", "-q", "origin", "main")
    run_git(repo, "remote", "set-head", "origin", "main")
    # origin/HEAD names main, but no local main exists to merge-base against.
    run_git(repo, "branch", "-m", "main", "renamed")
    run_git(repo, "checkout", "-qb", "feature2", "renamed")
    run_git(repo, "branch", "-D", "renamed")
    commit(repo, "b.py")
    assert gitutil_changed(repo) == ["b.py"]


def gitutil_changed(repo):
    return gitutil.branch_changed_files(repo, (), 5)


def test_progress_stop_with_complete_reviews_logs_no_handoff(repo, stop):
    commit(repo, "a.py")
    review(repo)
    assert stop() is None
    assert "handoff" not in log_text(repo)


def test_typed_prompt_after_complete_reviews_logs_handoff(repo, prompt):
    commit(repo, "a.py")
    review(repo)
    last = prompt().splitlines()[-1].split("\t")
    assert last[1] == "handoff"
    assert last[2].startswith(
        gitutil.git(repo, "rev-parse", "main", timeout=5, strict=False) + ":"
    )
    assert len(prompt().splitlines()) == len(log_text(repo).splitlines())  # once


@pytest.mark.parametrize(
    "text",
    [
        "<task-notification>done</task-notification>",
        "<system-reminder>x</system-reminder>",
        "<command-name>/foo</command-name>",
        "Base directory for this skill: /x",
        "",
    ],
)
def test_injected_prompt_logs_no_handoff(repo, prompt, text):
    commit(repo, "a.py")
    review(repo)
    assert "handoff" not in prompt(text)


def test_prompt_with_reviews_missing_logs_no_handoff(repo, prompt):
    commit(repo, "a.py")
    assert "handoff" not in prompt()


def test_prompt_in_subagent_or_on_default_branch_logs_nothing(
    repo, git_repo, prompt, monkeypatch, capsys
):
    commit(repo, "a.py")
    review(repo)
    assert "handoff" not in prompt(agent_id="a1")
    run_git(repo, "checkout", "-q", "main")
    assert "handoff" not in prompt()


def test_prompt_on_docs_only_branch_logs_nothing(repo, prompt):
    commit(repo, "notes.md")
    assert prompt() == ""


def test_follow_up_commit_after_handoff_blocks_once(repo, stop, prompt):
    commit(repo, "a.py")
    review(repo)
    prompt()
    commit(repo, "b.py")
    assert stop()["decision"] == "block"
    assert stop() is None


def test_recorder_handoff_matches_the_form_the_gate_compares(repo, prompt, capsys):
    commit(repo, "a.py")
    review(repo)
    recorder.main(["-C", str(repo), "handoff"])
    capsys.readouterr()
    before = log_text(repo)
    assert prompt() == before  # same state: the hook adds nothing


def test_rerun_reviews_then_new_commit_blocks(repo, stop, prompt):
    commit(repo, "a.py")
    review(repo)
    prompt()
    review(repo)  # rerun at the same state, the cycle must still close
    prompt()
    commit(repo, "b.py")
    assert stop()["decision"] == "block"


def test_stop_logs_a_handoff_only_under_the_codex_flag(repo, monkeypatch, capsys):
    commit(repo, "a.py")
    review(repo)
    stop_event = {"hook_event_name": "Stop"}
    assert hook(stop_event, repo, monkeypatch, capsys) is None
    assert "handoff" not in log_text(repo)
    assert hook(stop_event, repo, monkeypatch, capsys, ["--handoff-on-stop"]) is None
    assert log_text(repo).splitlines()[-1].split("\t")[1] == "handoff"
    commit(repo, "b.py")  # the next cycle then blocks as after a typed hand-off
    stop_event = {**stop_event, "session_id": uuid.uuid4().hex}
    assert hook(stop_event, repo, monkeypatch, capsys)["decision"] == "block"


def test_flagged_stop_with_reviews_missing_blocks_and_logs_no_handoff(
    repo, monkeypatch, capsys
):
    commit(repo, "a.py")
    reply = hook(
        {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex},
        repo,
        monkeypatch,
        capsys,
        ["--handoff-on-stop"],
    )
    assert reply["decision"] == "block"
    assert "handoff" not in log_text(repo)


def test_prompt_on_default_branch_never_loads_the_friction_script(
    repo, prompt, monkeypatch
):
    loaded = []
    real = gate.load_script
    monkeypatch.setattr(gate, "load_script", lambda n: loaded.append(n) or real(n))
    run_git(repo, "checkout", "-q", "main")
    prompt()
    assert "friction" not in loaded


def test_unloadable_friction_script_notes_it_on_stderr(repo, prompt, monkeypatch):
    commit(repo, "a.py")
    review(repo)
    real = gate.load_script

    def load(name):
        if name == "friction":
            raise SyntaxError("broken")
        return real(name)

    monkeypatch.setattr(gate, "load_script", load)
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    assert "handoff" not in prompt()  # raises if the failure escapes
    assert "friction script failed to load" in err.getvalue()


def test_staged_and_unstaged_edits_that_cancel_keep_the_reviewed_state(repo):
    # The state names the worktree content under review, so edits that leave
    # it unchanged are still covered by the earlier review.
    commit(repo, "a.py")
    current = snap(repo)
    committed = (repo / "a.py").read_text()
    (repo / "a.py").write_text("staged\n")
    run_git(repo, "add", "a.py")
    (repo / "a.py").write_text(committed)
    assert snap(repo).state == current.state
    record(repo, "code-review", from_state=current.state)


def test_committing_reviewed_content_keeps_the_gate_closed(repo, stop):
    commit(repo, "a.py")
    commit(repo, "large.py")  # so the edits below never make the change small
    (repo / "a.py").write_text("edited before review\n")
    (repo / "b.py").write_text("untracked before review\n")
    review(repo)
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "reviewed")
    assert missing(repo) == []
    assert stop() is None
    (repo / "a.py").write_text("edited after review\n")
    assert missing(repo) == list(recorder.CODE_REVIEWS)


def test_verification_covers_simplifications_and_later_edit_reopens_gate(repo, stop):
    commit(repo, "a.py")
    assert stop()["decision"] == "block"
    reviewed = snap(repo).state
    record(repo, "code-review", from_state=reviewed)
    (repo / "a.py").write_text("simplified\n")
    record(repo, "simplify", from_state=reviewed)
    assert missing(repo) == ["verify"]
    with pytest.raises(ValueError, match="Verification must cover"):
        record(repo, "verify", from_state=reviewed)
    record(repo, "verify")
    assert stop() is None
    (repo / "a.py").write_text("new edit\n")
    assert stop()["decision"] == "block"


def test_recording_commands_feed_both_host_handoffs(repo, monkeypatch, capsys, prompt):
    (repo / "new.py").write_text("untracked\n")
    path = Path(__file__).resolve().parent.parent / "scripts" / "review_gate_record.py"

    def cli(*args, returncode=0):
        result = subprocess.run(
            [sys.executable, str(path), *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == returncode, result.stderr
        return result.stdout.strip()

    snapshot = cli("snapshot")
    assert "+untracked" in cli("diff")
    cli("simplify-input", returncode=1)
    cli("code-review", returncode=1)
    cli("code-review", "--from", snapshot)
    assert cli("simplify-input") == snapshot
    cli("simplify", "--from", snapshot)
    cli("handoff", returncode=1)
    cli("verify", "--from", snapshot)
    assert "handoff" in prompt()

    (repo / "new.py").write_text("new untracked content\n")
    snapshot = cli("snapshot")
    cli("code-review", "--from", snapshot)
    cli("simplify", "--from", cli("simplify-input"))
    cli("verify", "--from", snapshot)
    assert (
        hook(
            {"hook_event_name": "Stop"},
            repo,
            monkeypatch,
            capsys,
            ["--handoff-on-stop"],
        )
        is None
    )
    assert log_lines(repo)[-1] == f"feature\thandoff\t{snapshot}"


def test_prompt_with_no_records_takes_no_snapshot(repo, prompt, monkeypatch):
    # Most prompts follow no review; the snapshot diffs every layer of the tree.
    commit(repo, "a.py")
    real = gate.load_script

    def load(name):
        module = real(name)
        if name == "review_gate_record":
            monkeypatch.setattr(
                module, "snapshot_of", lambda *args: pytest.fail("snapshot")
            )
        return module

    monkeypatch.setattr(gate, "load_script", load)
    assert prompt() == ""


FAKE_CODEX = """
import json, os, pathlib, sys
pathlib.Path(os.environ["FAKE_CODEX_ARGS"]).write_text(json.dumps(sys.argv[1:]))
if os.environ.get("FAKE_CODEX_TOUCH"):
    pathlib.Path(os.environ["FAKE_CODEX_TOUCH"]).write_text("edited by review")
sys.stdout.write(os.environ.get("FAKE_CODEX_STDOUT", ""))
sys.stderr.write(os.environ.get("FAKE_CODEX_STDERR", ""))
sys.exit(int(os.environ.get("FAKE_CODEX_EXIT", "0")))
"""
REVIEW_BODY = (
    "Reviewing the branch against main.\n"
    "Review comments:\n\n"
    "- [P1] Unchecked index -- a.py:3-4\n  The loop reads past the end.\n"
    "- [P2] Leaked handle -- a.py:9-9\n  The file is never closed.\n"
)


REAL_ONE_FINDING = (
    "The relaxed check changes the behavior for malformed names.\n\n"
    "Review comment:\n\n"
    "- [P1] Restore rejection of malformed procedure names -- scripts/x.py:192-192\n"
    "  A valid pin now reports `..` as an unknown procedure.\n"
)
REAL_CLEAN = (
    "Unknown procedure names now report a sorted list of tracked procedures. "
    "Targeted smoke checks passed.\n"
)


@pytest.fixture
def codex(tmp_path_factory, monkeypatch):
    """A fake `codex` on PATH and a reviewer role under CODEX_HOME; no test may
    reach the real CLI. Outside tmp_path, which holds the repo under review."""
    tmp_path = tmp_path_factory.mktemp("codex")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "fake_codex.py"
    script.write_text(FAKE_CODEX)
    launcher = bin_dir / "codex"
    launcher.write_text(f"#!{sys.executable}\n{FAKE_CODEX}")
    launcher.chmod(0o755)
    home = tmp_path / "codex-home"
    (home / "agents").mkdir(parents=True)
    (home / "agents" / "reviewer.toml").write_text(
        'name = "reviewer"\nmodel = "tier-model"\nmodel_reasoning_effort = "xhigh"\n'
    )
    args_file = tmp_path / "codex-args.json"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_ARGS", str(args_file))
    monkeypatch.setenv("FAKE_CODEX_STDOUT", REVIEW_BODY)

    def run(repo, capsys):
        code = recorder.main(["-C", str(repo), "review"])
        out = capsys.readouterr()
        called = json.loads(args_file.read_text()) if args_file.exists() else None
        return code, out.out, out.err, called

    return run


def test_codex_review_uses_the_reviewer_role_and_records_the_snapshot(
    repo, codex, capsys
):
    commit(repo, "a.py")
    commit(repo, "large.py")
    (repo / "a.py").write_text("unstaged edit\n")
    before = snap(repo).state
    code, _, _, called = codex(repo, capsys)
    assert code == 0
    assert called == [
        "review",
        "--base",
        "main",
        "-c",
        'model="tier-model"',
        "-c",
        'model_reasoning_effort="xhigh"',
    ]
    assert log_lines(repo)[-1] == f"feature\tcode-review\t{before}"
    assert missing(repo) == ["simplify", "verify"]


HINT_TAIL = "[P#] findings recognised in stdout (a hint only; the review is the file)"


def test_codex_review_prints_the_file_a_hint_and_an_instruction(repo, codex, capsys):
    commit(repo, "a.py")
    _, out, _, _ = codex(repo, capsys)
    saved = repo / ".git" / "codex-review.txt"
    assert saved.read_text() == REVIEW_BODY
    assert "Unchecked index" not in out and "loop reads" not in out
    assert out.splitlines() == [
        f"review output: {saved}",
        f"2 {HINT_TAIL}",
        "read the file and filter its findings before acting",
    ]


def test_a_transcript_on_stderr_repeating_the_findings_counts_once(
    repo, codex, capsys, monkeypatch
):
    commit(repo, "a.py")
    # codex 0.174 prints the final review to stdout and repeats it in a stderr transcript.
    monkeypatch.setenv("FAKE_CODEX_STDOUT", REAL_ONE_FINDING)
    monkeypatch.setenv("FAKE_CODEX_STDERR", "codex\n" + REAL_ONE_FINDING)
    _, out, _, _ = codex(repo, capsys)
    assert f"1 {HINT_TAIL}" in out
    saved = (repo / ".git" / "codex-review.txt").read_text()
    assert saved.count("Restore rejection") == 2  # both streams are still saved


@pytest.mark.parametrize("stdout", [REAL_CLEAN, ""])
def test_no_recognised_findings_is_never_reported_as_clean(
    repo, codex, capsys, monkeypatch, stdout
):
    commit(repo, "a.py")
    monkeypatch.setenv("FAKE_CODEX_STDOUT", stdout)
    code, out, _, _ = codex(repo, capsys)
    assert code == 0
    assert f"0 {HINT_TAIL}" in out
    assert "clean" not in out.lower() and "verdict" not in out
    assert "code-review" in log_text(repo)


def test_codex_sandbox_error_is_a_failed_review(repo, codex, capsys, monkeypatch):
    commit(repo, "a.py")
    monkeypatch.setenv("FAKE_CODEX_STDOUT", "")
    monkeypatch.setenv(
        "FAKE_CODEX_STDERR",
        "Error: failed to initialize in-process app-server client: "
        "Operation not permitted (os error 1)\n",
    )
    for exit_code in ("1", "0"):
        monkeypatch.setenv("FAKE_CODEX_EXIT", exit_code)
        code, out, err, _ = codex(repo, capsys)
        assert code == 1
        assert "sandbox" in err and "escalat" in err
        assert "findings" not in out
        assert "code-review" not in log_text(repo)


@pytest.mark.parametrize("failure", ["exit", "edit", "untracked"])
def test_codex_review_failures_record_nothing(
    repo, codex, capsys, monkeypatch, failure
):
    commit(repo, "a.py")
    if failure == "exit":
        monkeypatch.setenv("FAKE_CODEX_EXIT", "2")
    elif failure == "edit":
        monkeypatch.setenv("FAKE_CODEX_TOUCH", str(repo / "a.py"))
    else:
        (repo / "new.py").write_text("unseen by codex review --base\n")
    code, _, err, called = codex(repo, capsys)
    assert code == 1 and err
    assert "code-review" not in log_text(repo)
    if failure == "untracked":
        assert called is None and "git add -N" in err


def test_codex_review_without_a_reviewer_role_fails(
    repo, codex, capsys, tmp_path, monkeypatch
):
    commit(repo, "a.py")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nowhere"))
    code, _, err, called = codex(repo, capsys)
    assert code == 1 and "reviewer.toml" in err and called is None


def registered_commands():
    """The argv each host spawns for this hook, from the installers' own code."""
    import shlex

    import register_codex_hooks
    import register_hooks

    interpreter, args = register_hooks.command_for(HOOK.name)
    claude = [interpreter, *args]
    codex = register_codex_hooks.command_for(
        HOOK.parent.parent, HOOK.name, ("--handoff-on-stop",)
    )
    return {"claude": claude, "codex": shlex.split(codex)}


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_registered_command_blocks_an_unreviewed_stop(repo, host):
    # Run as the host does: no test sys.path, no PYTHONPATH.
    commit(repo, "a.py")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(repo),
        "session_id": uuid.uuid4().hex,
    }
    result = subprocess.run(
        registered_commands()[host],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=repo,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "block", result.stderr


def git_calls(monkeypatch):
    calls = []
    real_run = subprocess.run

    def counting(cmd, *args, **kwargs):
        if cmd[0] == "git":
            calls.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)
    return calls


def test_snapshot_git_calls_do_not_grow_with_untracked_files(repo, monkeypatch):
    commit(repo, "a.py")
    (repo / "u0.py").write_text("x")
    calls = git_calls(monkeypatch)
    snap(repo)
    few = len(calls)
    for index in range(1, 20):
        (repo / f"u{index}.py").write_text(str(index))
    calls.clear()
    current = snap(repo)
    assert len(calls) == few
    assert len(current.untracked) == 20


def objects_and_index(repo):
    git_dir = repo / ".git"
    objects = sorted(p for p in (git_dir / "objects").rglob("*") if p.is_file())
    return objects, (git_dir / "index").read_bytes()


def test_snapshot_writes_nothing_to_the_repo(repo):
    # A Stop that wrote each new content version into the object store would
    # cost a dataset's size in disk and time on every hand-off.
    commit(repo, "a.py")
    (repo / "a.py").write_text("edited\n")
    (repo / "data.bin").write_bytes(os.urandom(1 << 16))
    before = objects_and_index(repo)
    snap(repo)
    assert objects_and_index(repo) == before


@pytest.fixture
def over_limit_data(repo, monkeypatch):
    """A committed repo plus an untracked file too large to hash."""
    commit(repo, "a.py")
    data = repo / "data.bin"
    data.write_bytes(b"x" * 100)
    monkeypatch.setattr(recorder, "HASH_LIMIT", 10)
    return data


def test_content_above_the_hash_limit_is_keyed_on_its_stat(repo, over_limit_data):
    first = snap(repo).state
    assert snap(repo).state == first
    info = over_limit_data.stat()
    os.utime(over_limit_data, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))
    assert snap(repo).state != first


def test_a_rewrite_restoring_mtime_still_moves_ctime(repo, over_limit_data):
    # As cp -p does.
    info = over_limit_data.stat()
    restored = snap(repo).state
    time.sleep(0.01)
    over_limit_data.write_bytes(b"y" * 100)
    os.utime(over_limit_data, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert snap(repo).state != restored


def test_diff_query_shows_committed_and_untracked_changes(repo):
    commit(repo, "a.py")
    (repo / "u.py").write_text("untracked line\n")
    current = snap(repo)
    patch = recorder.patch(current, time.monotonic() + recorder.GIT_BUDGET)
    assert b"+a.py" in patch and b"+untracked line" in patch


def test_hook_git_time_fits_inside_the_hook_timeout(repo, monkeypatch, capsys):
    # A host kill at its timeout is a silent pass, so no git call the hook
    # makes, before or inside the snapshot, may be granted time past it.
    import register_codex_hooks

    (spec,) = [
        hook_spec
        for hook_spec in register_codex_hooks.CODEX_HOOKS
        if hook_spec.filename == HOOK.name
    ]
    commit(repo, "a.py")
    clock = [0.0]
    granted = []
    real_run = subprocess.run

    def slow(cmd, *args, **kwargs):
        if cmd[0] != "git":
            return real_run(cmd, *args, **kwargs)
        granted.append(clock[0] + kwargs["timeout"])
        clock[0] += 1.5
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(subprocess, "run", slow)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    reply = hook(payload, repo, monkeypatch, capsys)
    assert "could not read git state" in reply["reason"]
    assert granted and max(granted) < spec.timeout


def test_git_failure_in_snapshot_is_not_a_silent_pass(repo, monkeypatch, capsys):
    commit(repo, "a.py")
    real_run = subprocess.run

    def failing(cmd, *args, **kwargs):
        if cmd[0] == "git" and "ls-files" in cmd:
            return subprocess.CompletedProcess(cmd, 128, b"", b"fatal")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", failing)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert "did not check" in hook(payload, repo, monkeypatch, capsys)["reason"]
    assert hook(payload, repo, monkeypatch, capsys) is None  # blocks once


def test_codex_review_bases_on_the_ref_that_resolved(
    repo, codex, capsys, tmp_path_factory
):
    commit(repo, "a.py")
    remote = tmp_path_factory.mktemp("remote") / "remote.git"  # outside the repo
    run_git(remote.parent, "init", "-q", "--bare", str(remote))
    run_git(repo, "remote", "add", "origin", str(remote))
    run_git(repo, "push", "-q", "origin", "main")
    run_git(repo, "remote", "set-head", "origin", "main")
    run_git(repo, "fetch", "-q", "origin")
    run_git(repo, "branch", "-D", "main")  # only origin/main remains
    code, _, err, called = codex(repo, capsys)
    assert code == 0, err
    assert called[1:3] == ["--base", "refs/remotes/origin/main"]


def test_git_stalls_block_once_per_review_cycle(repo, monkeypatch, capsys):
    commit(repo, "a.py")
    real_run = subprocess.run
    stalling = [True]

    def stalled(cmd, *args, **kwargs):
        if stalling[0] and cmd[0] == "git" and "diff" in cmd:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", stalled)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert (
        "could not read git state" in hook(payload, repo, monkeypatch, capsys)["reason"]
    )
    assert hook(payload, repo, monkeypatch, capsys) is None
    stalling[0] = False
    review(repo)  # a fresh verification starts the next cycle
    stalling[0] = True
    assert (
        "could not read git state" in hook(payload, repo, monkeypatch, capsys)["reason"]
    )


def test_untracked_nested_repo_is_not_skipped(repo, monkeypatch, capsys):
    commit(repo, "a.py")
    nested = repo / "nested"
    nested.mkdir()
    run_git(nested, "init", "-q")
    (nested / "n.py").write_text("unreviewed\n")
    with pytest.raises(ValueError, match="nested"):
        snap(repo)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    assert "did not check" in hook(payload, repo, monkeypatch, capsys)["reason"]


def test_clean_committed_files_are_keyed_without_reading_them(repo, monkeypatch):
    # Committed fixtures cost nothing per Stop: git's index already names
    # their blobs, so only dirty and untracked paths are hashed.
    for index in range(40):
        commit(repo, f"fixture{index}.py")
    (repo / "fixture0.py").write_text("dirty\n")
    (repo / "new.py").write_text("untracked\n")
    hashed = []
    real_run = subprocess.run

    def capture(cmd, *args, **kwargs):
        if cmd[0] == "git" and "hash-object" in cmd:
            hashed.extend(kwargs["input"].splitlines())
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", capture)
    real_read = Path.read_bytes

    def read_untracked_only(self):
        assert self.name == "new.py", f"read {self}"
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_untracked_only)
    snap(repo)
    assert sorted(hashed) == [b'"fixture0.py"', b'"new.py"']


def test_paths_that_need_quoting_are_hashed(repo):
    commit(repo, "a.py")
    odd = repo / '"quoted\nname.py'
    odd.write_text("one\n")
    first = snap(repo).state
    odd.write_text("two\n")
    assert snap(repo).state != first


def test_committing_keeps_the_state_with_an_uninitialised_submodule(repo):
    # git rev-parse in an empty submodule directory walks up to the parent's
    # HEAD, which a commit moves.
    commit(repo, "a.py")
    oid = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{oid},sub")
    (repo / "sub").mkdir()
    run_git(repo, "commit", "-qm", "gitlink")
    (repo / "a.py").write_text("reviewed\n")
    before = snap(repo).state
    run_git(repo, "commit", "-qam", "reviewed")
    assert snap(repo).state == before


def test_committing_a_moved_submodule_keeps_the_state(repo):
    commit(repo, "a.py")
    sub = repo / "sub"
    sub.mkdir()
    init_repo(sub)
    commit(sub, "s.py")
    run_git(repo, "add", "sub")
    run_git(repo, "commit", "-qm", "submodule")
    commit(sub, "t.py")  # the gitlink is now dirty in the worktree
    (repo / "a.py").write_text("reviewed\n")
    before = snap(repo).state
    run_git(repo, "add", "sub", "a.py")
    run_git(repo, "commit", "-qm", "reviewed")
    after = snap(repo)
    assert after.state == before
    assert "sub" in after.changed


def test_filesystem_error_reason_does_not_blame_git(repo, monkeypatch, capsys):
    commit(repo, "a.py")
    (repo / "a.py").write_text("dirty\n")  # read from the worktree, not the index

    def unreadable(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "lstat", unreadable)
    payload = {"hook_event_name": "Stop", "session_id": uuid.uuid4().hex}
    reason = hook(payload, repo, monkeypatch, capsys)["reason"]
    assert "the worktree state could not be read" in reason


def test_feature_branch_probe_survives_undecodable_branch_names(repo):
    # symbolic-ref reads HEAD without the ref existing; APFS refuses the name.
    (repo / ".git" / "HEAD").write_bytes(b"ref: refs/heads/feature-\xff\n")
    assert gate.on_feature_branch(repo)


def test_feature_branch_probe_agrees_with_the_gate_without_a_default(repo):
    run_git(repo, "branch", "-m", "main", "trunk")
    assert not gate.on_feature_branch(repo)
    run_git(repo, "branch", "master", "trunk")
    assert gate.on_feature_branch(repo)


def test_committing_keeps_the_state_when_git_ignores_the_exec_bit(repo):
    # core.filemode=false: a commit takes a tracked file's
    # mode from the index and gives a new file 100644, whatever its stat says.
    run_git(repo, "config", "core.filemode", "false")
    script = repo / "run.sh"
    script.write_text("one\n")
    run_git(repo, "add", "run.sh")
    run_git(repo, "update-index", "--chmod=+x", "run.sh")
    run_git(repo, "commit", "-qm", "script")
    script.write_text("two\n")
    new = repo / "new.sh"
    new.write_text("new\n")
    new.chmod(0o755)
    before = snap(repo).state
    run_git(repo, "add", "run.sh", "new.sh")
    run_git(repo, "commit", "-qm", "edit")
    assert snap(repo).state == before


def test_staging_content_above_the_hash_limit_keeps_the_state(repo, monkeypatch):
    commit(repo, "a.py")
    (repo / "data.bin").write_bytes(b"x" * 100)
    monkeypatch.setattr(recorder, "HASH_LIMIT", 10)
    before = snap(repo).state
    run_git(repo, "add", "data.bin")
    assert snap(repo).state == before
    run_git(repo, "commit", "-qm", "data")
    assert snap(repo).state == before


def test_unreadable_submodule_is_not_keyed_as_a_plain_directory(repo, monkeypatch):
    commit(repo, "a.py")
    sub = repo / "sub"
    sub.mkdir()
    init_repo(sub)
    commit(sub, "s.py")
    run_git(repo, "add", "sub")
    run_git(repo, "commit", "-qm", "submodule")
    commit(sub, "t.py")  # dirty, so its checkout is asked
    real_run = subprocess.run

    def broken(cmd, *args, **kwargs):
        if cmd[0] == "git" and "rev-parse" in cmd and Path(kwargs["cwd"]) == sub:
            return subprocess.CompletedProcess(cmd, 128, b"", b"fatal")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(recorder.SnapshotError):
        snap(repo)


def test_committing_keeps_the_state_through_a_clean_filter(repo):
    (repo / ".gitattributes").write_text("*.py text eol=lf\n")
    run_git(repo, "add", ".gitattributes")
    run_git(repo, "commit", "-qm", "attributes")
    (repo / "a.py").write_bytes(b"one\r\ntwo\r\n")
    before = snap(repo).state
    run_git(repo, "add", "a.py")
    run_git(repo, "commit", "-qm", "reviewed")
    assert snap(repo).state == before


def test_feature_branch_probe_follows_a_dangling_origin_head(repo):
    # gitutil.default_branch reads origin/HEAD with symbolic-ref, which names
    # its target whether or not that ref exists; for-each-ref would skip it.
    run_git(
        repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/feature"
    )
    assert not gate.on_feature_branch(repo)


@pytest.mark.parametrize(
    "failed",
    [
        ("rev-parse", "--verify"),  # origin/HEAD is unset, so this query runs
        ("refs/remotes/origin/HEAD",),
    ],
)
def test_feature_branch_probe_blocks_when_a_default_query_fails(
    repo, monkeypatch, failed
):
    run_git(repo, "branch", "-m", "main", "trunk")  # no default: normally no gate
    real_run = subprocess.run
    seen = []

    def failing(cmd, *args, **kwargs):
        if cmd[0] == "git" and all(word in cmd for word in failed):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 128, b"", b"fatal")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", failing)
    assert gate.on_feature_branch(repo)
    assert seen


def test_feature_branch_probe_blocks_when_the_branch_query_stalls(repo, monkeypatch):
    run_git(repo, "branch", "-m", "main", "trunk")  # no default: normally no gate
    real_run = subprocess.run

    def stalled(cmd, *args, **kwargs):
        if cmd[0] == "git" and "--short" in cmd and "HEAD" in cmd:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", stalled)
    # A stall is no answer: the caller treats it as a gate that applies.
    with pytest.raises(subprocess.TimeoutExpired):
        gate.on_feature_branch(repo)


def test_sparse_checkout_change_outside_the_cone_changes_the_state(repo):
    commit(repo, "kept/a.py")
    commit(repo, "outside/b.py")
    run_git(repo, "sparse-checkout", "set", "kept")
    assert not (repo / "outside").exists()
    before = snap(repo).state
    blob = subprocess.check_output(
        ["git", "hash-object", "-w", "--stdin"], cwd=repo, input="changed\n", text=True
    ).strip()
    # --cacheinfo clears skip-worktree, which a merge or cherry-pick keeps.
    run_git(repo, "update-index", "--cacheinfo", f"100644,{blob},outside/b.py")
    run_git(repo, "update-index", "--skip-worktree", "outside/b.py")
    run_git(repo, "commit", "-qm", "change outside the cone")
    assert snap(repo).state != before
