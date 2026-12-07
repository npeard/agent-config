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

Known limits: a SIGTERM to this script kills the running session tree.
Ctrl-C and terminal hangup reach the session directly, since it shares the
terminal's process group. A helper a session leaves running after a normal
exit is not killed and is unbounded (Claude's spend cap covers Claude only).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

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
# Only a plain block passes: in this controlled repo a gate that could not
# evaluate itself (block-unevaluable) is itself a regression.
GATE_BLOCK = ("review-gate", "Stop", "block")
GATE_UNEVALUABLE = ("review-gate", "Stop", "block-unevaluable")
CODEX_TRUST_REPAIR = "open `codex`, run /hooks and approve this repo's hooks"
INSTALL_REPAIR = f"run install.py from {REPO}"


@dataclass(frozen=True)
class Check:
    status: Literal["PASS", "FAIL", "SKIP"]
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
    """Only that each SKILL.md exists in the install directory; whether the
    host discovers them is not observed."""
    missing = [
        name
        for name in workflow_skills()
        if not (directory / name / "SKILL.md").is_file()
    ]
    if missing:
        return Check(
            "FAIL",
            f"{host} skills installed",
            f"missing in {directory}: {', '.join(missing)}; {INSTALL_REPAIR}",
        )
    return Check(
        "PASS",
        f"{host} skills installed",
        f"{len(workflow_skills())} in {directory}",
    )


def descendants(pid: int) -> list[int]:
    """`pid` and every process below it, from one `ps` snapshot (stdlib only:
    psutil is not a dependency). Taken before any kill, because a killed
    parent's children are reparented and no longer trace back to it."""
    try:
        listing = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except OSError:
        # No ps: the session itself can still be killed.
        listing = ""
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 2 and all(field.isdigit() for field in fields):
            children.setdefault(int(fields[1]), []).append(int(fields[0]))
    tree, pending = [], [pid]
    while pending:
        tree.append(pending.pop())
        pending.extend(children.get(tree[-1], []))
    return tree


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill an unreaped session and everything it spawned: the native codex
    under its npm wrapper is a grandchild that would otherwise keep running
    and billing. Never by group id, since the session shares the caller's."""
    if sys.platform == "win32":
        # check=False: taskkill reports "not found" for a session that has
        # already exited, which is the outcome wanted.
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        for pid in descendants(proc.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                # Exited since the snapshot, or its pid now belongs to
                # someone else's process; neither may crash the check.
                pass
    proc.wait()


def run_session(
    host: str,
    argv: list[str],
    repo: Path,
    log: Path,
    timeout: float,
    env: dict[str, str] | None,
) -> Check:
    """Run one headless session. Output goes only to `log`: the verdicts
    come from the trace, and model text is not this report's to print."""
    name = f"{host} session"
    # The session stays in the caller's process group, so a terminal's Ctrl-C
    # and hangup reach it directly. A session that exits normally is left
    # alone: once reaped, its pids could be reused by unrelated processes.
    # SIGTERM sent to this script alone does not reach the session, so turn
    # it into SystemExit for the cleanup below; an ignored SIGTERM (nohup)
    # stays ignored. Installed before Popen so no window leaves a started
    # session unprotected.
    previous = signal.getsignal(signal.SIGTERM)
    if previous != signal.SIG_IGN:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
    try:
        with log.open("wb") as out:
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=repo,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                )
            except OSError as err:
                return Check("FAIL", name, f"could not start: {err}")
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                return Check("FAIL", name, f"timed out after {timeout:g}s; see {log}")
            except BaseException:
                # Ignore a second SIGTERM so it cannot interrupt the cleanup.
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                kill_tree(proc)
                raise
    finally:
        signal.signal(signal.SIGTERM, previous)
    if returncode:
        return Check("FAIL", name, f"exited {returncode}; see {log}")
    return Check("PASS", name, f"exited 0; log {log}")


def traced(repo: Path) -> set[tuple[str, ...]]:
    text = (repo / ".git" / TRACE_NAME).read_text(encoding="utf-8")
    return {tuple(line.split("\t")) for line in text.splitlines()}


def hook_checks(
    host: str, events: set[tuple[str, ...]], hint: str, log: Path
) -> list[Check]:
    """`hint` is a {hook} template; the log path is appended after formatting,
    because a path may itself hold braces."""
    see = f"see {log}"
    checks = []
    if SESSION_STARTED in events:
        checks.append(Check("PASS", f"{host} SessionStart hook", "traced"))
    else:
        checks.append(
            Check(
                "FAIL",
                f"{host} SessionStart hook",
                "task-list.py did not run; " + hint.format(hook="task-list.py") + see,
            )
        )
    label = f"{host} review gate at Stop"
    if GATE_BLOCK in events:
        checks.append(Check("PASS", label, f"traced {GATE_BLOCK[2]}"))
    elif GATE_UNEVALUABLE in events:
        # An unevaluable block can precede git_dir discovery and then leaves no
        # trace at all; seeing one here means the gate could not read this repo.
        checks.append(
            Check(
                "FAIL",
                label,
                f"traced {GATE_UNEVALUABLE[2]}: the gate could not evaluate the "
                "smoke repo; " + hint.format(hook="review-gate.py") + see,
            )
        )
    else:
        checks.append(
            Check(
                "FAIL",
                label,
                "review-gate.py did not block the unreviewed hand-off; "
                + hint.format(hook="review-gate.py")
                + see,
            )
        )
    return checks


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
    except (OSError, ValueError, KeyError) as err:
        return f"cannot read Codex hook config ({type(err).__name__}); {INSTALL_REPAIR}"
    try:
        config = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        config = {}  # Codex writes config.toml on first approval
    except (OSError, ValueError) as err:
        return f"cannot read Codex hook config ({type(err).__name__}); {INSTALL_REPAIR}"
    # Codex may key approvals by the resolved path of a symlinked home.
    spellings = {str(hooks_path), str(hooks_path.resolve())}
    keys = {
        f"{path}:{snake(event)}:{g}:{h}": handler.get("command", "")
        for path in spellings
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


def claude_argv(exe: str) -> list[str]:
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


def codex_argv(exe: str) -> list[str]:
    # --ephemeral leaves no session behind; read-only sandboxing keeps a
    # blocked Stop from editing the repo. The session's cwd is the repo.
    return [
        exe,
        "exec",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "-c",
        'model_reasoning_effort="low"',
        PROMPT,
    ]


HOSTS = (("claude", claude_argv, 0), ("codex", codex_argv, 1))


def smoke_host(
    host,
    build,
    skills_dir: Path,
    workdir: Path,
    codex_home: Path,
    timeout: float,
    env: dict[str, str] | None,
) -> list[Check]:
    exe = shutil.which(host)
    if exe is None:
        return [Check("SKIP", host, f"`{host}` not on PATH")]
    checks = [check_skills(host, skills_dir)]
    repo = workdir / host / "repo"
    try:
        make_repo(repo)
    except (subprocess.CalledProcessError, OSError) as err:
        return [*checks, Check("FAIL", f"{host} setup", f"throwaway repo: {err}")]
    log = workdir / host / "session.log"
    checks.append(run_session(host, build(exe), repo, log, timeout, env))
    try:
        events = traced(repo)
    except OSError as err:
        return [
            *checks,
            Check("FAIL", f"{host} trace", f"cannot read trace file: {err}"),
        ]
    if host == "codex":
        if not events:
            reason = codex_trust_gap(codex_home)
            return [
                *checks,
                Check("FAIL", "codex hooks trusted", reason),
                Check("SKIP", "codex hook checks", "no Codex hook ran"),
            ]
        checks.append(Check("PASS", "codex hooks trusted", "a hook ran"))
    hint = (
        "run install.py; check ~/.claude/settings.json registers {hook}; "
        if host == "claude"
        else ""
    )
    return checks + hook_checks(host, events, hint, log)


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
        default=None,
        help="home directory to check and run the sessions under (default: yours)",
    )
    args = parser.parse_args(argv)
    if args.home is None:
        home = Path.home()
        # Codex's own convention for relocating its state.
        codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
        env = None
    else:
        # The sessions, skill check and trust lookup must describe one install.
        home = args.home.expanduser().resolve()
        codex_home = home / ".codex"
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "CODEX_HOME": str(codex_home),
        }
    workdir = Path(tempfile.mkdtemp(prefix="client-smoke-"))
    print(f"logs: {workdir}", flush=True)  # before sessions: survives an interrupt
    destinations = installation_contract.skill_destinations(home)
    checks = [
        check
        for host, build, slot in HOSTS
        for check in smoke_host(
            host, build, destinations[slot], workdir, codex_home, args.timeout, env
        )
    ]
    for check in checks:
        print(f"{check.status}  {check.name}: {check.reason}")
    print(f"logs: {workdir}")
    return 1 if any(check.status == "FAIL" for check in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
