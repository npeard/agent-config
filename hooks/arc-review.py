#!/usr/bin/env python3
# claude-hook: PostToolUse Write|Edit|Bash|Agent|Task
# claude-hook: UserPromptSubmit
# claude-hook: Stop
"""Remind the session that a paper changed and no arc review ran.

The arc review is a fresh subagent reading the whole document
(scientific-writing, section 6). As skill text alone it did not happen: two
live runs, one revising a section and one a whole draft, loaded the skill,
dispatched no reader, and did not say so.

PostToolUse logs how many words each .tex or .typ edit touched and when an
"Arc review" subagent is dispatched; Stop reads the log. A log rather than the
transcript because section-drafting subagents share the session id but write to
transcripts of their own.

A review covers the rest of the turn it ran in, because the edits after it are
fixes to what it found and counting them would ask for a review of the review.
UserPromptSubmit ends that cover rather than Stop, which an interrupt or an API
error skips, and which also fires when the turn merely parks on the reviewer.

One reminder, then another only after about a page more: a Stop block costs a
round trip, and a long editing session would pay it on every turn. The message
lets the agent decline in one line, since Stop fires whenever the main loop
yields and not only at the final report.

A shell command counts for its own words, so prose copied in from a file
elsewhere (`cp`), or written by a script that never names the file, is missed.

Stdlib only: the interpreter that runs a hook is named in
~/.claude/settings.json, outside this repo and its checks.
"""

import json
import os
import re
import sys
import time
from collections import Counter

import hook_lib

SUFFIXES = (".tex", ".typ")
MENTIONED = re.compile(r"[\w./~+-]+\.(?:tex|typ)\b")
FRESH_SECONDS = 10
# Background work that will wake the session up, so its turn is only parked. A
# shell job or a monitor may outlive every turn, and must not mute the reminder.
OUTLIVES_THE_TURN = ("shell", "monitor")

MESSAGE = (
    "This session changed about {words} words of a .tex or .typ document and no "
    "arc review has run since. Before the final report, dispatch one fresh "
    'subagent with the description "Arc review" and the brief in the '
    "scientific-writing skill, section 6, then report what it found. If this is "
    "not the final report, or the edits were line edits only, say in one line "
    "that the arc review has not run, and stop. It is repeated only after about another page of changes."
)


def written_by(command: str, cwd) -> list[str]:
    """Paths the command wrote: those the shell names, and those a script does.

    A program in a heredoc writes files no shell parse can see, so a document
    the text mentions counts if it has just been modified.
    """
    base = cwd if isinstance(cwd, str) and cwd else "."
    since = time.time() - FRESH_SECONDS
    paths = hook_lib.written_paths(command, cwd)
    for name in MENTIONED.findall(command):
        path = hook_lib.resolve_destination(name, base)
        try:
            if os.stat(path).st_mtime > since:
                paths.append(path)
        except OSError:
            continue
    return paths


def is_paper(path: str) -> bool:
    path = hook_lib.resolve(path).lower()
    return path.endswith(SUFFIXES) and not (
        hook_lib.in_master_repo(path) or hook_lib.not_a_draft(path)
    )


def words_touched(tool_input: dict, cwd) -> int:
    """Words of a paper this call added or removed; 0 if it touched none."""
    path, command = tool_input.get("file_path"), tool_input.get("command")
    if isinstance(path, str) and path:
        old, new = (
            Counter(text.split() if isinstance(text, str) else ())
            for text in (
                tool_input.get("old_string"),
                tool_input.get("new_string", tool_input.get("content")),
            )
        )
        # Net of the unchanged words an Edit quotes for context, and the larger
        # side, so that a deletion counts for what it removed.
        return max((new - old).total(), (old - new).total()) if is_paper(path) else 0
    if isinstance(command, str) and any(map(is_paper, written_by(command, cwd))):
        return len(command.split())
    return 0


def record(session: str, tool_input: dict, cwd) -> None:
    description = tool_input.get("description")
    if "subagent_type" in tool_input or "prompt" in tool_input:
        if not str(description).lower().startswith("arc review"):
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


def end_review_cover(session: str) -> None:
    log = hook_lib.arc_file(session, ".log")
    try:
        if hook_lib.REVIEWED in log.read_text(encoding="utf-8").split():
            log.unlink()
            hook_lib.arc_file(session, ".reminded").unlink(missing_ok=True)
    except OSError:
        pass


def stamp_reminder(session: str, prompt: str, words: int) -> bool:
    """Record the reminder; False if that failed, since it would then repeat."""
    stamp = hook_lib.arc_file(session, ".reminded")
    partial = stamp.with_suffix(".partial")
    try:
        # Replaced whole, because notify may be reading it.
        partial.write_text(f"{prompt} {words}", encoding="utf-8")
        partial.replace(stamp)
    except OSError:
        return False
    return True


def parked(tasks) -> bool:
    return any(
        not isinstance(task, dict) or task.get("type") not in OUTLIVES_THE_TURN
        for task in tasks or ()
    )


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    session, event = data.get("session_id"), data.get("hook_event_name")
    if not isinstance(session, str) or not session:
        return
    if event == "PostToolUse":
        tool_input = data.get("tool_input")
        if isinstance(tool_input, dict):
            record(session, tool_input, data.get("cwd"))
    elif event == "UserPromptSubmit":
        # A background task reporting in arrives as a prompt too, and may be
        # the reviewer, whose findings are still to be fixed.
        if not str(data.get("prompt")).startswith("<task-notification>"):
            end_review_cover(session)
    elif event == "Stop":
        # stop_hook_active: a Stop hook, this one included, already sent the
        # model back to work once.
        if (
            data.get("agent_id")
            or data.get("stop_hook_active")
            or parked(data.get("background_tasks"))
        ):
            return
        prompt = data.get("prompt_id")
        words = hook_lib.arc_words_due(session, prompt)
        if words and stamp_reminder(session, prompt, words):
            reason = MESSAGE.format(words=words)
            print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
