#!/usr/bin/env python3
# claude-hook: Stop
# claude-hook: UserPromptSubmit
"""Require local review, simplification and verification before a hand-off.

Seven of 14 orchestrated deliveries in transcript mining reached the user
before review ran. `<git-dir>/review-gate.log` holds one
`<branch>\t<kind>\t<state>` line per completed step, written only by
review-gate-record, so both hosts share one writer. A state is HEAD plus a
hash of the committed, staged, unstaged and untracked hand-off diff, so a
review of an earlier tree, or a PR-only review, never matches the current one.
Claude's PostToolUse Skill event is not used: it fires when a review starts,
and cannot attest completion or which diff was reviewed.

A typed prompt after complete records closes the Claude cycle; Codex has no
prompt hook, so its Stop closes it under --handoff-on-stop. A gap blocks once
per session and cycle, never under stop_hook_active, so a user who pauses is
not trapped. The block reason is built from fixed names, never repo text.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import hook_lib

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name):
    """Load a sibling script by path without exposing all scripts on sys.path."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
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
    # Fresh verification starts a new attempt even before Claude receives a
    # typed reply. Progress edits alone must not re-block every Stop.
    verified = sum(kind == "verify" for kind, _ in events)
    cycle = f"{state.branch}\0{len(handoffs)}\0{verified}"
    if hook_lib.claim_for("review-gate", data.get("session_id"), None, cycle):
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


def pending_records(recorder, cwd):
    """Whether the branch has records since its last hand-off.

    Two cheap git calls: most prompts follow no review, and the snapshot
    diffs every layer of the tree.
    """
    git_dir = recorder.git(cwd, "rev-parse", "--absolute-git-dir")
    branch = recorder.git(cwd, "symbolic-ref", "--short", "HEAD")
    return bool(
        git_dir
        and branch
        and recorder.since_handoff(recorder.branch_events(Path(git_dir), branch))
    )


TIMED_OUT = (
    "The review gate could not read git state in time, so it did not check "
    "this hand-off. Stop again to proceed."
)


def timed_out(data, event):
    """Say so: a stalled git must not read as a passed gate."""
    print("review-gate: git timed out; gate not evaluated", file=sys.stderr)
    first_stall = event == "Stop" and not data.get("stop_hook_active")
    if first_stall and hook_lib.claim_for(
        "review-gate", data.get("session_id"), None, "timeout"
    ):
        print(json.dumps({"decision": "block", "reason": TIMED_OUT}))


def main():
    try:
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or str(Path.cwd())
        event = data["hook_event_name"]
        if event not in ("Stop", "UserPromptSubmit") or data.get("agent_id"):
            return
        try:
            recorder = load_script("review_gate_record")
        except Exception:  # noqa: BLE001 - exec of a script may raise anything (SyntaxError)
            return
        if event == "UserPromptSubmit" and not pending_records(recorder, cwd):
            return
        state = recorder.snapshot(cwd)
        if not state or state.branch == state.default:
            return
        required = recorder.required_kinds(state.changed)
        if not required:
            return
        events = recorder.branch_events(state.git_dir, state.branch)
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
    except subprocess.TimeoutExpired:
        timed_out(data, event)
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
