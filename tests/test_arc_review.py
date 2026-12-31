"""Contract tests for hooks/arc-review.py, run as a subprocess like its siblings.

TMPDIR is redirected per test because the log and the reminder stamp live
under the temp directory.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "arc-review.py"
PAPER = str(Path.home() / "Documents" / "Projects" / "paper" / "main.tex")
PARAGRAPH = "word " * 90


@pytest.fixture
def hook(tmp_path):
    def run(event: str, session: str = "s1", **payload) -> str:
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(
                {"hook_event_name": event, "session_id": session, **payload}
            ),
            capture_output=True,
            text=True,
            check=True,
            env={
                **os.environ,
                "TMPDIR": str(tmp_path),
                "AGENT_CONFIG_REPO": str(HOOK.parent.parent),
            },
        )
        return result.stdout.strip()

    return run


def stop(hook, prompt="p1", **payload):
    return hook("Stop", prompt_id=prompt, **payload)


def edit(hook, path=PAPER, old="", new=PARAGRAPH, **payload):
    tool_input = {"file_path": path, "old_string": old, "new_string": new}
    assert hook("PostToolUse", tool_input=tool_input, **payload) == ""


def dispatch(hook, description):
    hook("PostToolUse", tool_input={"description": description, "prompt": "Read it."})


def prompt(hook, text="Now section 3."):
    assert hook("UserPromptSubmit", prompt=text) == ""


def test_reminds_once_after_a_revision(hook):
    edit(hook)
    out = json.loads(stop(hook))
    assert out["decision"] == "block"
    assert "scientific-writing" in out["reason"]
    edit(hook)
    assert stop(hook, prompt="p2") == ""


def test_reminds_again_after_another_page(hook):
    """The first reminder may land long before the final report."""
    edit(hook)
    assert stop(hook)
    edit(hook, new="word " * 600)
    assert stop(hook, prompt="p2")
    assert stop(hook, prompt="p3") == ""


def test_words_quoted_for_context_do_not_count(hook):
    edit(hook, old=PARAGRAPH + "a", new=PARAGRAPH + "the")
    assert stop(hook) == ""


@pytest.fixture
def paper(tmp_path_factory):
    """A draft in a repo, with a space in its path, last edited long ago."""
    root = tmp_path_factory.mktemp("my drive")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    path = root / "sections" / "main.tex"
    path.parent.mkdir()
    path.write_text("x")
    os.utime(path, (0, 0))
    return path


def shell(hook, paper, command):
    hook("PostToolUse", cwd=str(paper.parent.parent), tool_input={"command": command})


def test_a_script_that_writes_the_paper_counts(hook, paper):
    shell(hook, paper, "ls")
    paper.write_text("y")
    shell(hook, paper, f"cd sections && python3 - <<'EOF'\nwrite('{PARAGRAPH}')\nEOF")
    assert stop(hook)


def test_reading_the_paper_after_an_edit_does_not_count(hook, paper):
    paper.write_text("y")
    edit(hook, path=str(paper), old="a", new="b")
    shell(hook, paper, f"python3 - <<'EOF'\nopen('main.tex')  # {PARAGRAPH}\nEOF")
    assert stop(hook) == ""


def test_swapping_two_paragraphs_counts(hook):
    first, second = PARAGRAPH, "other " * 90
    edit(hook, old=first + second, new=second + first)
    assert stop(hook)


@pytest.mark.parametrize("description", ["Run arc review", "Narrative arc review"])
def test_an_arc_review_by_a_longer_name_counts(hook, description):
    edit(hook)
    dispatch(hook, description)
    assert stop(hook) == ""


def test_a_paper_in_a_worktree_counts(hook):
    edit(hook, path="/p/.claude/worktrees/a/main.tex")
    assert stop(hook)


def test_a_long_shell_job_does_not_mute_the_reminder(hook):
    edit(hook)
    assert stop(hook, background_tasks=[{"id": "b1", "type": "shell"}])


def test_a_deletion_counts_for_what_it_removed(hook):
    edit(hook, old=PARAGRAPH, new="")
    assert stop(hook)


def test_a_line_edit_is_exempt(hook):
    edit(hook, old="a few words", new="fewer words")
    assert stop(hook) == ""


def test_edits_by_a_subagent_count(hook):
    edit(hook, agent_id="drafter")
    assert stop(hook)


def test_a_shell_write_counts(hook):
    command = f"cat > main.typ <<'EOF'\n{PARAGRAPH}\nEOF"
    cwd = str(Path(PAPER).parent)
    hook("PostToolUse", cwd=cwd, tool_input={"command": command})
    assert stop(hook)


def test_a_review_covers_its_turn_and_no_more(hook):
    """Edits after it in the turn are fixes to what it found."""
    edit(hook)
    dispatch(hook, "Arc review of the paper")
    assert stop(hook, background_tasks=[{"id": "a1", "type": "subagent"}]) == ""
    prompt(hook, "how is it going?")
    prompt(hook, "<task-notification>\n<task-id>a1</task-id>")
    edit(hook)
    assert stop(hook, prompt="p2") == ""
    prompt(hook)
    edit(hook)
    assert stop(hook, prompt="p3")


def test_another_subagent_is_not_an_arc_review(hook):
    edit(hook)
    dispatch(hook, "Apply arc review fixes")
    assert stop(hook)


@pytest.mark.parametrize(
    "path",
    [
        "/p/notes.md",
        "/p/fit.py",
        "/p/build/main.tex",
        "/p/scratch/a.typ",
        str(HOOK.parent.parent / "tests" / "fixtures" / "a.tex"),
    ],
)
def test_ignores_files_that_are_not_a_draft(hook, path):
    edit(hook, path=path)
    assert stop(hook) == ""


def test_defers_when_another_stop_hook_is_active(hook):
    edit(hook)
    assert stop(hook, stop_hook_active=True) == ""
    assert stop(hook), "deferring must not spend the one reminder"


def test_sessions_are_separate(hook):
    edit(hook, session="other")
    assert stop(hook) == ""


@pytest.mark.parametrize("body", ["", "null", "[]", '{"session_id": 3}'])
def test_declines_a_malformed_payload(body):
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=body,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "")


@pytest.fixture
def notify(monkeypatch, tmp_path):
    """notify.reason, reading the same state directory as the hook under test."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    spec = importlib.util.spec_from_file_location("notify", HOOK.parent / "notify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def reason(prompt="p1", **payload):
        return module.reason(
            {
                "hook_event_name": "Stop",
                "session_id": "s1",
                "prompt_id": prompt,
                **payload,
            }
        )

    return reason


@pytest.mark.parametrize("notify_runs_first", [True, False])
def test_a_reminded_turn_is_announced_only_when_it_really_ends(
    hook, notify, notify_runs_first
):
    """The host runs both Stop hooks in parallel, so either may run first."""
    edit(hook)
    if notify_runs_first:
        assert notify() is None
        assert stop(hook)
    else:
        assert stop(hook)
        assert notify() is None
    dispatch(hook, "Arc review")
    assert stop(hook, stop_hook_active=True) == ""
    assert notify(stop_hook_active=True) == "review"
    assert notify(stop_hook_active=True) is None, "another hook sent it back again"


def test_later_turns_are_announced_as_usual(hook, notify):
    edit(hook)
    assert stop(hook)
    edit(hook)
    assert notify(prompt="p2") == "review"
    assert notify(prompt="p2", stop_hook_active=True) is None
