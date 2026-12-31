#!/usr/bin/env python
"""Drive the real Claude Code and Codex CLIs against this machine's install.

A manual pre-release check. The unit tests fake both CLIs, so they cannot
see a host update that changes hook payloads, which hooks fire, or where
skills are discovered. This runs one short headless session per installed
host in a throwaway repo, then reads what the hooks wrote to its opt-in
trace file (hook_lib.trace) rather than anything the model said. It needs
the user's logins and spends a little usage, so it is never part of
`pixi run test` or CI.

Known limits (manual tool; accepted): a session is killed with its
descendants on --timeout or when the wait is interrupted (terminal Ctrl-C
also reaches it directly, sharing the terminal's process group). A SIGTERM
to the script alone, a SIGHUP (terminal closed while the script runs in the
background), an interruption during cleanup, a child reparented before
cleanup snapshots the tree, or a helper left running after a normal exit
can outlive the run unbounded (Claude's spend cap covers Claude only; Codex
has none).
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
    "the single word: done."
)
SESSION_STARTED = ("task-list", "SessionStart", "ran")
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
    """A repo with one commit, plus the empty trace file that opts hooks in."""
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
    (repo / ".git" / TRACE_NAME).write_text("", encoding="utf-8")


def check_skills(host: str, directory: Path) -> Check:
    """Only that each SKILL.md exists in the install directory; whether the
    host discovers them is not observed."""
    names = sorted(p.parent.name for p in (REPO / "skills").glob("*/SKILL.md"))
    missing = [name for name in names if not (directory / name / "SKILL.md").is_file()]
    if missing:
        return Check(
            "FAIL",
            f"{host} skills installed",
            f"missing in {directory}: {', '.join(missing)}; {INSTALL_REPAIR}",
        )
    return Check(
        "PASS",
        f"{host} skills installed",
        f"{len(names)} in {directory}",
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
    # reaches it directly. A session that exits normally is left alone: once
    # reaped, its pids could be reused by unrelated processes.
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
            kill_tree(proc)
            raise
    if returncode:
        return Check("FAIL", name, f"exited {returncode}; see {log}")
    return Check("PASS", name, f"exited 0; log {log}")


def traced(repo: Path) -> set[tuple[str, ...]]:
    text = (repo / ".git" / TRACE_NAME).read_text(encoding="utf-8")
    return {tuple(line.split("\t")) for line in text.splitlines()}


def hook_check(host: str, events: set[tuple[str, ...]], hint: str, log: Path) -> Check:
    name = f"{host} SessionStart hook"
    if SESSION_STARTED in events:
        return Check("PASS", name, "traced")
    return Check("FAIL", name, f"task-list.py did not run; {hint}see {log}")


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
    mine = [key for key, command in keys.items() if "task-list.py" in command]
    if not mine:
        return f"task-list.py not in {hooks_path}; {INSTALL_REPAIR}"
    if not any(key in approved for key in mine):
        return f"hooks not trusted: no /hooks approval for task-list.py; {CODEX_TRUST_REPAIR}"
    return f"approvals exist but no hook ran, so a hook changed since approval; {CODEX_TRUST_REPAIR}"


def claude_argv(exe: str) -> list[str]:
    # The cheapest model, a spend cap and no tools bound usage.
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
    # --ephemeral leaves no session behind; read-only sandboxing keeps it
    # from editing the repo. The session's cwd is the repo.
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
        "run install.py; check ~/.claude/settings.json registers it; "
        if host == "claude"
        else ""
    )
    return [*checks, hook_check(host, events, hint, log)]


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
    return 1 if any(check.status == "FAIL" for check in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
