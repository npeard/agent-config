"""Tests for hooks/compute-guard.py.

The silent cases carry the weight: a hook that denied `grep -n pytest` or asked
about `cat bench.md` would block ordinary work. Inputs follow the documented
hook contract: PreToolUse carries `tool_input.command`, PostToolUse adds
`duration_ms`. Load and ps are injected by patching the module's functions.
"""

from __future__ import annotations

import hashlib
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
]


@pytest.mark.parametrize("command", BENCHMARKS)
def test_a_benchmark_under_heavy_load_asks_with_load_and_processes(
    command, monkeypatch, capsys
):
    monkeypatch.setattr(compute_guard, "loadavg", lambda: (9.5, 7.25, 3.0))
    monkeypatch.setattr(compute_guard, "top_processes", lambda count: ["99.0 123"])
    block = pre(command, monkeypatch, capsys)
    assert block["permissionDecision"] == "ask"
    reason = block["permissionDecisionReason"]
    assert "9.5" in reason and "7.2" in reason and "8 cores" in reason
    assert "99.0 123" in reason


def test_a_subagent_is_denied_not_asked_under_heavy_load(monkeypatch, capsys):
    # notify.py silences subagent permission prompts, so an ask would hang.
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
    assert "9.5" in reason and "99.8 123" in reason and "Approve" not in reason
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


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q"]
        + ["--allow-empty", "-m", "x"],
        cwd=tmp_path,
        check=True,
    )
    monkeypatch.chdir(tmp_path)
    return tmp_path


def git_out(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


REVIEW_BODY = (
    "pilot_wall_s: 42.5\nprojected_wall_s: 9000\n"
    "cheap_wins:\n- batched the solver calls: applied\n"
)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def record_gate(repo, author, sha_line=None, body=REVIEW_BODY):
    """Write a review and its gate pointer; `author` None leaves no record."""
    head = git_out(repo, "rev-parse", "HEAD")
    reviews = repo / ".git" / "compute-reviews"
    reviews.mkdir(exist_ok=True)
    review = reviews / f"{head}.md"
    review.write_text(f"sha: {sha_line or head}\n{body}", encoding="utf-8")
    if author:
        with (reviews / ".authors").open("a") as log:
            log.write(f"{review.resolve()}\t{author}\t{digest(review)}\n")
    (repo / ".git" / "compute-gate").write_text(f"{review}\n", encoding="utf-8")


@pytest.mark.parametrize(
    "command", [LAUNCH, "setsid python run.py", "X=1 nohup nice -n 5 python job.py"]
)
def test_an_ungated_detached_launch_asks_with_the_gate(
    command, repo, monkeypatch, capsys
):
    block = pre(command, monkeypatch, capsys)
    assert block["permissionDecision"] == "ask"
    assert "compute-reviews" in block["permissionDecisionReason"]


def test_a_gate_recorded_for_head_lets_the_launch_pass(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    assert pre(LAUNCH, monkeypatch, capsys) is None


def test_gate_sha_mismatch_asks(repo, monkeypatch, capsys):
    record_gate(repo, "sub1", sha_line="0" * 40)
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_gate_without_cheap_wins_items_asks(repo, monkeypatch, capsys):
    record_gate(
        repo, "sub1", body="pilot_wall_s: 1\nprojected_wall_s: 2\ncheap_wins:\n"
    )
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_gate_path_relative_to_the_git_dir_passes(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    gate = repo / ".git" / "compute-gate"
    gate.write_text("compute-reviews/" + Path(gate.read_text().strip()).name)
    monkeypatch.chdir(repo / ".git" / "compute-reviews")  # not where it resolves
    assert pre(LAUNCH, monkeypatch, capsys) is None


def test_indented_cheap_wins_items_count(repo, monkeypatch, capsys):
    record_gate(repo, "sub1", body=REVIEW_BODY.replace("\n- ", "\n\n  - "))
    assert pre(LAUNCH, monkeypatch, capsys) is None


def test_bullet_in_a_later_section_is_not_a_cheap_win(repo, monkeypatch, capsys):
    body = "pilot_wall_s: 1\nprojected_wall_s: 2\ncheap_wins:\nnone\n\n- a note\n"
    record_gate(repo, "sub1", body=body)
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_bare_sha_gate_file_asks(repo, monkeypatch, capsys):
    (repo / ".git" / "compute-gate").write_text(
        git_out(repo, "rev-parse", "HEAD"), encoding="utf-8"
    )
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_run_in_background_launch_detected(repo, monkeypatch, capsys):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "pixi run python job.py", "run_in_background": True},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    assert "ask" in capsys.readouterr().out


def test_trailing_ampersand_detected(repo, monkeypatch, capsys):
    block = pre("python job.py > run.log 2>&1 &", monkeypatch, capsys)
    assert block["permissionDecision"] == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "python a.py & python b.py",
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
    command, repo, monkeypatch, capsys
):
    assert pre(command, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_wrapped_runner_in_background_detected(repo, monkeypatch, capsys):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "timeout 10h python t.py", "run_in_background": True},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    assert "ask" in capsys.readouterr().out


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
def test_and_and_redirect_are_not_background(command, repo, monkeypatch, capsys):
    assert pre(command, monkeypatch, capsys) is None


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
def test_nothing_outliving_the_call_is_not_detached(command, repo, monkeypatch, capsys):
    assert pre(command, monkeypatch, capsys) is None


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
def test_a_job_that_can_outlive_the_call_is_detached(
    command, repo, monkeypatch, capsys
):
    assert pre(command, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_exec_does_not_hide_a_background_job(repo, monkeypatch, capsys):
    command = "export OMP_NUM_THREADS=6; exec pixi run python -u -m sims.job > log 2>&1"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "run_in_background": True},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    assert "ask" in capsys.readouterr().out


def test_gate_message_says_where_a_relative_path_resolves(repo, monkeypatch, capsys):
    reason = pre(LAUNCH, monkeypatch, capsys)["permissionDecisionReason"]
    assert "resolves against <git-dir>" in reason


def test_compute_pilot_prefix_passes(repo, monkeypatch, capsys):
    assert pre("COMPUTE_PILOT=1 " + LAUNCH, monkeypatch, capsys) is None


def test_compute_pilot_passes_in_the_background_forms(repo, monkeypatch, capsys):
    assert pre("COMPUTE_PILOT=1 python job.py &", monkeypatch, capsys) is None
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {
            "command": "COMPUTE_PILOT=1 python job.py",
            "run_in_background": True,
        },
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    assert capsys.readouterr().out == ""


def test_a_commit_after_the_gate_asks_again(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q"]
        + ["--allow-empty", "-m", "y"],
        cwd=repo,
        check=True,
    )
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


@pytest.mark.parametrize(
    "command", ["nohup pytest -n 0 tests/", "python job.py", "nohup tail -f x.log"]
)
def test_non_launches_pass_without_a_gate(command, repo, monkeypatch, capsys):
    assert pre(command, monkeypatch, capsys) is None


def test_outside_a_repo_the_launch_passes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert pre(LAUNCH, monkeypatch, capsys) is None


def write_review(
    repo, monkeypatch, capsys, event, agent_id=None, name="r.md", tool="Write"
):
    """Drive the Write/Edit hook as the host does."""
    if event == "PostToolUse":  # the completed write created the file
        (repo / ".git" / "compute-reviews").mkdir(exist_ok=True)
    payload = {
        "hook_event_name": event,
        "tool_name": tool,
        "tool_input": {"file_path": str(repo / ".git" / "compute-reviews" / name)},
        "cwd": str(repo),
        **({"agent_id": agent_id} if agent_id else {}),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    return capsys.readouterr().out


def authors(repo):
    return (repo / ".git" / "compute-reviews" / ".authors").read_text().splitlines()


def test_a_completed_write_logs_its_author_keyed_by_path(repo, monkeypatch, capsys):
    review = repo / ".git" / "compute-reviews" / "r.md"
    path = str(review.resolve())
    write_review(repo, monkeypatch, capsys, "PostToolUse", "sub1")  # no file yet
    review.write_text("first")
    assert write_review(repo, monkeypatch, capsys, "PostToolUse", "sub1") == ""
    review.write_text("second")
    assert write_review(repo, monkeypatch, capsys, "PostToolUse", tool="Edit") == ""
    assert authors(repo) == [
        f"{path}\tsub1\t{hashlib.sha256(b'first').hexdigest()}",
        f"{path}\tmain\t{hashlib.sha256(b'second').hexdigest()}",
    ]


@pytest.mark.parametrize(
    ("event", "relpath", "precreate"),
    [
        ("PreToolUse", ".git/compute-reviews/r.md", False),
        ("PostToolUse", "notes.md", False),
        ("PostToolUse", "compute-reviews/r.md", True),  # outside the git dir
    ],
)
def test_writes_that_are_not_completed_reviews_log_nothing(
    event, relpath, precreate, repo, monkeypatch, capsys
):
    target = repo / relpath
    if precreate:
        target.parent.mkdir()
        target.write_text("x")
    assert post_write(repo, target, monkeypatch, capsys, event) == ""
    assert not list(repo.rglob(".authors"))
    assert precreate or not (repo / ".git" / "compute-reviews").exists()


def test_a_non_markdown_review_is_recorded_too(repo, monkeypatch, capsys):
    (repo / ".git" / "compute-reviews").mkdir()
    (repo / ".git" / "compute-reviews" / "r.txt").write_text("x")
    write_review(repo, monkeypatch, capsys, "PostToolUse", "sub1", name="r.txt")
    assert authors(repo)[0].endswith(
        digest(repo / ".git" / "compute-reviews" / "r.txt")
    )


@pytest.mark.parametrize("elsewhere", ["non-repo", "other-repo"])
def test_the_git_dir_comes_from_the_file_not_the_hook_cwd(
    elsewhere, repo, tmp_path_factory, monkeypatch, capsys
):
    other = tmp_path_factory.mktemp("elsewhere")
    if elsewhere == "other-repo":
        subprocess.run(["git", "init", "-q"], cwd=other, check=True)
    reviews = repo / ".git" / "compute-reviews"
    reviews.mkdir()
    (reviews / "r.md").write_text("x")
    payload = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": str(reviews / "r.md")},
        "cwd": str(other),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    assert authors(repo)[0].endswith(digest(reviews / "r.md"))


def test_the_name_checks_ignore_case(repo, monkeypatch, capsys):
    (repo / ".git" / "COMPUTE-REVIEWS").mkdir(exist_ok=True)
    text = post_write(
        repo,
        repo / ".git" / "COMPUTE-REVIEWS" / ".AUTHORS",
        monkeypatch,
        capsys,
        "PreToolUse",
    )
    assert json.loads(text)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    ("file_path", "agent_id"),
    [(None, None), (None, "sub1"), (".authors", None)],
    ids=["absolute", "absolute-subagent", "relative-from-review-dir"],
)
def test_writing_the_author_log_is_denied(
    file_path, agent_id, repo, monkeypatch, capsys
):
    reviews = repo / ".git" / "compute-reviews"
    reviews.mkdir()
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": file_path or str(reviews / ".authors")},
        "cwd": str(reviews if file_path else repo),
        **({"agent_id": agent_id} if agent_id else {}),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    out_text = capsys.readouterr().out
    assert json.loads(out_text)["hookSpecificOutput"]["permissionDecision"] == "deny"


def post_write(repo, path, monkeypatch, capsys, event="PostToolUse"):
    payload = {
        "hook_event_name": event,
        "tool_name": "Write",
        "tool_input": {"file_path": str(path)},
        "cwd": str(repo),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    compute_guard.main()
    return capsys.readouterr().out


def test_a_root_authors_file_is_not_denied(repo, monkeypatch, capsys):
    post_write(repo, repo / ".authors", monkeypatch, capsys, "PreToolUse")
    assert capsys.readouterr().out == ""


def test_a_shell_edit_after_the_subagent_write_voids_authorship(
    repo, monkeypatch, capsys
):
    record_gate(repo, "sub1")
    review = next((repo / ".git" / "compute-reviews").glob("*.md"))
    review.write_text(review.read_text().replace("42.5", "1.0"))  # sed -i
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_a_review_authored_by_a_subagent_passes_the_main_launch(
    repo, monkeypatch, capsys
):
    record_gate(repo, "sub1")
    assert pre(LAUNCH, monkeypatch, capsys) is None


def test_a_review_authored_by_main_fails(repo, monkeypatch, capsys):
    record_gate(repo, "main")
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_a_review_with_no_author_record_fails(repo, monkeypatch, capsys):
    record_gate(repo, None)
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_the_author_launching_its_own_review_fails(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    block = out("PreToolUse", LAUNCH, monkeypatch, capsys, agent_id="sub1")
    assert block["permissionDecision"] == "deny"
    assert out("PreToolUse", LAUNCH, monkeypatch, capsys, agent_id="sub2") is None


def test_a_gate_target_outside_the_review_dir_fails(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    reviews = repo / ".git" / "compute-reviews"
    review = next(reviews.glob("*.md"))
    elsewhere = repo / review.name
    elsewhere.write_text(review.read_text())
    (repo / ".git" / "compute-gate").write_text(str(elsewhere))
    with (reviews / ".authors").open("a") as log:
        log.write(f"{elsewhere.resolve()}\tsub1\t{digest(elsewhere)}\n")
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_an_author_logged_for_another_path_does_not_count(repo, monkeypatch, capsys):
    record_gate(repo, "sub1")
    reviews = repo / ".git" / "compute-reviews"
    (reviews / ".authors").write_text(f"{repo / 'other' / 'x.md'}\tsub1\n")
    assert pre(LAUNCH, monkeypatch, capsys)["permissionDecision"] == "ask"


def test_a_shell_command_naming_the_review_dir_is_not_blocked(
    repo, monkeypatch, capsys
):
    assert pre("cat .git/compute-reviews/x.md", monkeypatch, capsys) is None


def test_a_repo_path_with_spaces_still_resolves_head(tmp_path, monkeypatch, capsys):
    spaced = tmp_path / "a b"
    spaced.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=spaced, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q"]
        + ["--allow-empty", "-m", "x"],
        cwd=spaced,
        check=True,
    )
    monkeypatch.chdir(spaced)
    record_gate(spaced, "sub1")
    assert pre(LAUNCH, monkeypatch, capsys) is None


def test_an_oserror_in_recording_fails_open(repo, monkeypatch, capsys):
    reviews = repo / ".git" / "compute-reviews"
    (reviews / ".authors").mkdir(parents=True)  # appending to a directory raises
    assert write_review(repo, monkeypatch, capsys, "PostToolUse", "sub1") == ""
