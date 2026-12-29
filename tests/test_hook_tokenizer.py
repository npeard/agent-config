"""The shell tokenizer the hooks share.

hooks/hook_lib.py's tokenize(line) is what promotion-check.py,
prose-writing.py and poll-guard.py call, tested against the contract rather
than the implementation.

Backslashes are POSIX escapes and must parse as such.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parent.parent / "hooks"


def load(name: str):
    # The filenames have hyphens, so none is importable by name.
    path = HOOKS_DIR / name
    module_name = name.replace("-", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HOOK_LIB = load("hook_lib.py")


@pytest.fixture
def tokenize():
    return HOOK_LIB.tokenize


POSIX_PATH = "/home/me/Documents/Projects/agent-config/AGENTS.md"


def test_posix_path_is_unchanged(tokenize):
    tokens = tokenize(f"cat {POSIX_PATH}")
    assert tokens == ["cat", POSIX_PATH]


def test_double_quoting_still_groups_a_word_with_spaces(tokenize):
    tokens = tokenize('echo "hello world" foo')
    assert tokens == ["echo", "hello world", "foo"]


def test_single_quoting_still_groups_a_word_with_spaces(tokenize):
    tokens = tokenize("echo 'hello world' foo")
    assert tokens == ["echo", "hello world", "foo"]


def test_unparsable_input_declines_by_returning_none_not_a_list():
    """None on an unbalanced quote, never an empty list or a partial one: an
    unbalanced quote is the only input shlex(posix=True) raises on here, and a
    caller that lifts paths must not guess at one.
    """
    assert HOOK_LIB.tokenize("echo 'unterminated") is None


class TestPosixEscapesSurvive:
    """Backslashes in a command are genuine POSIX escapes. Mangling them would
    corrupt these two shapes, and the hooks that extract paths would invent a destination
    that was never written -- the error hook_lib.tokenize declines to risk.
    """

    def test_an_escaped_space_keeps_one_path_in_one_token(self, tokenize):
        assert tokenize(r"cp /c/Users/me/a\ b.md /c/dest/") == [
            "cp",
            "/c/Users/me/a b.md",
            "/c/dest/",
        ]

    def test_an_escaped_semicolon_does_not_become_a_stray_backslash(self, tokenize):
        assert tokenize(r'find . -name "*.tmp" -exec rm {} \;') == [
            "find",
            ".",
            "-name",
            "*.tmp",
            "-exec",
            "rm",
            "{}",
            ";",
        ]
