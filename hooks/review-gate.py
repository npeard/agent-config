#!/usr/bin/env python3
# claude-hook: PostToolUse Skill
# claude-hook: Stop
# claude-hook: UserPromptSubmit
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

A hand-off is marked by the user's next typed message (UserPromptSubmit), not
by Stop: a mid-task progress turn also stops, and logging a hand-off there
consumed the reviews before the real hand-off, which then blocked again.
Codex has no UserPromptSubmit, so its Stop hook is registered with
`--handoff-on-stop`, under which Stop logs the hand-off as the typed message
does elsewhere; a progress turn there then consumes the reviews, the cost of
having no better signal.

Stop (main session only): when the branch is ahead of the default branch and
records are missing, block once per (session, branch, review cycle) and never when
`stop_hook_active`, so a user who says "stop" is not trapped. Detached HEAD, no
default branch, not a repo, or a diff of only docs/superpowers/ all pass.
"""

import importlib.util
import json
import sys
from pathlib import Path

import hook_lib

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name):
    """The script `name` from ../scripts, registered in sys.modules.

    By path, not import: these are exported scripts and only the hook's own
    directory is on sys.path. Registered so the recorder's `import gitutil`
    finds the copy loaded here. Called from main's fail-open try, so a
    missing script declines silently instead of tracebacking.
    """
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # A half-initialised module left registered would satisfy the next
        # `import` with a broken copy.
        sys.modules.pop(name, None)
        raise
    return module


def load_recorder():
    """Bind git/append/record from the recorder script."""
    global gitutil, git, append, record, fingerprint, GIT_SECONDS, SCRATCH
    gitutil = load_script("gitutil")
    recorder = load_script("review_gate_record")
    git, append, record = gitutil.git, recorder.append, recorder.record
    fingerprint, GIT_SECONDS, SCRATCH = (
        recorder.fingerprint,
        recorder.GIT_SECONDS,
        recorder.SCRATCH,
    )


CODE_SUFFIXES = (
    ".py", ".jl", ".sh", ".js", ".ts", ".rs", ".c", ".cpp", ".toml", ".yaml", ".yml",
)  # fmt: skip
PROSE_SUFFIXES = (".typ", ".tex")
LOW_EFFORT = ("low", "medium")
CODE_REVIEWS = ("code-review", "simplify")
# Exact skill names only: a prefix strip would also record a skill such as
# "code-review:simplify" that is not the review it names.
SKILL_KINDS = {
    "code-review": "code-review",
    "code-review:code-review": "code-review",
    "simplify": "simplify",
}
PROSE_REVIEWS = ("narrative-review", "results-review")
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


def branch_state(cwd):
    """(branch, head, git_dir, changed paths) for a branch off the default
    branch, or None where the gate has nothing to say."""
    ids = git(cwd, "rev-parse", "--absolute-git-dir", "HEAD", timeout=GIT_SECONDS)
    branch = git(cwd, "symbolic-ref", "--short", "HEAD", timeout=GIT_SECONDS)
    if not (ids and branch):
        return None
    git_dir, _, head = ids.partition("\n")
    # On the default branch nothing has changed and no review is required.
    if branch == gitutil.default_branch(cwd, gitutil.LOCAL_DEFAULTS, GIT_SECONDS):
        return None
    changed = gitutil.branch_changed_files(cwd, (SCRATCH,), GIT_SECONDS)
    if not head or changed is None:
        return None
    return branch, head, Path(git_dir), changed


def required_kinds(changed):
    kinds = ()
    if any(p.endswith(CODE_SUFFIXES) for p in changed):
        kinds += CODE_REVIEWS
    if any(p.endswith(PROSE_SUFFIXES) for p in changed):
        kinds += PROSE_REVIEWS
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


def since_handoff(events):
    """{kind: position of its last record} after the branch's last hand-off."""
    last = {}
    for position, (kind, _) in enumerate(events):
        if kind == "handoff":
            last = {}
        else:
            last[kind] = position
    return last


def missing(changed, events):
    last = since_handoff(events)
    gaps = [k for k in required_kinds(changed) if k not in last]
    # Simplify rewrites what code-review judged, so it must come after.
    if last.get("simplify", len(events)) < last.get("code-review", -1):
        gaps.append("simplify")
    return gaps


def stop(data, cwd, handoff_on_stop):
    state = branch_state(cwd)
    if not state:
        return
    branch, head, git_dir, changed = state
    events = branch_events(git_dir, branch)
    gaps = missing(changed, events)
    if not gaps:
        if handoff_on_stop and required_kinds(changed):
            append(git_dir, branch, "handoff", f"{head}:{fingerprint(cwd)}")
        return
    if data.get("stop_hook_active"):
        return
    handoffs = [sha for kind, sha in events if kind == "handoff"]
    if handoffs and handoffs[-1] == f"{head}:{fingerprint(cwd)}":
        # Same commit and same tracked diff as at the hand-off: nothing new to
        # review, so a follow-up Stop must not demand the reviews again. An
        # uncommitted edit since then changes the fingerprint and is new work.
        return
    # Keyed on the review cycle, not HEAD: each progress commit is a new HEAD,
    # and blocking on every one trapped the orchestrator in a live session.
    cycle = f"{branch}\0{len(handoffs)}"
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


def prompt_submit(data, cwd):
    """Close the review cycle when the user types after complete reviews.

    Only a typed prompt counts: a task notification or injected reminder also
    arrives as a prompt but is no reply to a hand-off.
    """
    # Cheap exit first: most prompts follow no review, and the changed-files
    # diff and fingerprint below cost several git calls each.
    git_dir = git(cwd, "rev-parse", "--absolute-git-dir", timeout=GIT_SECONDS)
    branch = git(cwd, "symbolic-ref", "--short", "HEAD", timeout=GIT_SECONDS)
    if not (git_dir and branch):
        return
    if not since_handoff(branch_events(Path(git_dir), branch)):
        return
    state = branch_state(cwd)
    if not state:
        return
    branch, head, git_dir, changed = state
    events = branch_events(git_dir, branch)
    # Only a branch with requirements has a review cycle to close; logging a
    # hand-off for every prompt on a docs-only branch would grow the log
    # without bound.
    if not required_kinds(changed) or missing(changed, events):
        return
    # Loaded last: friction is a large script and most prompts end above.
    try:
        friction = load_script("friction")  # the one definition of typed text
    except Exception as err:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
        print(
            f"review-gate: friction script failed to load ({err}); hand-off not logged",
            file=sys.stderr,
        )
        return
    if friction.human_text({"content": data["prompt"]}):
        # No same-mark dedup: the hand-off empties missing(), so a repeat only
        # follows reviews rerun since, which must close their own cycle.
        append(git_dir, branch, "handoff", f"{head}:{fingerprint(cwd)}")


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
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or str(Path.cwd())
        event = data["hook_event_name"]
        if event == "PostToolUse":
            tool_input = data["tool_input"]
            kind = SKILL_KINDS.get(tool_input["skill"])
            if kind is None or (
                kind == "code-review" and not high_effort(tool_input.get("args"))
            ):
                return
        elif event not in ("Stop", "UserPromptSubmit") or data.get("agent_id"):
            return
        # After the cheap filters: most Skill calls are not reviews, and
        # loading execs two scripts.
        try:
            load_recorder()
        except Exception:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
            return
        if event == "PostToolUse":
            record(cwd, kind)
        elif event == "Stop":
            stop(data, cwd, "--handoff-on-stop" in sys.argv[1:])
        else:
            prompt_submit(data, cwd)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        # Fail open: a hook that tracebacks is noisier than one that declines.
        return


if __name__ == "__main__":
    main()
