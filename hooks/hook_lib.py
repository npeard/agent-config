"""What several hooks share: where this repo is, which prose files are drafts,
say-once markers, a shell tokenizer and splitter, which papers a command
changed, the arc-review word count,
deny, and the opt-in hook trace.

Not a hook: it carries no `# claude-hook:` marker, so the registrars skip it.
The hooks `import hook_lib` plainly: both registrars run a hook as
`python <path>` without -I or -P, so the script's own directory is on sys.path
whatever the cwd. Registering a hook with either flag would break that import.
Stdlib only, like the hooks that import it. fnmatch, hashlib,
tempfile and subprocess are imported inside the functions that need them: poll-guard runs on every
shell call and only splits commands and reports denials.
"""

import json
import os
import re
import shlex
from pathlib import Path

# shlex returns quoted and unquoted words as the same string and glues runs
# such as `)>|`. Keep literal punctuation distinct until the runs are split.
OPERATORS = re.compile(r"&>>?|>>|>\||>&|<&|<<<?|&&|\|\||\|&|[();&|<>]")
OPERATOR_CHARS = frozenset("();&|<>")
SEPARATORS = frozenset({"(", ")", ";", "&", "|", "{", "}", "&&", "||", "|&"})
LITERAL = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.""")
PROTECTED = str.maketrans({char: f"\0{ord(char)}\0" for char in "();&|<>{}"})
MARKED = re.compile(r"\0(\d+)\0")


class Operator(str):
    """Distinguish a shell operator from an identical quoted or escaped word."""

    @property
    def separates(self) -> bool:
        return self in SEPARATORS

    @property
    def redirects(self) -> bool:
        return self in REDIRECTS

    @property
    def redirection(self) -> bool:
        return self in REDIRECTS or self in NON_WRITING_REDIRECTS


def tokenize(line: str) -> "list[str] | None":
    """Tokens for one shell line, or None if it cannot be read at all.

    An unbalanced quote returns None rather than a guess, so a hook never
    invents a destination that was never written. NUL input returns None
    because NUL is the marker below, and a command cannot contain it anyway.
    Quoted and escaped operator characters are swapped for NUL-delimited
    markers before shlex, then restored, so a literal `">"` stays a word while
    a bare `>` becomes an Operator.
    """
    if "\0" in line:
        return None
    protected = LITERAL.sub(lambda m: m.group(0).translate(PROTECTED), line)
    lexer = shlex.shlex(protected, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    out = []
    try:
        for token in lexer:
            if token in {"{", "}"}:
                out.append(Operator(token))
            elif token and set(token) <= OPERATOR_CHARS:
                out.extend(Operator(op) for op in OPERATORS.findall(token))
            else:
                out.append(MARKED.sub(lambda m: chr(int(m[1])), token))
    except ValueError:
        return None
    return out


def shell_commands(text: str) -> "list[list[str]]":
    """Word lists, one per simple command. Skip an unreadable line."""
    out = []
    for line in text.splitlines():
        current = []
        # An unreadable line is skipped, not the whole text: aborting
        # everything silenced a hook for the invocation over one bad line.
        for token in tokenize(line) or ():
            # isinstance, not token in SEPARATORS alone: a quoted ";" or an
            # empty quoted argument is a word, not a separator.
            if isinstance(token, Operator) and token.separates:
                if current:
                    out.append(current)
                    current = []
            else:
                current.append(token)
        if current:
            out.append(current)
    return out


# Shell operators that send output into a file. The fd-prefixed forms (`2>`,
# `1>>`) tokenize as a separate "2"/"1" word followed by the operator, so they
# need no entries of their own.
REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>"})
# Input and fd duplication name no file this command writes, and their operand
# is not a command argument either. `>&` is the exception that destinations()
# resolves by operand: `>&file` writes, `>&2` and `>&-` (an fd) do not.
NON_WRITING_REDIRECTS = frozenset({"<", "<&", ">&"})
# An opening heredoc: `<<EOF`, `<< "EOF"`, `<<-'EOF'`. `<<<` is a herestring
# with no body and does not match, because `<` cannot start a delimiter.
# The lookbehind is what stops `<<<` matching at its second angle bracket.
# Without it a herestring like `wc -l <<<hello` was read as opening a
# heredoc delimited by "hello", so every following command was discarded
# as body -- and a `git commit` after one went unseen.
HEREDOC = re.compile(r"(?<!<)<<-?\s*\\?([\"\']?)([A-Za-z_][\w.-]*)\1")
# Every named argument is a destination.
WRITES_ITS_ARGUMENTS = frozenset({"tee"})
# The last named argument is the destination.
WRITES_ITS_LAST_ARGUMENT = frozenset({"cp", "mv", "install", "rsync"})


def without_heredocs(command: str) -> str:
    """The command with heredoc bodies removed.

    A body is data being written, not commands being run, so its text must not
    be parsed for redirections of its own. Dropping it also makes the line
    split below safe: otherwise a body line is indistinguishable from the next
    command. Without a terminator nothing is dropped: `1 << n` in a quote or
    arithmetic looks like an opening, and would hide every later command.
    """
    lines = command.splitlines()
    kept, index = [], 0
    while index < len(lines):
        kept.append(lines[index])
        for match in HEREDOC.finditer(lines[index]):
            # `EOF)` also ends a heredoc inside `$(...)`; keep the parenthesis.
            end = re.compile(rf"\s*{re.escape(match.group(2))}\s*(\).*)?")
            for at in range(index + 1, len(lines)):
                if closed := end.fullmatch(lines[at]):
                    index = at
                    if closed[1]:
                        kept.append(closed[1])
                    break
        index += 1
    return "\n".join(kept)


def sed_in_place(words: list[str]) -> bool:
    """Whether a sed invocation rewrites its input files.

    Without the -i test a plain `sed 's/a/b/' file` -- a read -- would be
    treated as a write of `file`.
    """
    for word in words:
        if word.startswith("--in-place"):
            return True
        if word.startswith("-") and not word.startswith("--") and "i" in word:
            return True
    return False


def destinations(tokens: list[str]) -> list[str]:
    """Paths one command plausibly writes.

    Positions, not every path mentioned: `grep TODO CLAUDE.md > out` reads
    CLAUDE.md and writes out, and crediting both would make this fire on
    searches. Returning nothing for a command with no write position is what
    keeps read-only commands silent -- the gate and the extraction are the
    same step, so there is no second predicate to fall out of agreement with.

    Deliberately incomplete: a python or awk program in a heredoc writes files
    this cannot see. It covers the shapes sessions actually use, which is the
    difference between firing sometimes and never firing at all.
    """
    out, words, index = [], [], 0
    while index < len(tokens):
        token = tokens[index]
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        if (
            not isinstance(token, Operator)
            and token.isdigit()
            and isinstance(following, Operator)
            and following.redirection
        ):
            # The fd number of `2>file`, not an argument. Tokens carry no
            # spacing, so `cp a 2 > log` is indistinguishable from `cp a 2>log`
            # and loses the argument `2`; a dropped digit costs less than
            # crediting every `2>log` as a write to a file named "2".
            index += 1
            continue
        if isinstance(token, Operator) and token.redirection:
            # `>&file` writes; `>&2` and `>&-` duplicate or close an fd.
            writes = token.redirects or (
                token == ">&" and not (following or "-").isdigit() and following != "-"
            )
            if writes and following is not None and not isinstance(following, Operator):
                out.append(following)
            index += 2
            continue
        words.append(token)
        index += 1
    if not words:
        return out
    name = os.path.basename(words[0])
    # A sed script (`s/a/b/`) is an argument too, but it is not a path and so
    # cannot match anything downstream; excluding it would cost more than it
    # saves.
    arguments = [word for word in words[1:] if not word.startswith("-")]
    if name in WRITES_ITS_ARGUMENTS or (name == "sed" and sed_in_place(words[1:])):
        out.extend(arguments)
    elif name in WRITES_ITS_LAST_ARGUMENT and len(arguments) >= 2:
        out.append(arguments[-1])
    return out


def written_paths(command: str, cwd) -> list[str]:
    """Every path the command plausibly writes, resolved against `cwd`.

    Resolved against the payload's cwd rather than the hook process's own,
    which is whatever directory Claude Code happened to start the hook in.
    """
    base = cwd if isinstance(cwd, str) and cwd else "."
    return [
        resolve_destination(path, base)
        for tokens in shell_commands(without_heredocs(command))
        for path in destinations(tokens)
    ]


def resolve_destination(path: str, base: str) -> str:
    """One destination, made absolute.

    expanduser first, and that is the whole point: `>> ~/.claude/CLAUDE.md`
    was being joined onto cwd as a literal "~" directory, so realpath could
    not follow install.sh's symlink back into the master repo. The self-guard
    missed and the hook advised promoting a file already being edited here --
    so the callers must receive a path they can resolve through the symlink.
    """
    expanded = os.path.expanduser(path)
    return expanded if os.path.isabs(expanded) else os.path.join(base, expanded)


def resolve(path: str) -> str:
    """Resolved and forward-slashed, real case preserved.

    One separator convention everywhere keeps two paths comparable. Symlinks
    are followed because the installer links ~/.claude/* into the master repo,
    and a hook's self-guard must see through them. Lowercase the result for
    pattern tests; use it as is when it will touch the filesystem.
    """
    return os.path.realpath(os.path.normpath(path)).replace(os.sep, "/")


# Generated output, dependencies, agent configuration, and session-scoped
# scaffolding: prose-shaped files that are nobody's draft. `build/` matters
# most, since a Snakemake pipeline writes .tex into it, and advising a rewrite
# of a generated file is worse than useless. `.claude/` matters because agent
# and command definitions are Markdown but are configuration.
NOT_A_DRAFT = (
    # One level, not two: `*/skills/*/*` let a flat `skills/foo.md` through.
    "*/skills/*",
    "*/.claude/*",
    "*/.codex/*",
    "*/memory/*",
    "*/docs/superpowers/*",
    "*/scratch/*",
    # The harness directs agents to write throwaway files to a scratchpad path.
    "*/scratchpad/*",
    "*/_build/*",
    "*/.github/*",
    "*/.git/*",
    "*/node_modules/*",
    "*/site-packages/*",
    "*/build/*",
    "*/.pixi/*",
    "*/.venv/*",
    "*/.tox/*",
    "*/.snakemake/*",
)


def not_a_draft(path: str) -> bool:
    """True if a resolved, lowercased path is throwaway, generated or config."""
    import fnmatch
    import tempfile

    # Asked of the platform rather than pattern-matched, because the temp
    # directory is /tmp, /private/tmp or /var/folders/... depending on the
    # machine, and prose written there is by definition throwaway.
    if path.startswith(resolve(tempfile.gettempdir()).lower() + "/"):
        return True
    # A worktree under .claude/ is a checkout, not configuration.
    path = re.sub(r"^.*/\.claude/worktrees/[^/]+/", "/", path)
    # fnmatchcase, not fnmatch: `path` is already lowercased, so fnmatch's
    # platform-dependent normcase would be a second, invisible normalization.
    return any(fnmatch.fnmatchcase(path, p) for p in NOT_A_DRAFT)


# Resolution order: the env overrides, then the link the
# installer writes, so a hook works from any clone path.
MASTER_REPO = resolve(
    os.path.expanduser(
        os.environ.get("AGENT_CONFIG_REPO")
        or os.environ.get("CLAUDE_CONFIG_REPO")
        or "~/.agents/agent-config"
    )
).lower()


def in_master_repo(path: str) -> bool:
    """True if a resolved, lowercased path is inside agent-config itself.

    The trailing slash matters: a bare prefix test would also swallow a sibling
    directory like "agent-config-other".
    """
    return path.startswith(MASTER_REPO + "/")


def stamp_dir(name: str) -> Path:
    """Where a hook's markers live, namespaced per user.

    On POSIX the temp directory is shared, so an unnamespaced directory created
    by another user is not writable by this one -- and a guard that cannot
    write its marker re-fires on every call.
    """
    import tempfile

    return Path(tempfile.gettempdir()) / f"{name}-{os.getuid()}"


def claim(name: str, key: str, *, fallback: bool) -> bool:
    """True if `key` was not yet claimed (now it is), False if it already was.

    `fallback` is the answer when a filesystem error leaves that unknown: True
    for a note, where a repeat is cheaper than a miss; False for a denial, which
    would otherwise repeat forever. O_EXCL makes test and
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
        return fallback
    return True


def claim_for(name: str, session, agent, scope: str, *, fallback: bool) -> bool:
    """True if this agent has not yet been told `scope` this session.

    The agent is in the key because a subagent's context is its own: it never
    saw what its orchestrator was told. Without a session there is nothing to
    key on, which `fallback` answers too.
    """
    if not session:
        return fallback
    return claim(name, f"{session}\0{agent or ''}\0{scope}", fallback=fallback)


PAPER_SUFFIXES = (".tex", ".typ")
# Well inside the 10 s both registrars give a hook.
GIT_TIMEOUT_SECONDS = 2
FIRST_CALL_WINDOW_SECONDS = 10
MAX_WALK_DEPTH = 3
MAX_WALK_FILES = 200


def previous_call(stamp: "Path | None") -> float:
    """When the hook that owns `stamp` last ran; the stamp is moved to now.

    Move it on every call, whatever the call goes on to do, so a Bash call is
    credited only with what changed since the session's previous tool call.
    None means there is no session to key a stamp on.
    """
    import time

    since = time.time() - FIRST_CALL_WINDOW_SECONDS
    if stamp is None:
        return since
    try:
        since = stamp.stat().st_mtime
    except OSError:
        pass
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    except OSError:
        pass
    return since


def walked(cwd: str) -> list[str]:
    """The .tex and .typ files of a bounded walk, standing in for git."""
    found, seen = [], 0
    for directory, subdirs, files in os.walk(cwd):
        if os.path.relpath(directory, cwd).count(os.sep) >= MAX_WALK_DEPTH:
            subdirs.clear()
        found += [
            os.path.join(directory, f) for f in files if f.endswith(PAPER_SUFFIXES)
        ]
        seen += len(files)
        if seen >= MAX_WALK_FILES:
            break
    return found


def changed_papers(cwd: str, since: float) -> list[str]:
    """.tex and .typ files under `cwd` changed after `since`, newest first.

    Observed, not read off the command text: a program in a heredoc writes
    files no shell parse can see, and a misread `cd` measures the wrong file.
    """
    import subprocess

    try:
        listed = subprocess.run(
            ["git", "-C", cwd, "ls-files", "-z", "-m", "-o", "--exclude-standard"]
            + ["--", "*.tex", "*.typ"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=True,
        ).stdout
        paths = {os.path.join(cwd, name) for name in listed.split("\0") if name}
    except (OSError, subprocess.SubprocessError):
        paths = set(walked(cwd))
    stamped = []
    for path in paths:
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        if mtime > since:
            stamped.append((mtime, path))
    return [path for _, path in sorted(stamped, reverse=True)]


ARC_REVIEW = "claude-arc-review"
# Two sentences at the 30-word cap in scientific-writing section 3. Below that
# the change is a line edit, which the skill exempts.
LINE_EDIT_WORDS = 60
# About a page more. The first reminder may land on a turn that is not the
# final report, so it cannot be the only one.
REMIND_AGAIN_WORDS = 500
REVIEWED = "review"


def arc_file(session: str, suffix: str) -> Path:
    import hashlib

    digest = hashlib.sha256(session.encode()).hexdigest()[:16]
    return stamp_dir(ARC_REVIEW) / f"{digest}{suffix}"


def arc_reminded(session: str) -> "tuple[str, int] | None":
    """(prompt, words) of the last reminder since a review, if there was one."""
    try:
        text = arc_file(session, ".reminded").read_text(encoding="utf-8")
        prompt, words = text.split()
        return prompt, int(words)
    except (OSError, ValueError):
        return None


def arc_words_due(session, prompt) -> int:
    """Words of a paper changed unreviewed if this Stop owes a reminder, else 0.

    arc-review blocks the Stop on this and notify stays quiet on it. The host
    runs the two in parallel and neither sees the other's answer, so they must
    reach the same one in either order. Hence the stamp names its prompt: one
    left by *this* Stop does not change the answer.
    """
    if not isinstance(session, str) or not isinstance(prompt, str):
        return 0
    try:
        entries = arc_file(session, ".log").read_text(encoding="utf-8").split()
    except OSError:
        return 0
    if REVIEWED in entries:
        return 0
    words = sum(map(int, entries))
    reminded = arc_reminded(session)
    if reminded and reminded[0] != prompt:
        return words if words - reminded[1] > REMIND_AGAIN_WORDS else 0
    return words if words > LINE_EDIT_WORDS else 0


TRACE_NAME = "agent-config-hook-trace"


def trace_git_dir(cwd, *, timeout: float) -> "str | None":
    """Where `trace` should write for a session in `cwd`, or None.

    An ordinary checkout's `.git` directory needs no git call; a worktree
    (where `.git` is a file) or a subdirectory asks git, within `timeout`.
    Any failure just means no trace.
    """
    plain = Path(cwd) / ".git"
    if plain.is_dir():
        return str(plain)
    import subprocess  # poll-guard imports this module and never traces

    try:
        found = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None
    return found or None


def trace(git_dir, hook: str, event: str, outcome: str) -> None:
    """Append `hook event outcome` to <git_dir>/agent-config-hook-trace, if it exists.

    The observable `pixi run client-smoke` reads to tell that a real host ran
    a hook, without trusting model wording. Opt-in by the file's existence,
    not an environment variable, because whether a host passes its
    environment to hooks is itself host behaviour the smoke check must not
    depend on. Opened without O_CREAT, so no ordinary repo ever gains one.
    """
    try:
        handle = os.open(Path(git_dir) / TRACE_NAME, os.O_WRONLY | os.O_APPEND)
    except OSError:
        return
    try:
        os.write(handle, f"{hook}\t{event}\t{outcome}\n".encode())
    except OSError:
        pass  # a failed trace must never cost the caller its decision
    finally:
        os.close(handle)


def deny(reason: str) -> None:
    """Refuse the PreToolUse tool call with `reason`."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
