#!/usr/bin/env python3
# claude-hook: PostToolUse Skill
# claude-hook: Stop
"""Hand off a branch only after an independent review, keyed by a log in the git dir.

Seven of 14 orchestrated deliveries in transcript mining reached the user
before code-review and simplify ran, drawing four user complaints. The rule was in
workflow-orchestration and was skipped or replaced by a weaker review.

`<git-dir>/review-gate.log` is append-only, one `<branch>\\t<kind>\\t<sha>` line
per event. `missing()` reads only the lines after the branch's last `handoff`,
so a review before an earlier hand-off never covers later commits.

Trust boundary: git output (branch names, paths) only selects which kinds
are required; the block reason printed to stdout is built from the fixed KINDS
names, never from repository text. The log
stores no sha comparison: the Skill call marks a review *starting*, and the
hand-off rule rather than sha arithmetic is what makes that sufficient.
Codex has no Skill tool, so there records come from `review-gate record <kind>`.

Stop (main session only): when the branch is ahead of the default branch and
records are missing, block once per (session, branch, review cycle) and never when
`stop_hook_active`, so a user who says "stop" is not trapped. Detached HEAD, no
default branch, not a repo, or a diff of only docs/superpowers/ all pass.
"""

import json
import subprocess
import sys
from pathlib import Path

import hook_lib

KINDS = ("code-review", "simplify", "narrative-review", "results-review", "handoff")
CODE_SUFFIXES = (
    ".py", ".jl", ".sh", ".js", ".ts", ".rs", ".c", ".cpp", ".toml", ".yaml", ".yml",
)  # fmt: skip
PROSE_SUFFIXES = (".typ", ".tex")
SCRATCH = "docs/superpowers/"
SKILL_KINDS = {
    "code-review": "code-review",
    "code-review:code-review": "code-review",
    "simplify": "simplify",
}
PRODUCED_BY = {
    "code-review": "code-review skill at high effort",
    "simplify": "simplify skill (after code-review)",
    "narrative-review": "narrative reviewer per writing-orchestration",
    "results-review": "results reviewer per writing-orchestration",
}
BLOCK = (
    "Hand-off with no independent review recorded since the last hand-off. "
    "Missing: {missing}. Run {producers}, then stop again. If this turn is "
    "not a hand-off for review (the user asked to pause, or you are asking a "
    "blocking question), say so in one line and stop."
)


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


def default_branch(cwd):
    remote = git(cwd, "symbolic-ref", "refs/remotes/origin/HEAD")
    if remote:
        return remote.removeprefix("refs/remotes/origin/")
    for name in ("main", "master"):
        if git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
            return name
    return None


def branch_state(cwd):
    """(branch, head, git_dir, changed paths) for a branch off the default
    branch, or None where the gate has nothing to say."""
    git_dir = git(cwd, "rev-parse", "--absolute-git-dir")
    branch = git(cwd, "symbolic-ref", "--short", "HEAD")
    default = default_branch(cwd)
    if not (git_dir and branch and default) or branch == default:
        return None
    base = git(cwd, "merge-base", default, "HEAD")
    head = git(cwd, "rev-parse", "HEAD")
    if not (base and head):
        return None
    names = git(cwd, "diff", "--name-only", f"{base}..HEAD") or ""
    changed = [n for n in names.splitlines() if not n.startswith(SCRATCH)]
    return branch, head, Path(git_dir), changed


def required_kinds(changed):
    kinds = ()
    if any(p.endswith(CODE_SUFFIXES) for p in changed):
        kinds += ("code-review", "simplify")
    if any(p.endswith(PROSE_SUFFIXES) for p in changed):
        kinds += ("narrative-review", "results-review")
    return kinds


def append(git_dir, branch, kind, head):
    with (git_dir / "review-gate.log").open("a", encoding="utf-8") as log:
        log.write(f"{branch}\t{kind}\t{head}\n")


def record(cwd, kind):
    branch = git(cwd, "symbolic-ref", "--short", "HEAD")
    git_dir = git(cwd, "rev-parse", "--absolute-git-dir")
    head = git(cwd, "rev-parse", "HEAD")
    if branch and git_dir and head:
        append(Path(git_dir), branch, kind, head)


def branch_kinds(git_dir, branch):
    try:
        lines = (git_dir / "review-gate.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    parts = [line.split("\t") for line in lines]
    return [kind for line_branch, kind, _ in parts if line_branch == branch]


def since_handoff(kinds):
    after = []
    for kind in kinds:
        after = [] if kind == "handoff" else after + [kind]
    return after


def missing(cwd):
    state = branch_state(cwd)
    if not state:
        return []
    branch, _, git_dir, changed = state
    seen = since_handoff(branch_kinds(git_dir, branch))
    gaps = [k for k in required_kinds(changed) if k not in seen]
    # Simplify rewrites what code-review judged, so it must come after.
    reviews = [i for i, k in enumerate(seen) if k == "code-review"]
    simplifies = [i for i, k in enumerate(seen) if k == "simplify"]
    if reviews and simplifies and simplifies[-1] < reviews[-1]:
        gaps.append("simplify")
    return gaps


def stop(data, cwd):
    gaps = missing(cwd)
    state = branch_state(cwd)
    if not state:
        return
    branch, head, git_dir, changed = state
    if not gaps:
        # Only a branch with requirements has a review cycle to close; logging
        # a hand-off for every Stop on a docs-only branch would grow the log
        # without bound.
        if required_kinds(changed):
            append(git_dir, branch, "handoff", head)
        return
    if data.get("stop_hook_active"):
        return
    # Keyed on the review cycle, not HEAD: each progress commit is a new HEAD,
    # and blocking on every one trapped the orchestrator in a live session.
    cycle = f"{branch}\0{branch_kinds(git_dir, branch).count('handoff')}"
    if hook_lib.claim_for("review-gate", data.get("session_id"), None, cycle):
        print(
            json.dumps(
                {
                    "decision": "block",
                    "reason": BLOCK.format(
                        missing=", ".join(gaps),
                        producers="; ".join(PRODUCED_BY[k] for k in gaps),
                    ),
                }
            )
        )


def main():
    if len(sys.argv) > 1:
        if len(sys.argv) != 3 or sys.argv[1] != "record" or sys.argv[2] not in KINDS:
            sys.exit(2)
        record(Path.cwd(), sys.argv[2])
        return
    try:
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or str(Path.cwd())
        if data["hook_event_name"] == "PostToolUse":
            kind = SKILL_KINDS.get(data["tool_input"]["skill"])
            if kind:
                record(cwd, kind)
        elif data["hook_event_name"] == "Stop" and not data.get("agent_id"):
            stop(data, cwd)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        # Fail open: a hook that tracebacks is noisier than one that declines.
        return


if __name__ == "__main__":
    main()
