"""Tests for scripts/client_smoke.py.

Fake `claude` and `codex` executables stand in for the hosts: no test may
reach a real CLI, since that spends the user's usage. PATH holds only the
fakes and git and ps shims, so a real CLI installed beside git cannot leak in.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import client_smoke
import installation_contract
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS = REPO_ROOT / "hooks"
MODEL_TEXT = "model text that must stay in the log"

# Appends FAKE_<HOST>_TRACE's lines to the repo's trace file, as the real
# hooks would, records argv and env, optionally leaves a long-lived child
# behind (the npm-wrapper shape), and exits FAKE_<HOST>_EXIT after FAKE_<HOST>_SLEEP.
FAKE = """
import json, os, sys, time
from pathlib import Path
host = Path(sys.argv[0]).stem.removeprefix("fake_").upper()
env = lambda key: os.environ.get(f"FAKE_{host}_{key}", "")
Path(env("ARGS")).write_text(json.dumps({
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "env": {k: os.environ.get(k) for k in ("HOME", "CODEX_HOME")},
}))
if env("CHILD_PID"):
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(env("CHILD_PID")).write_text(str(child.pid))
time.sleep(float(env("SLEEP") or 0))
trace = env("TRACE")
if trace:
    with open(Path.cwd() / ".git" / "agent-config-hook-trace", "a") as out:
        out.write(trace.replace("|", "\\t").replace(";", "\\n") + "\\n")
print("MODEL_TEXT")
sys.exit(int(env("EXIT") or 0))
""".replace("MODEL_TEXT", MODEL_TEXT)

ALL_HOOKS = "task-list|SessionStart|ran;review-gate|Stop|block"


def launcher(bin_dir: Path, name: str, target: str, body: str | None) -> None:
    """A POSIX executable or a Windows .cmd, as tests/test_review_gate.py does;
    with no body, a link to `target`."""
    if body is None:
        (bin_dir / name).symlink_to(target)
    elif sys.platform == "win32":
        script = bin_dir / f"fake_{name}.py"
        script.write_text(body)
        (bin_dir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" %*\n')
    else:
        path = bin_dir / name
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(0o755)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A home whose skill links are all present and whose Codex hooks are trusted."""
    home = tmp_path / "home"
    for directory in installation_contract.skill_destinations(home):
        for name in client_smoke.workflow_skills():
            (directory / name).mkdir(parents=True)
            (directory / name / "SKILL.md").write_text("---\nname: x\n---\n")
    trust_codex(home, approved=True)
    return home


def trust_codex(home: Path, approved: bool) -> None:
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    hooks_path = codex_home / "hooks.json"
    hooks = {
        "hooks": {
            "SessionStart": [{"hooks": [{"command": "python hooks/task-list.py"}]}],
            "Stop": [
                {"hooks": [{"command": "python hooks/notify.py"}]},
                {"hooks": [{"command": "python hooks/review-gate.py"}]},
            ],
        }
    }
    hooks_path.write_text(json.dumps(hooks))
    keys = [f"{hooks_path}:session_start:0:0", f"{hooks_path}:stop:1:0"]
    state = "".join(
        f'[hooks.state."{key}"]\ntrusted_hash = "sha256:0"\n'
        for key in (keys if approved else [])
    )
    (codex_home / "config.toml").write_text(state.replace("\\", "\\\\"))


@pytest.fixture
def hosts(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch):
    """Install fakes for the named hosts, run the smoke, return its result."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        # CreateProcess finds only git.exe, so a .cmd shim would not serve.
        path = f"{bin_dir}{os.pathsep}{Path(shutil.which('git')).parent}"
    else:
        launcher(bin_dir, "git", shutil.which("git"), None)
        launcher(bin_dir, "ps", shutil.which("ps"), None)
        path = str(bin_dir)
    monkeypatch.setenv("PATH", path)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    def run(capsys, *, timeout="60", home_arg=None, **fakes):
        for host, settings in fakes.items():
            launcher(bin_dir, host, "", FAKE)
            args = tmp_path / f"{host}-args.json"
            monkeypatch.setenv(f"FAKE_{host.upper()}_ARGS", str(args))
            for key, value in settings.items():
                monkeypatch.setenv(f"FAKE_{host.upper()}_{key.upper()}", value)
        code = client_smoke.main(
            ["--home", home_arg or str(home), "--timeout", timeout]
        )
        out = capsys.readouterr().out
        lines = {line.split(":")[0]: line for line in out.splitlines() if ":" in line}
        called = {
            host: json.loads((tmp_path / f"{host}-args.json").read_text())
            for host in fakes
            if (tmp_path / f"{host}-args.json").exists()
        }
        return code, out, lines, called

    return run


def statuses(lines: dict[str, str]) -> dict[str, str]:
    return {
        name.split("  ", 1)[1]: line.split()[0]
        for name, line in lines.items()
        if "  " in name
    }


def test_both_hosts_pass_and_model_text_stays_in_the_log(hosts, capsys):
    code, out, lines, called = hosts(
        capsys, claude={"trace": ALL_HOOKS}, codex={"trace": ALL_HOOKS}
    )
    assert code == 0
    assert set(statuses(lines).values()) == {"PASS"}, out
    assert MODEL_TEXT not in out
    logs = Path(lines["logs"].split(": ", 1)[1])
    assert MODEL_TEXT in (logs / "claude" / "session.log").read_text()
    # Bounded, headless, and in the throwaway repo.
    assert called["claude"]["argv"][:2] == ["-p", client_smoke.PROMPT]
    assert "--max-budget-usd" in called["claude"]["argv"]
    assert called["codex"]["argv"][:4] == [
        "exec",
        "--ephemeral",
        "--sandbox",
        "read-only",
    ]
    assert Path(called["codex"]["cwd"]) == (logs / "codex" / "repo").resolve()


def test_a_missing_block_fails_and_names_the_log(hosts, capsys):
    code, _, lines, _ = hosts(capsys, claude={"trace": "task-list|SessionStart|ran"})
    assert code == 1
    assert statuses(lines)["claude review gate at Stop"] == "FAIL"
    assert "session.log" in lines["FAIL  claude review gate at Stop"]
    assert statuses(lines)["claude SessionStart hook"] == "PASS"
    assert statuses(lines)["codex"] == "SKIP"


def test_untrusted_codex_hooks_are_reported_as_such(hosts, home, capsys):
    trust_codex(home, approved=False)
    code, _, lines, _ = hosts(capsys, codex={})
    assert code == 1
    assert "hooks not trusted" in lines["FAIL  codex hooks trusted"]
    assert "review-gate.py" in lines["FAIL  codex hooks trusted"]
    assert statuses(lines)["codex hook checks"] == "SKIP"


def test_trusted_codex_hooks_that_never_ran_point_at_stale_approval(hosts, capsys):
    _, _, lines, _ = hosts(capsys, codex={})
    assert "changed since approval" in lines["FAIL  codex hooks trusted"]


def test_a_failed_session_fails(hosts, capsys):
    code, _, lines, _ = hosts(capsys, claude={"trace": ALL_HOOKS, "exit": "3"})
    assert code == 1
    assert "exited 3" in lines["FAIL  claude session"]


def test_a_stalled_session_times_out(hosts, capsys):
    code, _, lines, _ = hosts(capsys, timeout="1", claude={"sleep": "3"})
    assert code == 1
    assert "timed out after 1s" in lines["FAIL  claude session"]


def wait_for(path):
    """Block until the fake has recorded its grandchild, so no assertion
    depends on how fast the interpreter starts."""
    deadline = time.monotonic() + 30
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def assert_gone(pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not alive(pid):
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("the grandchild outlived the session")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")
def test_a_timeout_kills_the_session_and_its_grandchild(
    hosts, tmp_path, capsys, monkeypatch
):
    pidfile = tmp_path / "child.pid"
    real_kill = client_smoke.kill_tree
    killed = []

    def kill_once_the_child_exists(proc):
        wait_for(pidfile)
        real_kill(proc)
        killed.append(proc)

    monkeypatch.setattr(client_smoke, "kill_tree", kill_once_the_child_exists)
    hosts(capsys, timeout="1", claude={"sleep": "30", "child_pid": str(pidfile)})
    assert killed[0].returncode == -signal.SIGKILL
    assert_gone(int(pidfile.read_text()))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")
def test_a_normal_exit_signals_nothing(hosts, tmp_path, capsys):
    pidfile = tmp_path / "child.pid"
    hosts(capsys, claude={"trace": ALL_HOOKS, "child_pid": str(pidfile)})
    pid = int(pidfile.read_text())
    try:
        assert alive(pid)
    finally:
        os.kill(pid, signal.SIGKILL)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_the_session_shares_the_terminal_process_group(monkeypatch, tmp_path):
    """Ctrl-C and hangup reach the session only through the caller's group."""
    groups = []
    real_wait = subprocess.Popen.wait

    def wait(self, timeout=None):
        groups.append(os.getpgid(self.pid))
        return real_wait(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    argv = [sys.executable, "-c", "import time; time.sleep(0.5)"]
    client_smoke.run_session("x", argv, tmp_path, tmp_path / "log", 60, None)
    assert groups[0] == os.getpgrp()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")
def test_ctrl_c_during_the_wait_kills_the_session_tree(monkeypatch, tmp_path):
    pidfile = tmp_path / "child.pid"
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE)
    monkeypatch.setenv("FAKE_CLAUDE_ARGS", str(tmp_path / "args.json"))
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "60")
    monkeypatch.setenv("FAKE_CLAUDE_CHILD_PID", str(pidfile))
    started = []
    real_wait = subprocess.Popen.wait

    def wait(self, timeout=None):
        if timeout is None:
            return real_wait(self)
        started.append(self)
        wait_for(pidfile)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        client_smoke.run_session(
            "x", [sys.executable, str(fake)], tmp_path, tmp_path / "log", 60, None
        )
    assert started[0].poll() is not None
    assert_gone(int(pidfile.read_text()))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_during_the_wait_kills_the_session_tree(monkeypatch, tmp_path):
    pidfile = tmp_path / "child.pid"
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE)
    monkeypatch.setenv("FAKE_CLAUDE_ARGS", str(tmp_path / "args.json"))
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "60")
    monkeypatch.setenv("FAKE_CLAUDE_CHILD_PID", str(pidfile))
    real_wait = subprocess.Popen.wait

    def wait(self, timeout=None):
        if timeout is None:
            return real_wait(self)
        wait_for(pidfile)
        os.kill(os.getpid(), signal.SIGTERM)
        return real_wait(self, 30)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit):
        client_smoke.run_session(
            "x", [sys.executable, str(fake)], tmp_path, tmp_path / "log", 60, None
        )
    assert signal.getsignal(signal.SIGTERM) == before
    assert_gone(int(pidfile.read_text()))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")
@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_a_tree_member_that_cannot_be_signalled_is_skipped(monkeypatch, error):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    unkillable = 2**22 + 7
    real_kill = os.kill

    def kill(pid, signum):
        if pid == unkillable:
            raise error
        real_kill(pid, signum)

    monkeypatch.setattr(client_smoke, "descendants", lambda pid: [unkillable, pid])
    monkeypatch.setattr(os, "kill", kill)
    client_smoke.kill_tree(proc)
    assert proc.returncode == -signal.SIGKILL


def test_a_setup_failure_is_a_fail_check_and_the_other_host_still_runs(
    hosts, capsys, monkeypatch
):
    real = client_smoke.make_repo

    def broken(repo):
        if "claude" in repo.parts:
            raise subprocess.CalledProcessError(128, ["git", "init"])
        real(repo)

    monkeypatch.setattr(client_smoke, "make_repo", broken)
    code, _, lines, _ = hosts(capsys, claude={}, codex={"trace": ALL_HOOKS})
    assert code == 1
    assert "git" in lines["FAIL  claude setup"]
    assert statuses(lines)["codex review gate at Stop"] == "PASS"


def test_an_unwritten_trace_file_is_a_fail_check(hosts, capsys, monkeypatch):
    monkeypatch.setattr(
        client_smoke, "traced", lambda repo: (repo / "gone").read_text()
    )
    code, _, lines, _ = hosts(capsys, claude={})
    assert code == 1
    assert "trace" in lines["FAIL  claude trace"]


def test_the_unevaluable_block_fails_and_is_named(hosts, capsys):
    unevaluable = "task-list|SessionStart|ran;review-gate|Stop|block-unevaluable"
    code, _, lines, _ = hosts(capsys, claude={"trace": unevaluable})
    assert code == 1
    assert "block-unevaluable" in lines["FAIL  claude review gate at Stop"]


def test_claude_hook_failures_name_the_install_repair(hosts, capsys):
    _, _, lines, _ = hosts(capsys, claude={})
    for name in ("claude SessionStart hook", "claude review gate at Stop"):
        line = lines[f"FAIL  {name}"]
        assert "install.py" in line and "settings.json" in line


def test_the_skills_check_says_it_only_looks_at_the_install_dir(hosts, capsys):
    _, _, lines, _ = hosts(capsys, codex={"trace": ALL_HOOKS})
    assert "PASS  codex skills installed" in lines


def test_missing_codex_config_means_no_approvals_yet(hosts, home, capsys):
    (home / ".codex" / "config.toml").unlink()
    _, _, lines, _ = hosts(capsys, codex={})
    assert "hooks not trusted" in lines["FAIL  codex hooks trusted"]
    assert "/hooks" in lines["FAIL  codex hooks trusted"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_a_symlinked_codex_home_matches_approvals_keyed_by_the_real_path(tmp_path):
    base = tmp_path / "base"
    trust_codex(base, approved=True)  # keys name the real directory
    link = tmp_path / "link"
    link.symlink_to((base / ".codex").resolve())
    assert "changed since approval" in client_smoke.codex_trust_gap(link)


def test_explicit_home_reaches_the_sessions_and_codex_home_follows_it(
    hosts, home, capsys
):
    _, _, _, called = hosts(
        capsys, claude={"trace": ALL_HOOKS}, codex={"trace": ALL_HOOKS}
    )
    for host in ("claude", "codex"):
        assert called[host]["env"] == {
            "HOME": str(home),
            "CODEX_HOME": str(home / ".codex"),
        }


def test_home_is_expanded_and_resolved(hosts, home, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(home.parent))
    monkeypatch.setenv("USERPROFILE", str(home.parent))  # Windows expanduser
    _, _, _, called = hosts(capsys, claude={"trace": ALL_HOOKS}, home_arg="~/home")
    assert called["claude"]["env"]["HOME"] == str(home.resolve())


def test_no_host_on_path_skips_and_passes(hosts, capsys):
    code, _, lines, _ = hosts(capsys)
    assert code == 0
    assert statuses(lines) == {"claude": "SKIP", "codex": "SKIP"}


def test_missing_skills_name_the_repair(hosts, home, capsys):
    shutil.rmtree(home / ".agents" / "skills" / "simplify-changes")
    code, _, lines, _ = hosts(capsys, codex={"trace": ALL_HOOKS})
    assert code == 1
    assert "simplify-changes" in lines["FAIL  codex skills installed"]
    assert "run install.py" in lines["FAIL  codex skills installed"]


def test_workflow_skills_include_the_pinned_procedures_the_spine_names():
    names = client_smoke.workflow_skills()
    assert "simplify-changes" in names
    assert "agent-config-superpowers-brainstorming" in names


def hook(name: str, repo: Path, event: str) -> None:
    payload = {
        "cwd": str(repo),
        "hook_event_name": event,
        "session_id": uuid.uuid4().hex,
    }
    subprocess.run(
        [sys.executable, str(HOOKS / name)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )


def test_the_real_hooks_trace_what_the_smoke_reads(tmp_path: Path):
    """The smoke repo is one the gate applies to, and the real hooks write
    the very lines the smoke looks for."""
    repo = tmp_path / "repo"
    client_smoke.make_repo(repo)
    hook("task-list.py", repo, "SessionStart")
    hook("review-gate.py", repo, "Stop")
    assert client_smoke.traced(repo) == {
        client_smoke.SESSION_STARTED,
        client_smoke.GATE_BLOCK,
    }


def test_a_log_path_with_braces_does_not_break_the_repair_text(tmp_path):
    log = tmp_path / "{x}" / "}session.log"
    checks = client_smoke.hook_checks("claude", set(), "check {hook}; ", log)
    fails = [c for c in checks if c.status == "FAIL"]
    assert fails and all(str(log) in c.reason for c in fails)
