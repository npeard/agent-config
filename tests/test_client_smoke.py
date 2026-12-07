"""Tests for scripts/client_smoke.py.

Fake `claude` and `codex` executables stand in for the hosts: no test may
reach a real CLI, since that spends the user's usage. PATH holds only the
fakes and a git shim, so a real CLI installed beside git cannot leak in.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import client_smoke
import installation_contract
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS = REPO_ROOT / "hooks"
MODEL_TEXT = "model text that must stay in the log"

# Appends FAKE_<HOST>_TRACE's lines to the repo's trace file, as the real
# hooks would, records argv, and exits FAKE_<HOST>_EXIT after FAKE_<HOST>_SLEEP.
FAKE = """
import json, os, sys, time
from pathlib import Path
host = Path(sys.argv[0]).stem.removeprefix("fake_").upper()
env = lambda key: os.environ.get(f"FAKE_{host}_{key}", "")
Path(env("ARGS")).write_text(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}))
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
        path = str(bin_dir)
    monkeypatch.setenv("PATH", path)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    def run(capsys, *, timeout="60", **fakes):
        for host, settings in fakes.items():
            launcher(bin_dir, host, "", FAKE)
            args = tmp_path / f"{host}-args.json"
            monkeypatch.setenv(f"FAKE_{host.upper()}_ARGS", str(args))
            for key, value in settings.items():
                monkeypatch.setenv(f"FAKE_{host.upper()}_{key.upper()}", value)
        code = client_smoke.main(["--home", str(home), "--timeout", timeout])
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


def test_no_host_on_path_skips_and_passes(hosts, capsys):
    code, _, lines, _ = hosts(capsys)
    assert code == 0
    assert statuses(lines) == {"claude": "SKIP", "codex": "SKIP"}


def test_missing_skills_name_the_repair(hosts, home, capsys):
    shutil.rmtree(home / ".agents" / "skills" / "simplify-changes")
    code, _, lines, _ = hosts(capsys, codex={"trace": ALL_HOOKS})
    assert code == 1
    assert "simplify-changes" in lines["FAIL  codex skills"]
    assert "run install.py" in lines["FAIL  codex skills"]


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
        client_smoke.GATE_BLOCKED,
    }
