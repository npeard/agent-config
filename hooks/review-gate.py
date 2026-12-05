#!/usr/bin/env python3
# claude-hook: Stop
# claude-hook: UserPromptSubmit
"""Require local review, simplification and verification before a hand-off.

Seven of 14 orchestrated deliveries in transcript mining reached the user
before review ran. `<git-dir>/review-gate.log` holds one
`<branch>\t<kind>\t<state>` line per completed step, written only by
review-gate-record, so both hosts share one writer. A state is the merge base
plus a digest of git blob ids for the content that differs from it, so a review of other content,
or a PR-only review, never matches the current one, while committing reviewed
content does.
Claude's PostToolUse Skill event is not used: it fires when a review starts,
and cannot attest completion or which diff was reviewed.

A typed prompt after complete records closes the Claude cycle; Codex has no
prompt hook, so its Stop closes it under --handoff-on-stop. A gap blocks once
per session and cycle, never under stop_hook_active, so a user who pauses is
not trapped. A gate that cannot evaluate (recorder fails to load on a
feature branch, git stalls or fails, the tree cannot be read or holds an
untracked nested repository)
says so and blocks once per cycle instead of passing silently.

Trust boundary: git output (branch names, paths, file content) is read only
to compare states and is never emitted. Every block reason and stderr line is
built from fixed names, fixed `why` strings and an exception type name, so
repo text cannot reach the agent's context through this hook.
"""

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import hook_lib

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name):
    """Load a sibling script by path. scripts/ joins sys.path only while it
    executes, so its own sibling imports (gitutil) resolve as they do when
    run directly, without every script shadowing a module name afterwards."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


PRODUCED_BY = {
    "code-review": "high-effort local code review",
    "simplify": "simplify-changes after local code review",
    "verify": "verification after simplify-changes",
    "narrative-review": "narrative reviewer per writing-orchestration",
    "results-review": "results reviewer per writing-orchestration",
}
BLOCK = (
    "Hand-off requires independent review and verification for the current change. "
    "Missing: {missing}. Run {producers}, then stop again. If this turn is "
    "not a hand-off for review (the user asked to pause, or you are asking a "
    "blocking question), say so in one line and stop."
)


def cycle(branch, events):
    """One review cycle: a hand-off or a fresh verification starts the next,
    even before Claude receives a typed reply; progress edits alone do not."""
    handoffs = sum(kind == "handoff" for kind, _ in events)
    verified = sum(kind == "verify" for kind, _ in events)
    return f"{branch}\0{handoffs}\0{verified}"


def stop(data, recorder, state, required, events, handoff_on_stop):
    gaps = recorder.missing(required, state.state, events)
    if not gaps:
        if handoff_on_stop:
            recorder.append(state.git_dir, state.branch, "handoff", state.state)
        return
    if data.get("stop_hook_active"):
        return
    handoffs = [snapshot for kind, snapshot in events if kind == "handoff"]
    if handoffs and handoffs[-1] == state.state:
        return
    key = cycle(state.branch, events)
    if hook_lib.claim_for("review-gate", data.get("session_id"), None, key):
        print(
            json.dumps(
                {
                    "decision": "block",
                    "reason": BLOCK.format(
                        missing=", ".join(gaps),
                        producers=", ".join(PRODUCED_BY[k] for k in gaps),
                    ),
                }
            )
        )


def prompt_submit(data, recorder, state, required, events):
    if recorder.missing(required, state.state, events):
        return
    try:
        friction = load_script("friction")
    except Exception as err:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
        print(
            f"review-gate: friction script failed to load ({err}); hand-off not logged",
            file=sys.stderr,
        )
        return
    if friction.human_text({"content": data["prompt"]}):
        recorder.append(state.git_dir, state.branch, "handoff", state.state)


NOT_EVALUATED = (
    "The review gate did not check this hand-off ({why}). Stop again to proceed."
)


def not_evaluated(data, event, why, key):
    """Say so: a gate that could not run must not read as a passed one."""
    print(f"review-gate: {why}; gate not evaluated", file=sys.stderr)
    if (
        event == "Stop"
        and not data.get("stop_hook_active")
        and hook_lib.claim_for(
            "review-gate", data.get("session_id"), None, f"unevaluated\0{key}"
        )
    ):
        print(
            json.dumps({"decision": "block", "reason": NOT_EVALUATED.format(why=why)})
        )


def on_feature_branch(cwd):
    """Plain git, for when the recorder cannot load: a load failure blocks only
    where the gate would apply, on a branch other than the default that
    gitutil.default_branch picks (origin/HEAD, else main, else master; none
    means no gate). No branch (detached HEAD, not a repo) means no gate; once
    a branch is named, a stall or a failed default-branch query counts as
    yes, since the gate cannot rule itself out."""

    def ask(*args):
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            # Not the locale codec: cp1252 cannot decode every byte.
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT,
            check=False,
        )
        return result.returncode, result.stdout.strip()

    local = ("refs/heads/main", "refs/heads/master")
    try:
        code, branch = ask("symbolic-ref", "--short", "HEAD")
    except OSError:
        return False
    except subprocess.TimeoutExpired:
        return True
    if code or not branch:
        return False
    try:
        # symbolic-ref, as gitutil.default_branch reads it: it names a
        # dangling origin/HEAD, which for-each-ref would skip. -q exits 1 when
        # origin/HEAD is unset; anything else is a failure.
        code, origin = ask("symbolic-ref", "-q", "refs/remotes/origin/HEAD")
        if code not in (0, 1):
            return True
        if origin:
            return branch != origin.removeprefix("refs/remotes/origin/")
        code, refs = ask("for-each-ref", "--format=%(refname)", *local)
    except (OSError, subprocess.TimeoutExpired):
        return True
    if code:
        return True
    found = refs.splitlines()
    default = next((ref for ref in local if ref in found), None)
    return default is not None and branch != default.removeprefix("refs/heads/")


# Three probe calls stay well inside the hosts' 10 s hook timeout.
PROBE_TIMEOUT = 2


def evaluate(data, event, cwd, recorder, seen):
    # Two cheap git calls first: most prompts follow no review, and the
    # snapshot keys every path that differs from the merge base.
    deadline = time.monotonic() + recorder.GIT_BUDGET
    git_dir = recorder.git(cwd, deadline, "rev-parse", "--absolute-git-dir")
    branch = recorder.git(cwd, deadline, "symbolic-ref", "--short", "HEAD")
    if not (git_dir and branch):
        return
    events = recorder.branch_events(Path(git_dir), branch)
    seen.append(cycle(branch, events))
    if event == "UserPromptSubmit" and not recorder.since_handoff(events):
        return
    state = recorder.snapshot(cwd, deadline)
    if not state or state.branch == state.default:
        return
    required = recorder.required_kinds(state.changed)
    if not required:
        return
    if event == "Stop":
        stop(
            data,
            recorder,
            state,
            required,
            events,
            "--handoff-on-stop" in sys.argv[1:],
        )
    else:
        prompt_submit(data, recorder, state, required, events)


def main():
    try:
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or str(Path.cwd())
        event = data["hook_event_name"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    if event not in ("Stop", "UserPromptSubmit") or data.get("agent_id"):
        return
    try:
        recorder = load_script("review_gate_record")
    except Exception as err:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
        if on_feature_branch(cwd):
            why = f"recorder failed to load: {type(err).__name__}"
            not_evaluated(data, event, why, "")
        return
    seen = []  # the cycle, once git has named the branch
    try:
        evaluate(data, event, cwd, recorder, seen)
    except subprocess.TimeoutExpired:
        not_evaluated(data, event, "could not read git state in time", "".join(seen))
    except recorder.Unreviewable:
        # Fixed reasons: the errors name repo paths.
        why = "the worktree holds an untracked nested repository"
        not_evaluated(data, event, why, "".join(seen))
    except recorder.SnapshotError:
        why = "the worktree state could not be read"
        not_evaluated(data, event, why, "".join(seen))
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        subprocess.SubprocessError,
    ):
        # A broken hook must not trap the user at Stop.
        return


if __name__ == "__main__":
    main()
