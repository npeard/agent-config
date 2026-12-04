#!/usr/bin/env python3
# claude-hook: PostToolUse Skill
# claude-hook: Stop
"""Hand off a branch only after an independent review, keyed by a log in the git dir.

Seven of 14 orchestrated deliveries in transcript mining reached the user
before code-review and simplify ran, drawing four user complaints. The rule was in
workflow-orchestration and was skipped or replaced by a weaker review.

`<git-dir>/review-gate.log` is append-only, one `<branch>\\t<kind>\\t<sha>` line
per event; a `handoff` line carries `<sha>:<tracked-diff fingerprint>`.
`missing()` reads only the lines after the branch's last `handoff`, so a
review before an earlier hand-off never covers later commits.

Trust boundary: git output (branch names, paths) only selects which kinds
are required; the block reason printed to stdout is built from the fixed KINDS
names, never from repository text. The log
stores no sha comparison: the Skill call marks a review *starting*, and the
hand-off rule rather than sha arithmetic is what makes that sufficient.
Codex has no Skill tool, so there records come from `review-gate-record <kind>`.

Stop (main session only): when the branch is ahead of the default branch and
records are missing, block once per (session, branch, review cycle) and never when
`stop_hook_active`, so a user who says "stop" is not trapped. Detached HEAD, no
default branch, not a repo, or a diff of only docs/superpowers/ all pass.
"""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import hook_lib

RECORDER_PATH = (
    Path(__file__).resolve().parent.parent / "scripts" / "review_gate_record.py"
)


def load_recorder():
    """Bind git/append/record from the recorder script.

    By path, not import: the recorder is an exported script in ../scripts, and
    only the hook's own directory is on sys.path. Called from main's fail-open
    try, so a missing script declines silently instead of tracebacking.
    """
    global recorder, git, append, record
    spec = importlib.util.spec_from_file_location("review_gate_record", RECORDER_PATH)
    recorder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recorder)
    git, append, record = recorder.git, recorder.append, recorder.record


CODE_SUFFIXES = (
    ".py", ".jl", ".sh", ".js", ".ts", ".rs", ".c", ".cpp", ".toml", ".yaml", ".yml",
)  # fmt: skip
PROSE_SUFFIXES = (".typ", ".tex")
LOW_EFFORT = ("low", "medium")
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


def fingerprint(cwd):
    """Hash of the tracked changes against HEAD. Untracked files are not seen:
    a new file alone does not re-demand the reviews."""
    diff = git(cwd, "diff", "HEAD", "--binary", "--", ".", f":!{SCRATCH}") or ""
    return hashlib.sha256(diff.encode()).hexdigest()


def required_kinds(changed):
    kinds = ()
    if any(p.endswith(CODE_SUFFIXES) for p in changed):
        kinds += ("code-review", "simplify")
    if any(p.endswith(PROSE_SUFFIXES) for p in changed):
        kinds += ("narrative-review", "results-review")
    return kinds


def branch_events(git_dir, branch):
    """(kind, sha) per log line of `branch`; a malformed line is skipped, since
    one bad line must not hide every record after it."""
    try:
        lines = (git_dir / "review-gate.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    parts = [line.split("\t") for line in lines]
    return [
        (kind, sha)
        for line_branch, kind, sha in (p for p in parts if len(p) == 3)
        if line_branch == branch
    ]


def branch_kinds(git_dir, branch):
    return [kind for kind, _ in branch_events(git_dir, branch)]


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
            append(git_dir, branch, "handoff", f"{head}:{fingerprint(cwd)}")
        return
    if data.get("stop_hook_active"):
        return
    handoffs = [
        sha for kind, sha in branch_events(git_dir, branch) if kind == "handoff"
    ]
    if handoffs and handoffs[-1] == f"{head}:{fingerprint(cwd)}":
        # Same commit and same tracked diff as at the hand-off: nothing new to
        # review, so a follow-up Stop must not demand the reviews again. An
        # uncommitted edit since then changes the fingerprint and is new work.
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


def high_effort(args):
    """Whether a code-review call's args leave it at high effort or above.

    The effort level is the first word of args, and only `low` and `medium`
    are refused. Anything else (a PR number, a flag, a path, nothing) leaves
    the level high or unknown, since the skill reuses the user's last one and
    the hook cannot see it; refusing those would block every default call.
    """
    words = (args or "").split()
    return not words or words[0].lower() not in LOW_EFFORT


def main():
    try:
        load_recorder()
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or str(Path.cwd())
        if data["hook_event_name"] == "PostToolUse":
            tool_input = data["tool_input"]
            kind = SKILL_KINDS.get(tool_input["skill"])
            # The plugin alias takes no effort argument, so it always counts.
            if kind and (
                tool_input["skill"] != "code-review"
                or high_effort(tool_input.get("args"))
            ):
                record(cwd, kind)
        elif data["hook_event_name"] == "Stop" and not data.get("agent_id"):
            stop(data, cwd)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        # Fail open: a hook that tracebacks is noisier than one that declines.
        return


if __name__ == "__main__":
    main()
