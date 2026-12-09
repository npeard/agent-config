#!/usr/bin/env python3
# claude-hook: PostToolUse Write|Edit|Bash
"""Ask, once per session per agent, whether a config file just written should
be promoted to the master repo.

Once, because the question stays in context for the rest of the turns and a
repeat buys nothing the first did not. Firing on every write measured 20
injections over six sessions, 1.5k tokens, 55% of them verbatim repeats. The
marker is keyed by session + agent (hook_lib.claim_for), since a
subagent's context is its own and never saw what its orchestrator was told.
Without a session_id there is nothing to key on and the hook fires.

Stdlib only, like every hook here: its interpreter is named in
~/.claude/settings.json, outside this repo's checks.
"""

import fnmatch
import json
import os
import sys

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
PATTERNS = (
    "*/agents.md",
    "*/claude.md",
    "*/memory/*.md",
    "*/skills/*/skill.md",
)

MESSAGE = (
    "You just wrote an AGENTS.md, CLAUDE.md, memory, or skill file. Check: is this "
    "preference or skill general engineering or workflow taste that holds "
    "across projects, rather than local domain or tooling detail? If "
    "general, also add it to ~/.agents/agent-config (master "
    "AGENTS.md or skills/) and commit there."
)


def promotable(file_path: str) -> bool:
    """Whether writing this path is the promotion decision this hook asks for."""
    # Canonicalize before comparing: expanduser can return mixed separators
    # on Windows ("C:\Users\me/Documents/..."), and hook payloads use
    # forward slashes, so a raw startswith/fnmatch silently never matches.
    path = hook_lib.resolve(file_path).lower()
    # The trailing slash matters: a bare prefix test would also swallow a
    # sibling directory like "agent-config-other".
    if path.startswith(MASTER_REPO + "/"):
        return False
    # fnmatchcase, not fnmatch: both sides are already lowercased above, so
    # the platform-dependent normcase inside fnmatch would be a second,
    # invisible normalization.
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in PATTERNS)


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        # Malformed or empty stdin: a hook that tracebacks is noisier than
        # one that declines. task-list.py guards the identical call.
        return
    if not isinstance(data, dict):
        # json.load only raises for *malformed* JSON, so a valid non-object body
        # decodes fine and then has no .get -- the rule prose-writing.py
        # documents and these two hooks broke.
        return
    # `tool_response: null` is what PostToolUse sends for a rejected or aborted
    # tool call, so `or {}` rather than a default: the key is present and None.
    tool_input = data.get("tool_input") or {}
    tool_response = data.get("tool_response") or {}
    if not isinstance(tool_input, dict) or not isinstance(tool_response, dict):
        return
    file_path = tool_input.get("file_path") or tool_response.get("filePath")
    command = tool_input.get("command")
    if isinstance(file_path, str) and file_path:
        candidates = [file_path]
    elif isinstance(command, str) and command:
        # The Bash branch. Registered for it because sessions are routinely
        # instructed to edit files with sed, a heredoc or a short script
        # instead of the Write and Edit tools, and in such a session a hook
        # matching only Write|Edit never fires at all -- 22 commits of exactly
        # the work this exists to catch, zero firings.
        candidates = hook_lib.written_paths(command, data.get("cwd"))
    else:
        return

    if not any(promotable(candidate) for candidate in candidates):
        return
    if not hook_lib.claim_for(
        "claude-promotion-check",
        data.get("session_id"),
        data.get("agent_id"),
        "promote",
    ):
        return

    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": MESSAGE,
                }
            }
        )
    )


if __name__ == "__main__":
    main()
