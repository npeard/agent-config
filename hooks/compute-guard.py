#!/usr/bin/env python3
# claude-hook: PreToolUse Bash|Write|Edit
# claude-hook: PostToolUse Bash|Write|Edit
"""Keep shared-machine compute honest: thread caps, a load gate, slow-test notice.

Transcript mining over 14 days and four projects found 1,222 pytest runs
(91 over 120 s, 23 at the 600 s cap), load averages to 238 on 12 cores, and 68
of 93 long benchmark runs with no load check before them. The agents found the
contention only afterwards. compute-job-safety states the rules; this enforces
the three that a command line can show.

PreToolUse: `pytest -n N` without OMP_NUM_THREADS in the command is denied with
the capped command to re-issue (each xdist worker otherwise starts a thread per
core in numpy/torch: 12 workers drove load to 136). Not rewritten through
updatedInput, which would bypass the permission system.

PreToolUse: a benchmark/timing command while the 1-minute load average exceeds
half the cores asks the user, showing the busiest processes, because timings
taken on a loaded machine are meaningless and the user may want to defer.

PreToolUse: a detached launch (`nohup`/`setsid`, `run_in_background`, or an
`&` job not closed by a plain `wait`, with an interpreter or task runner in the
command, not pytest) asks unless the
repo's git dir holds `compute-gate` pointing at a complete review file for the
current HEAD (see GATE). A `COMPUTE_PILOT=1` prefix exempts the pilot itself.

A doqs session launched three batches (~25 h) after only a
per-task diff review and a profile; the whole-branch code-review and simplify,
run after all compute, found a wrong gain ratio, no stall exit and a redundant
hot loop, forcing a re-run. The rule was read, but a weaker review stood in for
it, and nothing tied a launch to the gate. Keying on HEAD re-gates a new batch
after any commit. Known false negatives: a launcher script, and a review file
written without doing the review.

Threat model: the gate stops a LAZY agent skipping the independent review,
not a deliberately adversarial one; checks are kept simple so that skipping
fails, rather than chasing every way round them. Authorship is recorded, not
requested: after a completed Write or Edit of a file in `<git-dir>/compute-reviews/`, the
tool call's agent_id (or "main") is appended to `compute-reviews/.authors`,
keyed by the file's resolved path and a hash of its bytes; a Write or Edit of
a `compute-reviews/.authors` is denied. The gate wants the `compute-gate` target inside
`<git-dir>/compute-reviews/` with a recorded author that is a subagent other
than the launching one, so the launcher cannot pass it by writing the review
itself. A review written or edited via Bash leaves no author record, or one whose
hash no longer matches the file, so the gate fails for it, and Bash is not
otherwise restricted (reads stay allowed).

PostToolUse: a test run that took over SLOW_TEST_SECONDS gets a note, using the
`duration_ms` the host supplies (so no start time is stored).

Commands are tokenized, so `grep -n pytest` or `cat bench.md` never matches:
only the command word, and for interpreters and task runners their arguments,
are inspected. Heredoc bodies are dropped first: matching a bare `&` in the
raw text made NumPy's `(a >> 2) & 1` in an edit script half of all launch
prompts. Known false negatives (all fail open): a command hidden in
`bash -c '...'` is one quoted word, and one in a heredoc or a quote spanning
lines is not read; caps set in a pixi activation env or via
threadpoolctl in a conftest are invisible, so such a repo costs one denied
round trip before the explicit caps are accepted.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import hook_lib

SLOW_TEST_SECONDS = 120
LOAD_FRACTION = 0.5
CAPS = (
    "OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 "
    "VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1"
)

ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# Wrappers that run the next command; `time` is also a benchmark signal. The
# value is the options that consume the following word, so it is not mistaken
# for the command (`nice -n 10 pytest`, `env -u NAME pytest`).
WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S"},
    "nohup": set(),
    "setsid": set(),
    "command": set(),
    "exec": {"-a"},
    "time": {"-o", "--output", "-f", "--format"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
}
# Interpreter and package-manager options that consume the following word.
VALUE_FLAGS = frozenset(
    {"-X", "-W", "-e", "--environment", "--manifest-path", "--with", "--python"}
    | {"-p", "--project", "--directory", "--group", "--extra", "--env-file"}
)
PACKAGE_RUNNERS = frozenset({"pixi", "uv", "poetry", "hatch"})
RUNNERS = re.compile(r"python[\d.]*|pixi|uv|poetry|hatch|bash|sh|julia|Rscript|node")
XDIST_ATTACHED = re.compile(r"-n(auto|logical|[1-9]\d*)")
BENCH_NAME = re.compile(r"bench|benchmark|timing")


def unwrap(words):
    """(words after assignments and wrappers, whether `time` was among them)."""
    timed = False
    while words:
        wrapper = base(words[0])
        if ASSIGNMENT.match(words[0]):
            words = words[1:]
            continue
        if wrapper not in WRAPPERS:
            break
        timed = timed or wrapper == "time"
        rest = words[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in WRAPPERS[wrapper] else rest[1:]
        words = rest[1:] if wrapper == "timeout" else rest  # the duration
    return words, timed


def base(word):
    return word.replace("\\", "/").rsplit("/", 1)[-1].lower()


def entry(words):
    """What an interpreter runs: ("-m", module), ("file", path), or None for
    `-c` code or nothing, skipping flags such as `-X dev` and `-O`."""
    it = iter(words)
    for word in it:
        if word == "-c":
            return None
        if word == "-m":
            module = next(it, None)
            return ("-m", module) if module else None
        if word in VALUE_FLAGS:
            next(it, None)
        elif not word.startswith("-"):
            return ("file", word)
    return None


def is_pytest(words):
    if not words:
        return False
    head = base(words[0])
    if head in ("pytest", "py.test"):
        return True
    if RUNNERS.fullmatch(head):
        rest = words[1:]
        if head.startswith("python") and entry(rest) == ("-m", "pytest"):
            return True
        # `pixi run pytest`, `uv run python -m pytest`, `pixi run test-fast`
        if "run" in rest:
            after = rest[rest.index("run") + 1 :]
            return any(
                base(w) in ("pytest", "py.test") or re.fullmatch(r"test[\w:-]*", w)
                for w in after
            )
    return False


def uses_xdist(words):
    for i, word in enumerate(words):
        if XDIST_ATTACHED.fullmatch(word) or word.startswith("--numprocesses="):
            return not word.endswith("=0")
        if word in ("-n", "--numprocesses") and words[i + 1 : i + 2]:
            return words[i + 1] != "0"
    return False


def is_benchmark(words, timed):
    if timed:
        return True
    if not words:
        return False
    head = base(words[0])
    if head == "hyperfine" or head == "timeit":
        return True
    if any(w.startswith("--benchmark") for w in words):
        return True
    for i, word in enumerate(words[:-1]):
        if word != "-m":
            continue
        marker = words[i + 1]
        if marker == "timeit":
            return True
        # Only pytest's -m is a marker expression (`git commit -m` is a
        # message), and `not benchmark` deselects the benchmarks.
        if (
            is_pytest(words)
            and re.search(r"\bbenchmark\b", marker)
            and not re.search(r"\bnot\s+benchmark\b", marker)
        ):
            return True
    # The whole path, so `benchmarks/run.py` counts; a test file does not.
    return any(
        BENCH_NAME.search(path.lower()) and not base(path).startswith("test_")
        for path in run_targets(words)
    )


def run_targets(words):
    """What the command would run: the script an interpreter opens, or the
    task/command name after `pixi run` / `uv run`. Package-manager
    subcommands, option values and `-c` code are not targets."""
    head = base(words[0])
    if head in PACKAGE_RUNNERS:
        rest = iter(words[1:])
        for word in rest:
            if word in VALUE_FLAGS:
                next(rest, None)
            elif not word.startswith("-"):
                if word != "run":
                    return []
                break
        rest = list(rest)
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in VALUE_FLAGS else rest[1:]
        return rest[:1] + (run_targets(rest) if rest[1:] else [])
    if RUNNERS.fullmatch(head):
        target = entry(words[1:])
        return [target[1]] if target else []
    return [words[0]]


def uncapped_xdist(raw):
    # Raw words: unwrap() strips the assignments this looks for.
    # Accelerate on macOS ignores OMP_NUM_THREADS and reads its own variable.
    required = ["OMP_NUM_THREADS"]
    if sys.platform == "darwin":
        required.append("VECLIB_MAXIMUM_THREADS")
    if all(
        name in os.environ or any(w.startswith(f"{name}=") for ws in raw for w in ws)
        for name in required
    ):
        return False
    return any(is_pytest(words) and uses_xdist(words) for words, _ in map(unwrap, raw))


def loadavg():
    return os.getloadavg()


def top_processes(count):
    """The `count` busiest processes as ps lines; empty if ps is unusable."""
    import subprocess

    try:
        out = subprocess.run(
            ["ps", "-Ao", "pcpu,pid"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 2:
            cpu, pid = fields[:2]
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cpu) and re.fullmatch(
                r"[0-9]+", pid
            ):
                rows.append((float(cpu), f"{cpu} {pid}"))
    return [text for _, text in sorted(rows, reverse=True)[:count]]


def load_report():
    """A report when the machine is busy enough to spoil a timing, else None."""
    try:
        one, five, _ = loadavg()
    except (OSError, AttributeError):
        return None
    cores = os.cpu_count() or 1
    if one <= LOAD_FRACTION * cores:
        return None
    lines = "\n".join(top_processes(5))
    return (
        f"Load is high for a benchmark: 1-min {one:.1f}, 5-min {five:.1f} on "
        f"{cores} cores (limit {LOAD_FRACTION * cores:.1f}). Timings taken now "
        "will mostly measure contention. Busiest processes (%CPU, PID):\n"
        f"{lines}\n"
    )


DETACHERS = frozenset({"nohup", "setsid"})
GATE = (
    "Detached long-job launch with no compute review recorded for this HEAD. "
    "workflow-orchestration step 5: profile one unit at production size, have a "
    "fresh subagent (not you) review the imported modules plus that profile for "
    "cheap speedups, and have that subagent write its review with the Write tool "
    "(a shell write leaves no author record and fails the gate; the launching "
    "agent may not author it) to "
    "<git-dir>/compute-reviews/<HEAD sha>.md with lines `sha: <HEAD>`, "
    "`pilot_wall_s: <n>`, `projected_wall_s: <n>`, and `cheap_wins:` followed by "
    "`- ` items (applied, or why rejected). Point <git-dir>/compute-gate at that "
    "file (a relative path there resolves against <git-dir>, not the cwd; "
    "an absolute path is safest). Launch the pilot itself with a COMPUTE_PILOT=1 prefix. Skip only for "
    "a job under about an hour."
)
PILOT = "COMPUTE_PILOT=1"
REVIEW_DIR = "compute-reviews"
AUTHORS = ".authors"
MAIN = "main"
REVIEW_LINES = (r"sha: (\S+)", r"pilot_wall_s: [\d.]+", r"projected_wall_s: [\d.]+")


SHELL_KEYWORDS = frozenset({"do", "then", "else", "elif", "!", "(", "{"})


# A lone `&`: not `&&`, nor the `&` of `|&`, `>&`, `<&`, `&>`, `;&`.
LONE_AMP = re.compile(r"(?<![&|;<>])&(?![&>])")
# Comments and quoted text, matched in one pass: a quote in a comment and a `#`
# in a quote must each be read as what encloses them.
INERT = re.compile(
    r"""(?<![^\s;&|()])#[^\n]*|\$'(?:\\.|[^'\\])*'|'[^']*'|"(?:\\.|[^"\\])*"|\\.""",
    re.DOTALL,
)
# A plain `wait` straight after the last `&`, past the `done` of its loops.
COLLECTED = re.compile(r"\s*(?:done\s*[;\n]\s*)*wait\s*(?:[;\n]|$)")
# Jobs `wait` cannot see: disowned, or in a piped loop, which bash runs in a
# subshell.
UNSEEN = re.compile(r"\bdisown\b|\|\s*(?:while|until|for)\b")


def leaves_a_job(command):
    """Whether an `&` job may outlive the shell call.

    Only the plain `a & b & wait` shape is exempt. A job inside any group, a
    `wait` that is conditional or later, or a `disown` still counts: a needless
    prompt is cheaper than modelling which shell owns which job.
    """
    text = INERT.sub(lambda m: "" if m[0].startswith("#") else "_", command)
    amps = [m.end() for m in LONE_AMP.finditer(text)]
    if not amps:
        return False
    grouped = any(
        text.count(opener, 0, at) != text.count(closer, 0, at)
        for at in amps
        for opener, closer in ("()", "{}")
    )
    return bool(grouped or UNSEEN.search(text) or not COLLECTED.match(text, amps[-1]))


def detached_launches(command, raw, background):
    """Whether the command launches a long job detached.

    Over-inclusive on purpose: a background flag or uncollected `&` anywhere
    makes every runner in the command count, so `(a; b) &` and `x; job &`
    cannot slip through a parser that is never going to be exact.
    """
    detached_form = background or leaves_a_job(command)
    for words in raw:
        while words and words[0] in SHELL_KEYWORDS:
            words = words[1:]
        pilot = False
        while words and ASSIGNMENT.match(words[0]):
            pilot = pilot or words[0] == PILOT
            words = words[1:]
        if pilot or not words:
            continue
        inner, _ = unwrap(words)
        if not (inner and RUNNERS.fullmatch(base(inner[0])) and not is_pytest(inner)):
            continue
        wrappers = words[: len(words) - len(inner)]
        if detached_form or DETACHERS.intersection(map(base, wrappers)):
            return True
    return False


def review_complete(path, head):
    """Whether the review file carries every required line for HEAD."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    found = [
        next((m for line in lines if (m := re.fullmatch(pat, line.strip()))), None)
        for pat in REVIEW_LINES
    ]
    if not all(found) or found[0].group(1) != head:
        return False
    for i, line in enumerate(lines):
        if line.strip() == "cheap_wins:":
            # Only the list directly under the key: a `- ` bullet in a later
            # section is not a cheap-win item.
            first = next((x.strip() for x in lines[i + 1 :] if x.strip()), "")
            return first.startswith("- ")
    return False


def git_ids(cwd):
    """(git dir, HEAD sha) of cwd, or None outside a repo."""
    # Own subprocess call: this hook is not wired to scripts/gitutil (review-gate loads it by path).
    import subprocess

    try:
        out = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir", "HEAD"],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.splitlines()  # not split(): the git dir may contain spaces
    except (OSError, subprocess.SubprocessError):
        return None
    return (Path(out[0]), out[1]) if len(out) == 2 else None


def same_file(a, b):
    """Whether two paths name one file, tolerant of case-insensitive volumes
    and symlinks; False if either is missing."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def authored_by(review):
    """Who last wrote the review file at resolved path `review`, or None with
    no record or a file changed since (a Bash edit)."""
    try:
        lines = (review.parent / AUTHORS).read_text(encoding="utf-8").splitlines()
        current = hashlib.sha256(review.read_bytes()).hexdigest()
    except OSError:
        return None
    records = [
        p
        for p in (x.split("\t") for x in lines)
        if len(p) == 3 and same_file(p[0], review)
    ]
    return records[-1][1] if records and records[-1][2] == current else None


def gate_recorded(cwd, agent):
    """Whether `compute-gate` in cwd's git dir names a complete review of the
    current HEAD, inside `compute-reviews/`, written by a subagent other than
    `agent`, the launching call's agent_id (None for main); True outside a
    repo, where there is nothing to key on."""
    ids = git_ids(cwd)
    if ids is None:
        return True
    git_dir, head = ids
    try:
        named = (git_dir / "compute-gate").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    # Relative to the git dir, not the hook's cwd; an absolute path wins.
    review = (git_dir / named).resolve()
    if not same_file(review.parent, git_dir / REVIEW_DIR):
        return False
    return review_complete(review, head) and authored_by(review) not in (
        None,
        MAIN,
        agent,
    )


def review_dir_entry(path):
    """(in the review dir, is its author log), compared casefolded as the
    filesystem may be."""
    in_dir = path.parent.name.casefold() == REVIEW_DIR
    return in_dir, path.name.casefold() == AUTHORS


def record_author(path, agent, cwd):
    """Append the author and content hash of the review file at `path`, just
    written."""
    target = Path(cwd, path).resolve()
    in_dir, is_log = review_dir_entry(target)
    if not in_dir or is_log:
        return
    # The file's own repo, not the hook's cwd: a subagent may run elsewhere.
    ids = git_ids(target.parent)
    if ids and same_file(target.parent, ids[0] / REVIEW_DIR):
        entry = f"{target}\t{agent or MAIN}\t{hashlib.sha256(target.read_bytes()).hexdigest()}\n"
        with (target.parent / AUTHORS).open("a", encoding="utf-8") as log:
            log.write(entry)


def pre(command, cwd, background, agent):
    shell = hook_lib.without_heredocs(command)
    raw = hook_lib.shell_commands(shell)
    if detached_launches(shell, raw, background) and not gate_recorded(cwd, agent):
        if agent:
            hook_lib.deny(GATE + " Report back to the orchestrator.")
        else:
            hook_lib.ask(GATE + " Approve only if the gate was passed.")
        return
    if uncapped_xdist(raw):
        hook_lib.deny(
            "pytest with xdist and no thread caps: each worker would start a "
            "thread per core in numpy/torch, oversubscribing the machine "
            "(12 workers drove load to 136 on 12 cores). Re-issue as: "
            # Always an export statement: a prefix assignment would be
            # invalid before a subshell or brace group.
            + f"export {CAPS}; {command.strip()}"
        )
        return
    if any(is_benchmark(words, timed) for words, timed in map(unwrap, raw)):
        report = load_report()
        if not report:
            return
        if agent:
            # notify.py silences subagent permission prompts, so an ask there
            # would block with nobody told; deny and hand the decision back.
            hook_lib.deny(
                report + "Stop and report back to the orchestrator that the "
                "machine is busy; do not wait or retry."
            )
        else:
            hook_lib.ask(report + "Approve to run anyway, or deny to wait.")


def post(command, duration_ms):
    seconds = duration_ms / 1000
    if seconds <= SLOW_TEST_SECONDS:
        return
    raw = hook_lib.shell_commands(hook_lib.without_heredocs(command))
    if not any(is_pytest(words) for words, _ in map(unwrap, raw)):
        return
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": (
                        f"The test run took {seconds:.0f} s. A dev-loop test run "
                        "should finish in seconds. Before rerunning: (a) check "
                        "machine load, (b) run with --durations=15 and mark the "
                        "slowest tests `slow`, (c) check thread caps "
                        "(OMP/MKL/OPENBLAS_NUM_THREADS). See compute-job-safety."
                    ),
                }
            }
        )
    )


def main():
    try:
        data = json.load(sys.stdin)
        cwd = data.get("cwd") or os.getcwd()
        if data["tool_name"] in ("Write", "Edit"):
            path = data["tool_input"]["file_path"]
            if data["hook_event_name"] == "PostToolUse":
                record_author(path, data.get("agent_id"), cwd)
            elif all(review_dir_entry(Path(cwd, path).resolve())):
                hook_lib.deny(
                    "The review author log is written by this hook only; "
                    "write the review file itself."
                )
            return
        if data["tool_name"] != "Bash":
            return
        command = data["tool_input"]["command"]
        if data["hook_event_name"] == "PreToolUse":
            pre(
                command,
                cwd,
                data["tool_input"].get("run_in_background") is True,
                data.get("agent_id"),
            )
        elif data["hook_event_name"] == "PostToolUse":
            post(command, data["duration_ms"])
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError):
        # Fail open: a hook that tracebacks is noisier than one that declines.
        return


if __name__ == "__main__":
    main()
