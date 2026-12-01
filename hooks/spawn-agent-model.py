#!/usr/bin/env python3
# claude-hook: PreToolUse spawn_agent
"""Require Codex `spawn_agent` calls to name a role and their history.

The Codex counterpart of agent-model.py, for a worse default. Omitting
`model` inherits the parent's model, and omitting `fork_turns` defaults to
`all`, so the child re-sends the parent's entire conversation on every turn.
In the picdev session of 2026-11-18, six spawns passed only `task_name` and
`message`. Every child ran gpt-6.2-sol/medium and began at 86k-155k tokens
of inherited context for briefs of about 2k characters. The tree read about
57M input tokens in 35 minutes, and the workspace ran out of credits.

Stating a model was not enough either. In the gyros sessions of
2026-11-30 and 2026-12-01 a denied spawn was retried with the parent's own
model, and when that was denied too, with a legacy model (gpt-5.6-sol):
any check on the model name is satisfied by naming some other model.
Codex's own spawn_agent guidance adds to this by telling the model not to
set `model` at all.

So a spawn now names an `agent_type` -- one of the roles in codex/agents/,
which the installer places in ~/.codex/agents/ -- and the role pins the
model and effort. Choosing a role is what Codex's guidance asks for, so
the hook and the tool stop pulling in opposite directions. `default` is
denied because it is the inherit-everything route, and so is a role name
with no file behind it, which Codex would only reject a round trip later.
For the task no role fits, a raw `model` with STRONG_MARKER and a reason
is allowed with or without a role.
`reasoning_effort` stays free: tuning effort within a role is cheap to get
wrong. `fork_turns` must still be stated.

The `# claude-hook:` marker line exists only to satisfy register_hooks' every-hook-declares
invariant: Claude Code has no tool named spawn_agent, so that entry never
fires. register_codex_hooks.py is what makes it live.
"""

import json
import sys
from pathlib import Path

import hook_lib

STRONG_MARKER = "[strong-model:"
# Read from the role files rather than listed here, so adding or retiring a
# role cannot leave this message naming roles that do not exist.
ROLES = sorted(
    p.stem
    for p in (Path(__file__).resolve().parent.parent / "codex" / "agents").glob(
        "*.toml"
    )
)


def reason() -> str:
    return (
        "Pass `agent_type` and `fork_turns` to spawn_agent. Pick the role that "
        f"fits the task ({', '.join(ROLES)}); each pins its own model, and the "
        "spawn_agent tool describes them. `default` inherits this session's "
        'model and is not allowed. Use `fork_turns: "none"` with a '
        "self-contained brief that gives files as absolute paths, unless the "
        "child truly needs the history. Leave `model` unset; if no role fits, "
        f"put `{STRONG_MARKER} <why>]` in the message."
    )


def stated(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    # Codex 0.170 reports the tool under its namespace, as
    # "collaborationspawn_agent" (probed 2026-11-18), so match the suffix.
    tool_name = data.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name.endswith("spawn_agent"):
        return
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    if not stated(tool_input.get("fork_turns")):
        hook_lib.deny(reason())
        return
    role = tool_input.get("agent_type")
    message = tool_input.get("message")
    if stated(tool_input.get("model")):
        allowed = isinstance(message, str) and STRONG_MARKER in message
        allowed = allowed and (
            not stated(role) or role.strip().lower() == "default" or role in ROLES
        )
    else:
        allowed = (
            role in ROLES
            if ROLES
            else stated(role) and role.strip().lower() != "default"
        )
    if not allowed:
        hook_lib.deny(reason())


if __name__ == "__main__":
    main()
