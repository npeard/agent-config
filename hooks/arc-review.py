#!/usr/bin/env python3
# claude-hook: PostToolUse Write|Edit|Bash|Agent|Task
# claude-hook: Stop
"""Remind the session once that a paper changed and no arc review ran.

The arc review is a fresh subagent reading the whole document
(scientific-writing, section 6). As skill text alone it did not happen: two
live runs, one revising a section and one a whole draft, loaded the skill,
dispatched no reader, and did not say so.

PostToolUse logs how many words each .tex or .typ edit touched and when an
"Arc review" subagent is dispatched; Stop reads the log. A log rather than the
transcript because section-drafting subagents share the session id but write to
transcripts of their own.

Once per session, not per turn: a Stop block costs a round trip, and a long
editing session would pay it on every turn. The message lets the agent decline
in one line, since Stop fires whenever the main loop yields and not only at the
final report.

Stdlib only: the interpreter that runs a hook is named in
~/.claude/settings.json, outside this repo and its checks.
"""

import json
import sys

import hook_lib

SUFFIXES = (".tex", ".typ")

MESSAGE = (
    "This session changed about {words} words of a .tex or .typ document and no "
    "arc review has run since. Before the final report, dispatch one fresh "
    'subagent with the description "Arc review" and the brief in the '
    "scientific-writing skill, section 6, then report what it found. If this is "
    "not the final report, or the edits were line edits only, say in one line "
    "that the arc review has not run, and stop. This reminder appears once."
)


def words_touched(tool_input: dict, cwd) -> int:
    """Words of a draft this call wrote or replaced; 0 if it touched none."""
    path, command = tool_input.get("file_path"), tool_input.get("command")
    if isinstance(path, str) and path:
        paths = [path]
        texts = [tool_input.get(k) for k in ("content", "old_string", "new_string")]
    elif isinstance(command, str) and command:
        paths, texts = hook_lib.written_paths(command, cwd), [command]
    else:
        return 0
    resolved = [hook_lib.resolve(p).lower() for p in paths]
    if not any(p.endswith(SUFFIXES) and not hook_lib.not_a_draft(p) for p in resolved):
        return 0
    # The longer side, so that a deletion counts for what it removed.
    return max(len(t.split()) for t in [*texts, ""] if isinstance(t, str))


def record(session: str, tool_input: dict, cwd) -> None:
    description = tool_input.get("description")
    if "subagent_type" in tool_input or "prompt" in tool_input:
        if not isinstance(description, str) or "arc review" not in description.lower():
            return
        entry = hook_lib.REVIEWED
    else:
        words = words_touched(tool_input, cwd)
        if not words:
            return
        entry = str(words)
    log = hook_lib.arc_file(session, ".log")
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        # O_APPEND: parallel subagents log to one file.
        with log.open("a", encoding="utf-8") as handle:
            handle.write(entry + "\n")
    except OSError:
        pass  # a missed reminder must not fail the edit


def start_over_if_reviewed(session: str) -> None:
    """A turn that ran a review starts the word count over.

    Edits made after the review in that turn are fixes to what it found, and
    counting them would ask for a review of the review.
    """
    log = hook_lib.arc_file(session, ".log")
    try:
        if hook_lib.REVIEWED in log.read_text(encoding="utf-8").split():
            log.unlink()
    except OSError:
        pass


def claim_reminder(session: str, prompt: str) -> bool:
    """True if this call is the one that gets to remind."""
    try:
        with hook_lib.arc_file(session, ".reminded").open("x") as stamp:
            stamp.write(prompt)
    except OSError:  # FileExistsError included
        return False
    return True


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    session = data.get("session_id")
    if not isinstance(session, str) or not session:
        return
    if data.get("hook_event_name") != "Stop":
        tool_input = data.get("tool_input")
        if isinstance(tool_input, dict):
            record(session, tool_input, data.get("cwd"))
        return
    # background_tasks: the turn is only parked, perhaps on the reviewer itself,
    # whose findings are still to be fixed.
    if data.get("agent_id") or data.get("background_tasks"):
        return
    # stop_hook_active: a Stop hook, this one included, already sent the model
    # back to work once.
    if not data.get("stop_hook_active"):
        prompt = data.get("prompt_id")
        words = hook_lib.arc_words_due(session, prompt)
        if words and claim_reminder(session, prompt):
            reason = MESSAGE.format(words=words)
            print(json.dumps({"decision": "block", "reason": reason}))
            return
    start_over_if_reviewed(session)


if __name__ == "__main__":
    main()
