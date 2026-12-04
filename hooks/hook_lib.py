"""What several hooks share: say-once markers, a shell tokenizer and splitter, deny/ask.

Not a hook: it carries no `# claude-hook:` marker, so the registrars skip it.
The hooks `import hook_lib` plainly: both registrars run a hook as
`python <path>` without -I or -P, so the script's own directory is on sys.path
whatever the cwd. Registering a hook with either flag would break that import.
Stdlib only, like the hooks that import it. hashlib and tempfile
are imported inside the two functions that need them: poll-guard runs on every
shell call and uses only tokenize() and deny().
"""

import json
import os
import re
import shlex
from pathlib import Path

# A native Windows path: drive letter, colon, backslash, then everything up to
# the next whitespace or shell metacharacter. Only backslashes inside a match
# are doubled below.
NATIVE_WINDOWS_PATH = re.compile(r"(?<![A-Za-z0-9_.\-])[A-Za-z]:\\[^\s\"'|&;<>()]*")


def tokenize(line: str) -> "list[str] | None":
    """Tokens for one shell line, or None if it cannot be read at all.

    shlex(posix=True) always treats "\\" as an escape character, which eats the
    separators out of a path like "C:\\Users\\...\\CLAUDE.md", so it no longer
    matches the directory it lives in. The backslashes inside native Windows
    paths are therefore doubled first, keyed on the shape of the text rather
    than on os.name: the Bash tool on Windows runs Git Bash, so a command there
    legitimately contains POSIX escapes, and doubling every backslash splits
    `cp /c/a\\ b.md /c/dest/` into two bogus tokens and leaves `-exec rm {} \\;`
    holding a stray "\\".

    An unbalanced quote returns None rather than a guess. A hook that lifts
    paths out of the command could otherwise invent a destination that was
    never written.
    """
    doubled = NATIVE_WINDOWS_PATH.sub(lambda m: m.group(0).replace("\\", "\\\\"), line)
    lexer = shlex.shlex(doubled, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return None


# punctuation_chars glues adjacent operators (`);`), so a token is a separator
# when it is made of these characters alone.
SEPARATOR_CHARS = frozenset(";&|(){}")


def shell_segments(text: str, tokenizer) -> "list[tuple[list[str], str]]":
    """(words, terminating separator token) per simple command, in order.

    A newline terminates like `;`, with separator "". `tokenizer` is passed in
    so a caller can choose how an unreadable line is handled. A line it cannot
    read is skipped, not the whole text: aborting everything silenced a hook
    for the entire invocation over one unparsable line.
    """
    out = []
    for line in text.splitlines():
        tokens = tokenizer(line)
        if tokens is None:
            continue
        current = []
        line_start = len(out)
        for token in tokens:
            # `token and` keeps an empty quoted argument a word: set("") is a
            # subset of anything.
            if token and set(token) <= SEPARATOR_CHARS:
                if not current and len(out) > line_start:
                    # `) &` or `; }`: fold into the previous separator so the
                    # `&` that backgrounds a group is not dropped with its
                    # empty command.
                    out[-1] = (out[-1][0], out[-1][1] + token)
                else:
                    out.append((current, token))
                current = []
            else:
                current.append(token)
        out.append((current, ""))
    return [(words, sep) for words, sep in out if words]


def shell_commands(text: str, tokenizer) -> "list[list[str]]":
    """Word lists, one per simple command; a newline separates like `;`."""
    return [words for words, _ in shell_segments(text, tokenizer)]


def stamp_dir(name: str) -> Path:
    """Where a hook's markers live, namespaced per user.

    On POSIX the temp directory is shared, so an unnamespaced directory created
    by another user is not writable by this one -- and a guard that cannot
    write its marker re-fires on every call. Windows %TEMP% is already
    per-user and has no getuid, so the suffix is omitted there.
    """
    import tempfile

    getuid = getattr(os, "getuid", None)
    suffix = f"-{getuid()}" if getuid else ""
    return Path(tempfile.gettempdir()) / f"{name}{suffix}"


def claim(name: str, key: str) -> bool:
    """True if `key` was not yet claimed (now it is), False if it already was.

    Best effort by design: a filesystem error returns True, so the caller
    fires. A repeat is cheaper than a missed message. O_EXCL makes test and
    claim one step; an exists()-then-touch pair double-fires when two calls
    race, which is the burst these guards exist to collapse.
    """
    import hashlib

    directory = stamp_dir(name)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        os.close(
            os.open(
                directory / hashlib.sha256(key.encode()).hexdigest()[:16],
                os.O_CREAT | os.O_EXCL,
            )
        )
    except FileExistsError:
        return False
    except OSError:
        return True
    return True


def claim_for(name: str, session, agent, scope: str) -> bool:
    """True if this agent has not yet been told `scope` this session.

    The agent is in the key because a subagent's context is its own: it never
    saw what its orchestrator was told. Without a session there is nothing to
    key on, so the caller fires.
    """
    if not session:
        return True
    return claim(name, f"{session}\0{agent or ''}\0{scope}")


def permission(decision: str, reason: str) -> None:
    """Print the PreToolUse output that answers the tool call with `decision`."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            }
        )
    )


def deny(reason: str) -> None:
    """Refuse the tool call with `reason`."""
    permission("deny", reason)


def ask(reason: str) -> None:
    """Hand the tool call to the user, showing `reason`."""
    permission("ask", reason)
