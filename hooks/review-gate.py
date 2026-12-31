#!/usr/bin/env python3
# claude-hook: Stop
# claude-hook: UserPromptSubmit
"""Require local review, simplification and verification before a hand-off.

A small change (the recorder's SMALL_CHANGE_LINES, no report touched) needs one
review and verification of the final tree; a larger one the whole sequence.

Seven of 14 orchestrated deliveries in transcript mining reached the user
before review ran. `<git-dir>/review-gate.log` holds one
`<branch>\t<kind>\t<state>` line per completed step, written only by
review-gate-record, so both hosts share one writer. A state is the merge base
plus a digest of git blob ids for the content that differs from it (a file
above the recorder's HASH_LIMIT is keyed on its stat instead), so a review of
other content, or a PR-only review, never matches the current one, while
committing reviewed content does.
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
    "verify": "verification of the resulting tree",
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
    gaps = recorder.missing(required, state, events)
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
    if hook_lib.claim_for(
        "review-gate", data.get("session_id"), None, key, fallback=True
    ):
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
        sys.stdout.flush()
        hook_lib.trace(state.git_dir, "review-gate", "Stop", "block")


def prompt_submit(data, recorder, state, required, events):
    if recorder.missing(required, state, events):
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


def not_evaluated(data, event, why, key, git_dir, probe):
    """Say so: a gate that could not run must not read as a passed one."""
    print(f"review-gate: {why}; gate not evaluated", file=sys.stderr)
    if (
        event == "Stop"
        and not data.get("stop_hook_active")
        and hook_lib.claim_for(
            "review-gate",
            data.get("session_id"),
            None,
            f"unevaluated\0{key}",
            fallback=True,
        )
    ):
        print(
            json.dumps({"decision": "block", "reason": NOT_EVALUATED.format(why=why)})
        )
        sys.stdout.flush()
        if not git_dir:
            cwd = data.get("cwd") or Path.cwd()
            git_dir = hook_lib.trace_git_dir(cwd, probe=probe, timeout=PROBE_TIMEOUT)
        if git_dir:
            hook_lib.trace(git_dir, "review-gate", "Stop", "block-unevaluable")


def on_feature_branch(cwd):
    """Whether the gate would apply, for when the recorder cannot load: a
    branch other than the default gitutil.default_branch picks (origin/HEAD,
    else main, else master; none means no gate). gitutil is stdlib-only, so
    it loads without the recorder. No gate only when git answers that there
    is no branch: `symbolic-ref HEAD` exits with an error (detached HEAD, not
    a repo). Anything else counts as yes, since the gate cannot rule itself
    out: a failed default-branch query, or a load or exec error. A stall of
    either query raises TimeoutExpired instead, so the caller, which also
    treats it as yes, knows not to ask git anything more."""
    try:
        gitutil = sys.modules.get("gitutil") or load_script("gitutil")
        branch = gitutil.git(
            cwd, "symbolic-ref", "--short", "HEAD", timeout=PROBE_TIMEOUT, strict=True
        )
        if not branch:
            return False
        default = gitutil.default_branch(
            cwd, gitutil.LOCAL_DEFAULTS, PROBE_TIMEOUT, strict=True
        )
    except subprocess.TimeoutExpired:
        raise
    except Exception:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
        return True
    return default is not None and branch != default


# On the recorder-load-failure path: symbolic-ref, up to three default-branch
# queries and the trace lookup, five calls and 7.5 s in all. The 7.5 s sums
# subprocess timeouts only, leaving roughly 2.5 s for interpreter start-up and
# loads inside the hosts' 10 s hook timeout.
PROBE_TIMEOUT = hook_lib.GIT_PROBE_TIMEOUT


def evaluate(data, event, recorder, where, events, deadline):
    if event == "UserPromptSubmit" and not recorder.since_handoff(events):
        return
    state = recorder.snapshot_of(where, deadline)
    if not state or state.branch == state.default:
        return
    required = recorder.required_kinds(state.changed, state.small)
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


def unevaluated_reason(recorder, error):
    """A fixed reason for a gate that could not run, or None for a broken
    hook, which must not trap the user at Stop. Fixed, because the errors
    name repo paths; Unreviewable before its base class."""
    for kind, why in (
        (subprocess.TimeoutExpired, "could not read git state in time"),
        (recorder.Unreviewable, "the worktree holds an untracked nested repository"),
        (recorder.SnapshotError, "the worktree state could not be read"),
    ):
        if isinstance(error, kind):
            return why
    return None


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
        try:
            applies, git_answered = on_feature_branch(cwd), True
        except subprocess.TimeoutExpired:
            applies, git_answered = True, False
        if applies:
            why = f"recorder failed to load: {type(err).__name__}"
            not_evaluated(data, event, why, "", None, probe=git_answered)
        return
    key = ""  # the cycle, once git has named the branch
    git_dir = None  # where to trace, once git has named it
    try:
        # Two cheap git calls first: most prompts follow no review, and the
        # snapshot keys every path that differs from the merge base.
        deadline = time.monotonic() + recorder.GIT_BUDGET
        where = recorder.checkout(cwd, deadline)
        if not where:
            return
        git_dir = where.git_dir
        events = recorder.branch_events(where.git_dir, where.branch)
        key = cycle(where.branch, events)
        evaluate(data, event, recorder, where, events, deadline)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        why = unevaluated_reason(recorder, error)
        if why:
            not_evaluated(
                data,
                event,
                why,
                key,
                git_dir,
                probe=not isinstance(error, subprocess.TimeoutExpired),
            )


if __name__ == "__main__":
    main()
