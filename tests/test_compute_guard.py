"""Tests for hooks/compute-guard.py.

The silent cases carry the weight: a hook that denied `grep -n pytest` or noted
`cat bench.md` would disturb ordinary work. Inputs follow the documented
hook contract: PreToolUse carries `tool_input.command`, PostToolUse adds
`duration_ms`. Load and ps are injected by patching the module's functions.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import run_hook

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "compute-guard.py"

_spec = importlib.util.spec_from_file_location("compute_guard", HOOK)
compute_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compute_guard)

CAPS = compute_guard.CAPS
REAL_TOP_PROCESSES = compute_guard.top_processes


@pytest.fixture(autouse=True)
def quiet_machine(monkeypatch):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (1.0, 1.0, 1.0))
    monkeypatch.setattr(compute_guard.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(compute_guard, "top_processes", lambda count: [])


def out(event, command, monkeypatch, capsys, **extra) -> dict | None:
    payload = {
        "hook_event_name": event,
        "tool_name": "Bash",
        "tool_input": {"command": command},
        **extra,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    text = capsys.readouterr().out.strip()
    return json.loads(text)["hookSpecificOutput"] if text else None


def pre(command, monkeypatch, capsys):
    return out("PreToolUse", command, monkeypatch, capsys)


def post(command, seconds, monkeypatch, capsys):
    return out("PostToolUse", command, monkeypatch, capsys, duration_ms=seconds * 1000)


@pytest.mark.parametrize(
    "command",
    [
        "pytest -n auto",
        "pytest -n 4 tests/",
        "pytest -n4",
        "python -m pytest --numprocesses=8",
        "pytest --numprocesses 8",
        "pixi run pytest -nauto",
        "cd repo && uv run pytest -n auto -q",
        "timeout 900 pytest -n 8",
        "timeout -k 5 --signal=INT 900 pytest -n 8",
        "nice pytest -n 8",
        "nice -n 10 pytest -n 8",
        "nohup pytest -n 8",
        "env -i pytest -n 8",
        "env -u FOO BAR=1 pytest -n 8",
        "time -p pytest -n 8",
        "/usr/bin/time -l pytest -n 8",
        "python -X dev -m pytest -n 4",
        "python -O -u -m pytest -n 4",
    ],
)
def test_uncapped_xdist_is_denied_with_the_capped_command(command, monkeypatch, capsys):
    block = pre(command, monkeypatch, capsys)
    assert block["permissionDecision"] == "deny"
    assert CAPS in block["permissionDecisionReason"]
    assert command in block["permissionDecisionReason"]
    assert "updatedInput" not in block


@pytest.mark.parametrize(
    "command",
    ["pytest -n 4", "cd r && pytest -n 4", "(pytest -n 4)", "{ pytest -n 4; }"],
)
def test_the_capped_command_is_exported_and_stays_valid_shell(
    command, monkeypatch, capsys
):
    reason = pre(command, monkeypatch, capsys)["permissionDecisionReason"]
    fixed = reason.split("Re-issue as: ", 1)[1]
    assert fixed == f"export {CAPS}; {command}"
    subprocess.run(["bash", "-n", "-c", fixed], check=True)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n pytest tests/log.txt",
        "pytest tests/",
        "pytest -n 0",
        "pytest -k 'not slow' -x",
        f"{CAPS} pytest -n 4",
        "export OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1; pytest -n 4",
        "echo pytest -n 4",
    ],
)
def test_other_commands_are_not_denied(command, monkeypatch, capsys):
    assert pre(command, monkeypatch, capsys) is None


def test_an_exported_cap_in_the_environment_allows_xdist(monkeypatch, capsys):
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    monkeypatch.setenv("VECLIB_MAXIMUM_THREADS", "1")
    assert pre("pytest -n auto", monkeypatch, capsys) is None


def test_omp_alone_caps_off_darwin_but_not_on_it(monkeypatch, capsys):
    command = "OMP_NUM_THREADS=1 pytest -n auto"
    monkeypatch.setattr(compute_guard.sys, "platform", "linux")
    assert pre(command, monkeypatch, capsys) is None
    # Accelerate reads VECLIB_MAXIMUM_THREADS and ignores OMP.
    monkeypatch.setattr(compute_guard.sys, "platform", "darwin")
    assert pre(command, monkeypatch, capsys)["permissionDecision"] == "deny"


BENCHMARKS = [
    "hyperfine 'python a.py'",
    "python -m timeit -s 'x=1' 'x+1'",
    "pytest --benchmark-only",
    "pytest -m benchmark",
    "python scripts/bench_fft.py",
    "python benchmarks/run.py --n 5",
    "python scripts/timing_study.py",
    "pixi run bench",
    "time ./solver input.dat",
    "OMP_NUM_THREADS=1 python benchmark.py",
    "pixi run benchmark",
    "python bench_fft.py",
    "pytest -m 'benchmark and not slow'",
    "timeout 900 python bench_fft.py",
    "python sims/scaling_bench.py",
]


@pytest.mark.parametrize("command", BENCHMARKS)
def test_a_benchmark_under_heavy_load_gets_load_and_processes(
    command, monkeypatch, capsys
):
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (9.5, 7.25, 3.0))
    monkeypatch.setattr(compute_guard, "top_processes", lambda count: ["99.0 123"])
    block = pre(command, monkeypatch, capsys)
    assert "permissionDecision" not in block  # never stops the session
    reason = block["additionalContext"]
    assert "9.5" in reason and "7.2" in reason and "8 cores" in reason
    assert "99.0 123" in reason


def test_a_subagent_is_denied_under_heavy_load(monkeypatch, capsys):
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (9.5, 7.25, 3.0))
    monkeypatch.setattr(compute_guard, "top_processes", REAL_TOP_PROCESSES)

    def ps(args, **kwargs):
        assert args == ["ps", "-Ao", "pcpu,pid"]
        # Even if ps returns extra fields, the reason must contain only numbers.
        return subprocess.CompletedProcess(
            args, 0, stdout="%CPU PID COMMAND\n99.8 123 python --dummy-argument\n"
        )

    monkeypatch.setattr(subprocess, "run", ps)
    block = out("PreToolUse", "hyperfine x", monkeypatch, capsys, agent_id="agent-1")
    assert block["permissionDecision"] == "deny"
    reason = block["permissionDecisionReason"]
    assert "9.5" in reason and "99.8 123" in reason
    assert "--dummy-argument" not in reason


@pytest.mark.parametrize("command", BENCHMARKS)
def test_a_benchmark_under_light_load_passes(command, monkeypatch, capsys):
    assert pre(command, monkeypatch, capsys) is None


@pytest.mark.parametrize(
    "command",
    [
        "grep -rn benchmark src/",
        "cat benchmarks/README.md",
        "git add bench_notes.py",
        "pytest tests/test_timing.py",
        'git commit -m "add benchmark harness"',
        "pytest -m 'not benchmark'",
        "pixi add pytest-benchmark",
        "uv pip install pytest-benchmark",
        "uv run --with timing x.py",
        'pixi run python -c "print(timing)"',
        "python train.py",
        "pixi run workbench",
        "timeout 20 pixi run workbench",
        "python sims/workbench/workbench_app.py",
        "ls",
    ],
)
def test_commands_that_only_mention_benchmarks_pass_under_heavy_load(
    command, monkeypatch, capsys
):
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (50.0, 50.0, 50.0))
    assert pre(command, monkeypatch, capsys) is None


def test_load_at_the_threshold_passes(monkeypatch, capsys):
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (4.0, 4.0, 4.0))
    assert pre("hyperfine x", monkeypatch, capsys) is None


def test_missing_loadavg_is_silent(monkeypatch, capsys):
    def unsupported():
        raise OSError

    monkeypatch.setattr(compute_guard, "loadavg", unsupported)
    assert pre("hyperfine x", monkeypatch, capsys) is None


def test_ps_output_is_numeric_and_ranked_by_cpu(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a, 0, stdout="%CPU PID\n1.0 1\n80.5 2\n99.9 bogus\n5.0 3\n"
        ),
    )
    assert REAL_TOP_PROCESSES(2) == ["80.5 2", "5.0 3"]


def test_ps_failure_is_tolerated(monkeypatch):
    import subprocess

    def boom(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", boom)
    assert REAL_TOP_PROCESSES(5) == []


@pytest.mark.parametrize(
    "command",
    ["pytest tests/", "pixi run test", "pixi run test-all", "python -m pytest -x"],
)
def test_a_long_test_run_gets_context(command, monkeypatch, capsys):
    block = post(command, 300, monkeypatch, capsys)
    assert block["hookEventName"] == "PostToolUse"
    context = block["additionalContext"]
    assert (
        "300 s" in context and "--durations=15" in context and "thread caps" in context
    )


@pytest.mark.parametrize("command", ["pytest tests/", "pixi run test"])
def test_a_short_test_run_gets_no_context(command, monkeypatch, capsys):
    assert post(command, 120, monkeypatch, capsys) is None


@pytest.mark.parametrize(
    "command", ["python train.py", "grep -n pytest log", "sleep 200"]
)
def test_a_long_command_that_is_not_a_test_run_gets_no_context(
    command, monkeypatch, capsys
):
    assert post(command, 600, monkeypatch, capsys) is None


@pytest.mark.parametrize("body", ["", "not json", "[1]", "null"])
def test_unusable_stdin_is_silent_with_a_clean_exit(body):
    assert run_hook(HOOK, body) == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"hook_event_name": "PreToolUse", "tool_name": "Bash"},
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"command": "pytest -n 4"},
        },
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest"},
        },
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": 5},
        },
    ],
)
def test_malformed_or_foreign_input_is_silent(payload):
    assert run_hook(HOOK, payload) == ""


def test_the_deny_contract_holds_as_a_subprocess():
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "pytest -n auto"},
    }
    block = json.loads(run_hook(HOOK, payload))["hookSpecificOutput"]
    assert block["permissionDecision"] == "deny"


LAUNCH = "nohup pixi run python -m pkg.batch --concurrency 4 > run.log 2>&1 &"


@pytest.fixture(autouse=True)
def markers(tmp_path, monkeypatch):
    monkeypatch.setattr(compute_guard.hook_lib, "stamp_dir", lambda name: tmp_path)


def launch(command, monkeypatch, capsys, session="s1", background=False, **extra):
    """The decision on a possible detached launch, "deny" or None."""
    tool_input = {"command": command, "run_in_background": background}
    block = out(
        "PreToolUse",
        command,
        monkeypatch,
        capsys,
        tool_input=tool_input,
        session_id=session,
        **extra,
    )
    return block and block["permissionDecision"]


@pytest.mark.parametrize(
    "command", [LAUNCH, "setsid python run.py", "X=1 nohup nice -n 5 python job.py"]
)
def test_only_the_first_launch_is_denied(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys) == "deny"
    assert launch(command, monkeypatch, capsys) is None
    assert launch("python other.py &", monkeypatch, capsys) is None


def test_each_session_and_agent_is_told_once(monkeypatch, capsys):
    assert launch(LAUNCH, monkeypatch, capsys) == "deny"
    assert launch(LAUNCH, monkeypatch, capsys, agent_id="a1") == "deny"
    assert launch(LAUNCH, monkeypatch, capsys, agent_id="a1") is None
    assert launch(LAUNCH, monkeypatch, capsys, session="s2") == "deny"


def test_a_launch_without_a_session_passes(monkeypatch, capsys):
    # It could never be told only once, so a denial would be permanent.
    assert launch(LAUNCH, monkeypatch, capsys, session=None) is None


def test_a_launch_passes_when_the_marker_cannot_be_written(
    tmp_path, monkeypatch, capsys
):
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setattr(compute_guard.hook_lib, "stamp_dir", lambda name: blocked / "x")
    assert launch(LAUNCH, monkeypatch, capsys) is None


def test_a_launch_that_spent_its_note_still_meets_the_other_checks(monkeypatch, capsys):
    command = "python a.py & pytest -n 4"
    assert launch(command, monkeypatch, capsys) == "deny"
    assert launch(command, monkeypatch, capsys) == "deny"  # the uncapped xdist


@pytest.mark.parametrize(
    "command",
    [
        "pixi run python job.py",
        "timeout 10h python t.py",
        "export OMP_NUM_THREADS=6; exec pixi run python -u -m sims.job > log 2>&1",
    ],
)
def test_run_in_background_launch_detected(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys, background=True) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "python a.py & python b.py",
        "python job.py > run.log 2>&1 &",
        "python x > log 2>&1 &\necho started",
        "(python a.py &)",
        "echo hi; python a.py &",
        "python t.py | tee log &",
        "python t.py 2>&1 | tee log &",
        "(python t.py) &",
        "{ python t.py; } &",
        "python t.py && echo done &",
        "(python t.py; echo) &",
        "{ python t.py; echo; } &",
        "time python t.py &",
        "for f in a b; do python t.py $f; done &",
        "env X=1 python t.py &",
        "python a.py; echo x &",  # over-inclusive by design
    ],
)
def test_lone_ampersand_with_a_runner_in_the_command_is_detached(
    command, monkeypatch, capsys
):
    assert launch(command, monkeypatch, capsys) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "python a.py && python b.py",
        "python x > log 2>&1",
        "python a.py 2>&1 | tee l",
        "python t.py |& tee log",
        "a && python t.py",
    ],
)
def test_and_and_redirect_are_not_background(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys) is None


@pytest.mark.parametrize(
    "command",
    [
        # An `&` in a heredoc body or a quoted word is data, not a shell operator.
        "python3 - <<'E'\nup = (states >> n) & 1\nE",
        "cat > edit.py <<'E'\nx = a & b\nE\npython edit.py",
        "python -c 'print(6 & 3)'",
        # A closing `wait` keeps every job inside the call.
        "(pixi run lint > a) &\n(pixi run build > b) &\nwait; tail a b",
        "python a.py & python b.py & wait",
        "python t.py <&3",
        "python t.py # lint & build",
        "python a.py & python b.py & wait # both",
        "cat > e.py <<'END-X'\nx = a & b\nEND-X\npython e.py",
        "for f in a b; do python t.py $f & done; wait",
    ],
)
def test_nothing_outliving_the_call_is_not_detached(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys) is None


@pytest.mark.parametrize(
    "command",
    [
        "python3 - <<'E' &\nprint(1)\nE",
        "python a.py & wait; python b.py &",
        "python a.py & wait $other",
        "python a.py & echo wait",
        "(python a.py &); wait",  # wait only sees its own shell's jobs
        "(python a.py &); (wait)",
        "nohup python a.py & wait",
        "exec nohup python a.py",
        "python -c 'print(1 << n)'\npython t.py &",
        "cat > e.py <<EOF-1\nx = 1\nEOF-1\npython e.py &",
        "python t.py --tag run#3 &",
        "{ python a.py & } & wait",
        "cat l | while read f; do python t.py $f & done; wait",
        'python a.py & [ -n "$X" ] && wait',
        "python a.py & wait | tee x",
        "python a.py & disown; wait",
        "python a.py & disown; python b.py & wait",
        "python prep.py\n./go --msg 'a\nb' &",
        "# don't\npython a.py &\n# can't",
        "echo hi # don't\npython a.py &\necho 'x'",
        "python -c '\nx=1\n# done'\npython t.py &\necho 'x'",
        "echo $'it\\'s'\npython t.py &\necho 'x'",
    ],
)
def test_a_job_that_can_outlive_the_call_is_detached(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys) == "deny"


@pytest.mark.parametrize(
    "command", ["nohup pytest -n 0 tests/", "python job.py", "nohup tail -f x.log"]
)
def test_non_launches_pass(command, monkeypatch, capsys):
    assert launch(command, monkeypatch, capsys) is None
