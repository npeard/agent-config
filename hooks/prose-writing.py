#!/usr/bin/env python3
# claude-hook: PreToolUse Write|Edit|Bash
"""Name the writing spine when a prose file is about to be written.

The skill descriptions alone are a weak trigger for prose work, because the
task rarely announces itself as writing -- it says "tighten section 3", and
the coding spine is what gets reached for. This fires on the file instead of
on the phrasing.

PreToolUse rather than PostToolUse because the advisory is worth most before
the draft exists: afterwards it can only prompt a revision pass, which is a
strictly weaker intervention than steering the first draft.

That `additionalContext` is honoured on PreToolUse and not only on PostToolUse
was verified by hand on Claude Code 2.1.238 -- writing a scratch .tex and
seeing the text arrive as "PreToolUse:Write hook additional context" -- because
the unit tests can only assert the JSON shape, not that the host reads it. A
hook whose output is ignored reports success while being dead, which this repo
has been burned by twice; see the install.sh and register_hooks.py headers. If
a future version stops honouring it, move to PostToolUse and change
hookEventName and the test assertions together.

Fires once per session per agent per project. A thesis editing session
writes main.tex dozens of times, and an advisory re-injected on every write
costs the same context as the useful first one while buying less each time --
which is how a hook trains its reader to skip it. Measured over six sessions:
25 injections, 2.9k tokens, 19% verbatim repeats.

The agent is in the key (hook input carries `agent_id` only for a subagent) so
that the section-drafting subagents, which have none of the orchestrator's
context, each get their own first advisory instead of finding the project's
single one already spent by the orchestrator.

Path handling follows hooks/promotion-check.py: realpath and lowercase before
comparing, because this repo's own files are reachable through ~/.claude
symlinks and a raw prefix test silently never matches through one.

Depends on nothing outside the standard library, deliberately: the
interpreter that runs a hook is named in ~/.claude/settings.json, a file
outside this repo and outside its checks, so a hook that needs only the
stdlib keeps working when that file is stale.
"""

import fnmatch
import json
import os
import sys
import tempfile
from pathlib import Path, PurePosixPath

import hook_lib

# Resolution order: the env overrides, then the link the
# installer writes, so the hook works from any clone path.
MASTER_REPO = hook_lib.resolve(
    os.path.expanduser(
        os.environ.get("AGENT_CONFIG_REPO")
        or os.environ.get("CLAUDE_CONFIG_REPO")
        or "~/.agents/agent-config"
    )
).lower()
SUFFIXES = (".tex", ".typ", ".bib", ".md", ".txt", ".rst")

# Files that are prose-shaped but are bookkeeping or configuration. OUTLINE.md
# is deliberately absent: an outline is the argument, so writing one is prose
# work, while a task list is not.
#
# README is absent on purpose, and fires even inside agent-config, where the
# rest of the repo is config work. It used to be excluded on the grounds that
# most README edits add a build command, so the advisory would be spent on a
# mechanical edit. Then a README rewrite went out with no writing skill loaded
# and the user had to ask for Heilmeier's questions by name. One spent
# advisory on a mechanical edit costs a paragraph; a public README drafted
# without them costs a rewrite.
# Matched on the stem, not the full filename, so one entry covers .md, .rst
# and .txt at once. Listing full names once let a .rst project spend its
# single advisory on a file whose .md twin was correctly ignored.
EXCLUDED_STEMS = frozenset(
    {
        "claude",
        "agents",
        "gemini",
        "contributing",
        "changelog",
        "history",
        "authors",
        "notice",
        "license",
        "tasks",
        "todo",
        "requirements",
    }
)

# Generated output, dependencies, agent configuration, and session-scoped
# scaffolding. `build/` matters most for these projects: a Snakemake pipeline
# writes .tex into it, and advising a rewrite of a generated file is worse
# than useless. `.claude/` matters because agent and command definitions are
# Markdown but are configuration -- advising the writing spine while someone
# authors a hook is the same noise EXCLUDED_NAMES exists to prevent.
EXCLUDED_PATHS = (
    # One level, not two: `*/skills/*/*` let a flat `skills/foo.md` through.
    "*/skills/*",
    "*/.claude/*",
    "*/.codex/*",
    "*/memory/*",
    "*/docs/superpowers/*",
    "*/scratch/*",
    # This harness directs agents to write throwaway files to a scratchpad
    # path, so a jotted .md note there would otherwise spend the project's
    # one advisory on a file nobody will read.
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

MESSAGE = (
    "About to write prose{target}. Invoke the writing-orchestration skill "
    "for the spine. For a paper, talk, thesis or README also invoke "
    "scientific-writing, naming the genre, to draft. Run the humanizer skill "
    "last as a lint. Do not invent a number, citation, reference, or "
    "attribution: that is the one error a reader cannot check for you. "
    "After each .tex or .typ edit, prose-feedback reports forward references "
    "and sentence counts; a revision should cut sentences, not add them."
)


def relevant(path: str) -> bool:
    if not path.endswith(SUFFIXES):
        return False
    # The trailing slash matters: a bare prefix test would also swallow a
    # sibling directory like "agent-config-other".
    is_readme = PurePosixPath(path).stem == "readme"
    if path.startswith(MASTER_REPO + "/") and not is_readme:
        return False
    # Asked of the platform rather than pattern-matched, because the temp
    # directory is /tmp, /private/tmp or /var/folders/... depending on the
    # machine, and prose written there is by definition throwaway.
    if path.startswith(hook_lib.resolve(tempfile.gettempdir()).lower() + "/"):
        return False
    if PurePosixPath(path).stem in EXCLUDED_STEMS:
        return False
    # fnmatchcase, not fnmatch: `path` is already lowercased, so fnmatch's
    # platform-dependent normcase would be a second, invisible normalization.
    return not any(fnmatch.fnmatchcase(path, p) for p in EXCLUDED_PATHS)


def project_root(path: str) -> str:
    """The enclosing git root, else the containing directory.

    Takes the *resolved* path, never the lowercased one. Everything else here
    lowercases before matching, but this function touches the filesystem, and
    on a case-sensitive filesystem -- Linux, which pixi.toml declares -- a
    lowercased "/home/me/Projects/Thesis" does not exist, so no `.git` is ever
    found and every chapter counts as its own project. promotion-check.py gets
    away with one canonical form only because it never leaves memory.

    Keyed per project rather than per file so that editing three chapters
    produces one advisory, and per project rather than per session so that
    moving to a different repo mid-session still produces one.
    """
    start = Path(path).parent
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return str(candidate).replace(os.sep, "/")
    return str(start).replace(os.sep, "/")


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        # A hook that tracebacks is noisier than one that declines;
        # promotion-check.py and task-list.py guard the identical call.
        return
    # json.load only raises for *malformed* JSON, so a valid non-object body
    # -- `null`, `[]`, `"str"`, `42` -- decodes fine and then has no .get.
    # Every layer below is checked for shape rather than truthiness, because
    # the docstring above promises this declines instead of tracebacking, and
    # a hook that exits non-zero on a surprising payload is worse than one
    # that stays quiet.
    if not isinstance(data, dict):
        return
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    file_path = tool_input.get("file_path")
    command = tool_input.get("command")
    # isinstance, not truthiness: a non-string path reaches os.path.normpath
    # and raises TypeError there instead.
    if isinstance(file_path, str) and file_path:
        # Two forms from one realpath: lowercased for the pattern tests, real
        # case for the filesystem walk in project_root. Collapsing them into
        # one is the bug that hides on a case-insensitive filesystem.
        resolved = hook_lib.resolve(file_path)
        if not relevant(resolved.lower()):
            return
        target = f" ({file_path})"
    elif isinstance(command, str) and command:
        # The Bash branch. Without it the hook is dead in any session told to
        # edit with sed or a heredoc rather than the Write tool, which is most
        # of them, and prose work is exactly what gets done that way.
        resolved = next(
            (
                candidate
                for candidate in map(
                    hook_lib.resolve, hook_lib.written_paths(command, data.get("cwd"))
                )
                if relevant(candidate.lower())
            ),
            None,
        )
        if resolved is None:
            return
        # The file is not named here, unlike the branch above. A Write
        # payload's file_path is a path the session itself asked for; a path
        # this parser lifts out of a shell command is whatever the tokenizer
        # produced, and can be an arbitrary string carrying spaces and
        # newlines. Quoting that back would put text the session did not
        # author into context, which is the injection principle 5 forbids and
        # which task-list.py has already been burned by once.
        target = ""
    else:
        return
    if not hook_lib.claim_for(
        "claude-prose-hook",
        data.get("session_id"),
        data.get("agent_id"),
        project_root(resolved),
        fallback=True,
    ):
        return
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": MESSAGE.format(target=target),
                }
            }
        )
    )


if __name__ == "__main__":
    main()
