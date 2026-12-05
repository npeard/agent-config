"""Record a review-gate event in the current repo's git dir.

    review-gate-record [-C DIR] KIND

Exported so a project other than agent-config can record a review where the
host has no Skill tool to record it (Codex). The hook hooks/review-gate.py
shares this module, so the log format has one writer.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from gitutil import git

KINDS = ("code-review", "simplify", "narrative-review", "results-review", "handoff")
LOG_NAME = "review-gate.log"
# A hook runs on every Stop and UserPromptSubmit, so a hung git must not stall it.
GIT_SECONDS = 5
# Review scaffolding, never part of what a review judges.
SCRATCH = ":(top,exclude)docs/superpowers/"


def fingerprint(cwd):
    """Hash of the tracked changes against HEAD. Untracked files are not seen:
    a new file alone does not re-demand the reviews."""
    diff = (
        git(cwd, "diff", "HEAD", "--binary", "--", ":/", SCRATCH, timeout=GIT_SECONDS)
        or ""
    )
    return hashlib.sha256(diff.encode()).hexdigest()


def append(git_dir, branch, kind, head):
    with (git_dir / LOG_NAME).open("a", encoding="utf-8") as log:
        log.write(f"{branch}\t{kind}\t{head}\n")


def record(cwd, kind):
    branch = git(cwd, "symbolic-ref", "--short", "HEAD", timeout=GIT_SECONDS)
    # One call for both: it prints the git dir, then HEAD's sha.
    dirs = git(cwd, "rev-parse", "--absolute-git-dir", "HEAD", timeout=GIT_SECONDS)
    if branch and dirs:
        git_dir, head = dirs.splitlines()
        if kind == "handoff":
            head = f"{head}:{fingerprint(cwd)}"  # the form the gate compares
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
