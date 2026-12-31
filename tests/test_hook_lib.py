"""Semantics of hooks/hook_lib.py, the module the hooks load by path."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "hooks" / "hook_lib.py"
spec = importlib.util.spec_from_file_location("hook_lib", SOURCE)
hook_lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook_lib)


@pytest.fixture(autouse=True)
def private_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))


def test_a_key_is_claimed_once():
    assert hook_lib.claim("t", "k", fallback=True) is True
    assert hook_lib.claim("t", "k", fallback=True) is False


def test_keys_and_names_are_independent():
    assert hook_lib.claim("t", "a", fallback=True) is True
    assert hook_lib.claim("t", "b", fallback=True) is True
    assert hook_lib.claim("other", "a", fallback=True) is True


def test_a_filesystem_error_fires(monkeypatch: pytest.MonkeyPatch):
    def refuse(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(hook_lib.os, "open", refuse)
    assert hook_lib.claim("t", "k", fallback=True) is True
    assert hook_lib.claim("t", "k", fallback=True) is True


def test_claim_for_is_once_per_session_agent_and_scope():
    assert hook_lib.claim_for("t", "s", None, "x", fallback=True) is True
    assert hook_lib.claim_for("t", "s", None, "x", fallback=True) is False
    assert hook_lib.claim_for("t", "s", "sub", "x", fallback=True) is True
    assert hook_lib.claim_for("t", "s", None, "y", fallback=True) is True
    assert hook_lib.claim_for("t", "s2", None, "x", fallback=True) is True


@pytest.mark.parametrize("session", [None, ""])
def test_claim_for_without_a_session_always_fires(session):
    assert hook_lib.claim_for("t", session, None, "x", fallback=True) is True
    assert hook_lib.claim_for("t", session, None, "x", fallback=True) is True


def test_deny_prints_the_pretooluse_refusal(capsys):
    hook_lib.deny("no")
    assert json.loads(capsys.readouterr().out) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "no",
        }
    }


def test_shell_commands_split_on_separators_and_keep_an_empty_argument():
    # An empty quoted word is a subset of any character set, so it needs an
    # explicit guard against being read as a separator.
    split = hook_lib.shell_commands("a && b | c\nd ''")
    assert split == [["a"], ["b"], ["c"], ["d", ""]]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            "(true);(true)&&(printf hi)&> out",
            [["true"], ["true"], ["printf", "hi"], ["&>", "out"]],
        ),
        (r"""echo '&&' ";" a\;b""", [["echo", "&&", ";", "a;b"]]),
    ],
)
def test_shell_commands_handle_compound_punctuation_and_literals(command, expected):
    assert hook_lib.shell_commands(command) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cp a CLAUDE.md 2>/dev/null", ["CLAUDE.md", "/dev/null"]),
        ("cp a CLAUDE.md 2>&1", ["CLAUDE.md"]),
        ("mv x y < /dev/null", ["y"]),
        ("cp a CLAUDE.md >&2", ["CLAUDE.md"]),
        ("cp a b > log", ["log", "b"]),
        ("echo x >& CLAUDE.md", ["CLAUDE.md"]),
        ("cp a b >&-", ["b"]),
    ],
)
def test_destinations_ignore_fd_numbers_and_input_redirects(command, expected):
    assert sorted(hook_lib.destinations(hook_lib.tokenize(command))) == sorted(expected)


def test_a_failed_trace_write_is_ignored(tmp_path: Path, monkeypatch):
    (tmp_path / hook_lib.TRACE_NAME).write_text("")

    def full(*args):
        raise OSError("no space")

    monkeypatch.setattr(hook_lib.os, "write", full)
    hook_lib.trace(tmp_path, "h", "e", "o")


def test_trace_without_a_trace_file_creates_nothing(tmp_path: Path):
    hook_lib.trace(tmp_path, "h", "e", "o")
    assert list(tmp_path.iterdir()) == []


def test_a_git_directory_is_the_trace_dir_without_running_git(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()

    def ran(*args, **kwargs):
        raise AssertionError("ran git")

    monkeypatch.setattr(subprocess, "run", ran)
    assert hook_lib.trace_git_dir(tmp_path, probe=True, timeout=5) == str(
        tmp_path / ".git"
    )


def test_a_worktree_trace_dir_comes_from_git_only_when_probing(tmp_path):
    git_dir = tmp_path / "gitdir"
    subprocess.run(
        ["git", "init", "-q", "--separate-git-dir", str(git_dir), str(tmp_path / "w")],
        check=True,
    )
    found = hook_lib.trace_git_dir(tmp_path / "w", probe=True, timeout=5)
    assert Path(found).resolve() == git_dir.resolve()
    assert hook_lib.trace_git_dir(tmp_path / "w", probe=False, timeout=5) is None


def test_no_repo_means_no_trace_dir(tmp_path):
    assert hook_lib.trace_git_dir(tmp_path, probe=True, timeout=5) is None


@pytest.mark.parametrize(
    ("command", "kept"),
    [
        ("cat <<'END-X'\nbody\nEND-X\nls", "cat <<'END-X'\nls"),
        ("cat <<\\EOF\nbody\nEOF\nls", "cat <<\\EOF\nls"),
        ("cat <<A <<B\na\nA\nb\nB\nls", "cat <<A <<B\nls"),
        ("X=$(cat <<EOF\nhi > f\nEOF)\nls", "X=$(cat <<EOF\n)\nls"),
        ("echo $((1 << n))\nls", "echo $((1 << n))\nls"),  # a shift, no terminator
    ],
)
def test_only_a_terminated_heredoc_body_is_dropped(command, kept):
    assert hook_lib.without_heredocs(command) == kept
