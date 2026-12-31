"""Contract tests for hooks/arc-review.py, run as a subprocess like its siblings.

TMPDIR is redirected per test because the log and the once-per-session claim
live under the temp directory.
"""

from __future__ import annotations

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
            env={**os.environ, "TMPDIR": str(tmp_path)},
        )
        return result.stdout.strip()

    return run


def edit(hook, path=PAPER, old="", new=PARAGRAPH, **payload):
    tool_input = {"file_path": path, "old_string": old, "new_string": new}
    assert hook("PostToolUse", tool_input=tool_input, **payload) == ""


def dispatch(hook, description):
    hook("PostToolUse", tool_input={"description": description, "prompt": "Read it."})


def test_reminds_once_after_a_revision(hook):
    edit(hook)
    out = json.loads(hook("Stop"))
    assert out["decision"] == "block"
    assert "scientific-writing" in out["reason"]
    edit(hook)
    assert hook("Stop") == ""


def test_a_deletion_counts_for_what_it_removed(hook):
    edit(hook, old=PARAGRAPH, new="")
    assert hook("Stop")


def test_a_line_edit_is_exempt(hook):
    edit(hook, old="a few words", new="fewer words")
    assert hook("Stop") == ""


def test_edits_by_a_subagent_count(hook):
    edit(hook, agent_id="drafter")
    assert hook("Stop")


def test_a_shell_write_counts(hook):
    command = f"cat > main.typ <<'EOF'\n{PARAGRAPH}\nEOF"
    cwd = str(Path(PAPER).parent)
    hook("PostToolUse", cwd=cwd, tool_input={"command": command})
    assert hook("Stop")


def test_silent_once_reviewed_until_the_paper_changes_again(hook):
    edit(hook)
    dispatch(hook, "Arc review of the paper")
    assert hook("Stop") == ""
    edit(hook)
    assert hook("Stop")


def test_fixing_what_the_review_found_does_not_ask_for_another(hook):
    edit(hook)
    dispatch(hook, "Arc review")
    edit(hook)
    assert hook("Stop") == ""


def test_another_subagent_is_not_an_arc_review(hook):
    edit(hook)
    dispatch(hook, "Check citations")
    assert hook("Stop")


@pytest.mark.parametrize(
    "path", ["/p/notes.md", "/p/fit.py", "/p/build/main.tex", "/p/scratch/a.typ"]
)
def test_ignores_files_that_are_not_a_draft(hook, path):
    edit(hook, path=path)
    assert hook("Stop") == ""


def test_defers_when_another_stop_hook_is_active(hook):
    edit(hook)
    assert hook("Stop", stop_hook_active=True) == ""
    assert hook("Stop"), "deferring must not spend the one reminder"


def test_sessions_are_separate(hook):
    edit(hook, session="other")
    assert hook("Stop") == ""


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
