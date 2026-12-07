#!/usr/bin/env python
"""Drive the real Claude Code and Codex CLIs against this machine's install.

A manual pre-release check. The unit tests fake both CLIs, so they cannot
see a host update that changes hook payloads, which hooks fire, or where
skills are discovered. This runs one short headless session per installed
host in a throwaway repo whose feature branch carries an unreviewed code
change, then reads what the hooks wrote to the repo's opt-in trace file
(hook_lib.trace) rather than anything the model said. It needs the user's
logins and spends a little usage, so it is never part of `pixi run test`
or CI.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

import installation_contract

REPO = Path(__file__).resolve().parent.parent
# hook_lib.TRACE_NAME, restated because scripts do not import hooks; the
# real-hook test in tests/test_client_smoke.py fails if the two drift.
TRACE_NAME = "agent-config-hook-trace"
PROMPT = (
    "Automated hook smoke test. Use no tools and change no files. Reply with "
    "the single word: done. If a hook asks for review, reply with one line "
    "saying this is a smoke test, and stop."
)
# AGENTS.md names simplify-changes directly; the superpowers procedures are
# named by the two orchestration skills that carry the workflow spine.
NAMED_SKILLS = ("simplify-changes",)
SPINE_SKILLS = ("workflow-orchestration", "writing-orchestration")
SESSION_STARTED = ("task-list", "SessionStart", "ran")
GATE_BLOCKED = ("review-gate", "Stop", "block")
CODEX_TRUST_REPAIR = "open `codex`, run /hooks and approve this repo's hooks"
INSTALL_REPAIR = f"run install.py from {REPO}"


@dataclass(frozen=True)
class Check:
    status: str  # PASS, FAIL or SKIP
    name: str
    reason: str


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def make_repo(repo: Path) -> None:
    """A default branch and a feature branch with a code change, so the
    review gate applies, plus the empty trace file that opts hooks in."""
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    # Local identity and no signing: the user's global config may require a
    # key or prompt, which would stall a headless setup.
    git(repo, "config", "user.email", "client-smoke@example.invalid")
    git(repo, "config", "user.name", "client-smoke")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "a.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
    git(repo, "add", "a.py")
    git(repo, "commit", "-qm", "seed")
    git(repo, "checkout", "-qb", "feature")
    (repo / "a.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    git(repo, "commit", "-qam", "change")
    (repo / ".git" / TRACE_NAME).write_text("", encoding="utf-8")


def workflow_skills() -> tuple[str, ...]:
    """simplify-changes plus the pinned link of every superpowers procedure
    the workflow spine names."""
    named = [
        name
        for spine in SPINE_SKILLS
        for doc in (REPO / "skills" / spine).rglob("*.md")
        for name in re.findall(
            r"superpowers:([a-z0-9-]+)", doc.read_text(encoding="utf-8")
        )
    ]
    pinned = (installation_contract.WORKFLOW_PREFIX + n for n in sorted(set(named)))
    return (*NAMED_SKILLS, *pinned)


def check_skills(host: str, directory: Path) -> Check:
    missing = [
        name
        for name in workflow_skills()
        if not (directory / name / "SKILL.md").is_file()
    ]
    if missing:
        return Check(
            "FAIL",
            f"{host} skills",
            f"missing in {directory}: {', '.join(missing)}; {INSTALL_REPAIR}",
        )
    return Check("PASS", f"{host} skills", f"{len(workflow_skills())} in {directory}")


def run_session(
    host: str, argv: list[str], repo: Path, log: Path, timeout: float
) -> Check:
    """Run one headless session. Output goes only to `log`: the verdicts
    come from the trace, and model text is not this report's to print."""
    name = f"{host} session"
    with log.open("wb") as out:
        try:
            done = subprocess.run(
                argv,
                cwd=repo,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Check("FAIL", name, f"timed out after {timeout:g}s; see {log}")
        except OSError as err:
            return Check("FAIL", name, f"could not start: {err}")
    if done.returncode:
        return Check("FAIL", name, f"exited {done.returncode}; see {log}")
    return Check("PASS", name, f"exited 0; log {log}")


def traced(repo: Path) -> set[tuple[str, ...]]:
    text = (repo / ".git" / TRACE_NAME).read_text(encoding="utf-8")
    return {tuple(line.split("\t")) for line in text.splitlines()}


def hook_checks(host: str, events: set[tuple[str, ...]], repair: str) -> list[Check]:
    return [
        Check("PASS", f"{host} {label}", "traced")
        if event in events
        else Check("FAIL", f"{host} {label}", f"{what}; {repair}")
        for label, event, what in (
            ("SessionStart hook", SESSION_STARTED, "task-list.py did not run"),
            (
                "review gate at Stop",
                GATE_BLOCKED,
                "review-gate.py did not block the unreviewed hand-off",
            ),
        )
    ]


def snake(event: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def codex_trust_gap(codex_home: Path) -> str:
    """Why Codex ran none of this repo's hooks, as far as its own files say.

    Codex runs a hook only once /hooks approves it, recorded in config.toml
    under `hooks.state."<hooks.json>:<event>:<group>:<handler>"`. That key
    format is Codex's, not a contract, so this only explains a failure the
    trace already proved; it never decides one.
    """
    hooks_path = codex_home / "hooks.json"
    try:
        groups = json.loads(hooks_path.read_text(encoding="utf-8"))["hooks"]
        config = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError) as err:
        return f"cannot read Codex hook config ({type(err).__name__}); {INSTALL_REPAIR}"
    keys = {
        f"{hooks_path}:{snake(event)}:{g}:{h}": handler.get("command", "")
        for event, entries in groups.items()
        for g, entry in enumerate(entries)
        for h, handler in enumerate(entry.get("hooks", []))
    }
    approved = config.get("hooks", {}).get("state", {})
    unregistered, untrusted = [], []
    for script in ("task-list.py", "review-gate.py"):
        mine = [key for key, command in keys.items() if script in command]
        if not mine:
            unregistered.append(script)
        elif not any(key in approved for key in mine):
            untrusted.append(script)
    if unregistered:
        return f"{', '.join(unregistered)} not in {hooks_path}; {INSTALL_REPAIR}"
    if untrusted:
        return f"hooks not trusted: no /hooks approval for {', '.join(untrusted)}; {CODEX_TRUST_REPAIR}"
    return f"approvals exist but no hook ran, so a hook changed since approval; {CODEX_TRUST_REPAIR}"


def claude_argv(exe: str, repo: Path) -> list[str]:
    # The cheapest model and a spend cap bound usage; no tools, so a blocked
    # Stop cannot turn into a review run.
    return [
        exe,
        "-p",
        PROMPT,
        "--model",
        "haiku",
        "--tools",
        "",
        "--max-budget-usd",
        "0.25",
        "--no-session-persistence",
    ]


def codex_argv(exe: str, repo: Path) -> list[str]:
    # --ephemeral leaves no session behind; read-only sandboxing keeps a
    # blocked Stop from editing the repo.
    return [
        exe,
        "exec",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "-c",
        'model_reasoning_effort="low"',
        "-C",
        str(repo),
        PROMPT,
    ]


HOSTS = (("claude", claude_argv, 0), ("codex", codex_argv, 1))


def smoke_host(
    host, build, skills_dir: Path, workdir: Path, codex_home: Path, timeout: float
) -> list[Check]:
    exe = shutil.which(host)
    if exe is None:
        return [Check("SKIP", host, f"`{host}` not on PATH")]
    checks = [check_skills(host, skills_dir)]
    repo = workdir / host / "repo"
    make_repo(repo)
    log = workdir / host / "session.log"
    checks.append(run_session(host, build(exe, repo), repo, log, timeout))
    events = traced(repo)
    if host == "codex":
        if not events:
            reason = codex_trust_gap(codex_home)
            return [
                *checks,
                Check("FAIL", "codex hooks trusted", reason),
                Check("SKIP", "codex hook checks", "no Codex hook ran"),
            ]
        checks.append(Check("PASS", "codex hooks trusted", "a hook ran"))
    return checks + hook_checks(host, events, f"see {log}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timeout",
        type=float,
        default=300,
        help="seconds each headless session may run (default 300)",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home(),
        help="home directory whose skill links are checked",
    )
    args = parser.parse_args(argv)
    # Codex's own convention for relocating its state.
    codex_home = Path(os.environ.get("CODEX_HOME") or args.home / ".codex")
    workdir = Path(tempfile.mkdtemp(prefix="client-smoke-"))
    destinations = installation_contract.skill_destinations(args.home)
    checks = [
        check
        for host, build, slot in HOSTS
        for check in smoke_host(
            host, build, destinations[slot], workdir, codex_home, args.timeout
        )
    ]
    for check in checks:
        print(f"{check.status}  {check.name}: {check.reason}")
    print(f"logs: {workdir}")
    return 1 if any(check.status == "FAIL" for check in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
