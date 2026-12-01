"""Contract tests for hooks/spawn-agent-model.py, run as a subprocess."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import run_hook

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "spawn-agent-model.py"
BRIEF = {"task_name": "t", "message": "m"}
ROLED = {**BRIEF, "agent_type": "worker", "fork_turns": "none"}


def denied(payload) -> bool:
    out = run_hook(HOOK, payload)
    if not out:
        return False
    block = json.loads(out)["hookSpecificOutput"]
    assert block["hookEventName"] == "PreToolUse"
    assert block["permissionDecision"] == "deny"
    return True


def spawn(tool_input) -> dict:
    return {"tool_name": "collaborationspawn_agent", "tool_input": tool_input}


@pytest.mark.parametrize(
    "tool_input",
    [
        BRIEF,
        {**BRIEF, "fork_turns": "none"},
        {**BRIEF, "agent_type": "worker"},
        {**ROLED, "agent_type": " "},
        {**ROLED, "agent_type": "default"},
        {**ROLED, "agent_type": "Default"},
        # The 2026-12-01 dodge: any model name satisfied a model-name check.
        {**ROLED, "model": "gpt-5.6-sol"},
        {**ROLED, "agent_type": "implementer"},
        {**ROLED, "agent_type": "Worker"},
        {**ROLED, "agent_type": "nope", "model": "m", "message": "[strong-model: x] m"},
    ],
)
def test_denies(tool_input):
    assert denied(spawn(tool_input))


@pytest.mark.parametrize(
    "tool_input",
    [
        ROLED,
        {**ROLED, "fork_turns": "all"},
        {**ROLED, "reasoning_effort": "high"},
        {**ROLED, "model": "gpt-6.2-astra", "message": "[strong-model: proof] m"},
        # The escape hatch the denial offers must be reachable without a role.
        {
            **BRIEF,
            "fork_turns": "none",
            "model": "gpt-6.2-astra",
            "message": "[strong-model: proof] m",
        },
    ],
)
def test_allows(tool_input):
    assert not denied(spawn(tool_input))


def test_matches_unprefixed_name():
    assert denied({"tool_name": "spawn_agent", "tool_input": BRIEF})


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        {"tool_name": "Bash", "tool_input": {}},
        spawn(None),
        spawn("{}"),
        {"tool_name": "collaborationwait_agent", "tool_input": {}},
    ],
)
def test_silent_on_other_input(payload):
    assert not denied(payload)


def test_denial_names_every_role_file():
    out = run_hook(HOOK, spawn(BRIEF))
    reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    for role in (HOOK.parent.parent / "codex" / "agents").glob("*.toml"):
        assert role.stem in reason
