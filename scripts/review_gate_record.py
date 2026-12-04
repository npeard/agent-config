"""Record a review-gate event in the current repo's git dir.

    review-gate-record [-C DIR] KIND

Exported so a project other than agent-config can record a review where the
host has no Skill tool to record it (Codex). The hook hooks/review-gate.py
shares this module, so the log format has one writer.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

KINDS = ("code-review", "simplify", "narrative-review", "results-review", "handoff")
LOG_NAME = "review-gate.log"


def git(cwd, *args):
    """Stripped stdout of a git command, or None on any failure."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def append(git_dir, branch, kind, head):
    with (git_dir / LOG_NAME).open("a", encoding="utf-8") as log:
        log.write(f"{branch}\t{kind}\t{head}\n")


def record(cwd, kind):
    branch = git(cwd, "symbolic-ref", "--short", "HEAD")
    git_dir = git(cwd, "rev-parse", "--absolute-git-dir")
    head = git(cwd, "rev-parse", "HEAD")
    if branch and git_dir and head:
        append(Path(git_dir), branch, kind, head)
        return branch
    return None


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("-C", dest="directory", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    branch = record(args.directory, args.kind)
    if branch is None:
        print(f"{args.directory} is not on a branch of a git repo", file=sys.stderr)
        return 1
    print(f"recorded {args.kind} on {branch}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
