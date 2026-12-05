"""Record completed review steps for the review-gate hook.

    review-gate-record [-C DIR] [--from STATE] KIND

`snapshot` prints the state of the hand-off diff: committed changes since the
default branch, staged, unstaged and untracked. Take it before a local review
or verification and pass it back with --from once that step has finished, so
a record names the state the step saw, not the one that exists afterwards.
`simplify-input` prints the reviewed state that simplify-changes consumes,
`diff` the patch behind a snapshot, and `review` runs Codex CLI's local review
once and records it. `review` takes its model and effort from the installed
`$CODEX_HOME/agents/reviewer.toml` (default `~/.codex`), which the installer
generates from the repo's `codex/agents/reviewer.toml`; the repo copy alone is
not read. narrative-review,
results-review and handoff need no --from.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import gitutil

CODE_REVIEWS = ("code-review", "simplify", "verify")
PROSE_REVIEWS = ("narrative-review", "results-review")
KINDS = (*CODE_REVIEWS, *PROSE_REVIEWS, "handoff")
QUERIES = ("snapshot", "diff", "simplify-input", "review")
LOG_NAME = "review-gate.log"
GIT_SECONDS = 5
SCRATCH = ":(top,exclude)docs/superpowers/"
PATHS = ("--", ":/", SCRATCH)
PATCH_FLAGS = ("--binary", "--no-textconv", "--no-ext-diff", "--no-color")
CODE_SUFFIXES = (
    ".py",
    ".jl",
    ".sh",
    ".js",
    ".ts",
    ".rs",
    ".c",
    ".cpp",
    ".toml",
    ".yaml",
    ".yml",
)
PROSE_SUFFIXES = (".typ", ".tex")
CODEX_REVIEW_NAME = "codex-review.txt"
# codex review cannot start its app server inside a Codex sandbox.
SANDBOX_ERROR = "failed to initialize in-process app-server client"
# Codex renders each finding as a bullet led by its priority tag.
FINDING = re.compile(r"^\s*-\s*\[P\d\]", re.MULTILINE)


@dataclass
class Snapshot:
    branch: str
    default: str
    git_dir: Path
    state: str
    patch: bytes
    changed: set[str]
    untracked: list[str]


def git_bytes(cwd, *args, allowed=(0,)):
    # Raw bytes preserve non-UTF-8 paths and patches in the fingerprint.
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, timeout=GIT_SECONDS, check=False
    )
    if result.returncode not in allowed:
        raise ValueError(f"Git could not read the review diff ({args[0]})")
    return result.stdout


def git(cwd, *args):
    """gitutil.git at the gate's timeout, strict: a timeout read as "not a
    repo" would silently disable the gate, here and in the hook."""
    return gitutil.git(cwd, *args, timeout=GIT_SECONDS, strict=True)


def snapshot(cwd):
    branch = git(cwd, "symbolic-ref", "--short", "HEAD")
    ids = git(cwd, "rev-parse", "--absolute-git-dir", "--show-toplevel", "HEAD")
    default = gitutil.default_branch(
        cwd, gitutil.LOCAL_DEFAULTS, GIT_SECONDS, strict=True
    )
    if not (branch and ids and default):
        return None
    git_dir, root, head = ids.splitlines()
    base = git(cwd, "merge-base", default, head) or git(
        cwd, "merge-base", f"refs/remotes/origin/{default}", head
    )
    if not base:
        return None

    # Keep the index and worktree layers distinct: they can cancel out in a
    # single diff against the merge base while still containing reviewable edits.
    layers = (
        (f"Committed ({base}..{head})", (base, head)),
        ("Staged", ("--cached", head)),
        ("Unstaged", ()),
    )
    patch = bytearray()
    changed = set()
    for label, args in layers:
        names = git_bytes(
            root, "diff", "--name-only", "--no-renames", "-z", *args, *PATHS
        )
        changed.update(os.fsdecode(path) for path in names.split(b"\0") if path)
        patch.extend(f"## {label}\n".encode())
        patch.extend(git_bytes(root, "diff", *PATCH_FLAGS, *args, *PATHS))

    untracked = git_bytes(
        root, "ls-files", "--others", "--exclude-standard", "-z", *PATHS
    )
    patch.extend(b"## Untracked\n")
    new_files = [os.fsdecode(name) for name in untracked.split(b"\0") if name]
    for path in new_files:
        changed.add(path)
        # --no-index reports a difference with exit 1.
        patch.extend(
            git_bytes(
                root,
                "diff",
                *PATCH_FLAGS,
                "--no-index",
                "--",
                "/dev/null",
                path,
                allowed=(0, 1),
            )
        )
    state = f"{head}:{hashlib.sha256(patch).hexdigest()}"
    return Snapshot(
        branch, default, Path(git_dir), state, bytes(patch), changed, new_files
    )


def required_kinds(changed):
    kinds = ()
    if any(path.endswith(CODE_SUFFIXES) for path in changed):
        kinds += CODE_REVIEWS
    if any(path.endswith(PROSE_SUFFIXES) for path in changed):
        kinds += PROSE_REVIEWS
    return kinds


def append(git_dir, branch, kind, state):
    with (git_dir / LOG_NAME).open("a", encoding="utf-8") as log:
        log.write(f"{branch}\t{kind}\t{state}\n")


def branch_events(git_dir, branch):
    try:
        lines = (git_dir / LOG_NAME).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [
        (kind, state)
        for line in lines
        if len(fields := line.split("\t")) == 3
        for line_branch, kind, state in (fields,)
        if line_branch == branch
    ]


def since_handoff(events):
    last = {}
    for position, (kind, state) in enumerate(events):
        if kind == "handoff":
            last.clear()
        else:
            last[kind] = (position, state)
    return last


def missing(required, state, events):
    last = since_handoff(events)
    code_pos, reviewed = last.get("code-review", (-1, ""))
    simplify_pos, transition = last.get("simplify", (-1, ""))
    verify_pos, verified = last.get("verify", (-1, ""))
    simplified = (
        ":" in reviewed
        and code_pos < simplify_pos
        and transition == f"{reviewed}>{state}"
    )
    satisfied = {
        "code-review": reviewed == state or simplified,
        "simplify": simplified,
        "verify": simplified and simplify_pos < verify_pos and verified == state,
        **{kind: kind in last for kind in PROSE_REVIEWS},
    }
    return [kind for kind in required if not satisfied[kind]]


def record(current, kind, *, from_state=None):
    events = branch_events(current.git_dir, current.branch)
    last = since_handoff(events)
    state = current.state
    if kind == "code-review" and from_state != state:
        raise ValueError("Local review must finish on the snapshot it reviewed")
    if kind == "simplify":
        if (
            not from_state
            or ":" not in from_state
            or last.get("code-review", (None, None))[1] != from_state
        ):
            raise ValueError("Simplification must start from a completed local review")
        state = f"{from_state}>{state}"
    if kind == "verify" and (
        from_state != state or "simplify" in missing(CODE_REVIEWS, state, events)
    ):
        raise ValueError("Verification must cover the state produced by simplification")
    if kind == "handoff" and missing(required_kinds(current.changed), state, events):
        raise ValueError("Hand-off requires completed review and verification")
    append(current.git_dir, current.branch, kind, state)


def reviewer_tier():
    """(model, effort) from the installed reviewer role, the one source of the
    review tier; the session's own model may be far costlier."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    role = home / "agents" / "reviewer.toml"
    try:
        tier = tomllib.loads(role.read_text(encoding="utf-8"))
        return tier["model"], tier["model_reasoning_effort"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"No reviewer tier in {role}: {error!r}") from error


def codex_review(directory, current):
    """Run `codex review` once over the hand-off diff and record it.

    Prints only the saved output's path, the finding count and a verdict:
    the body would otherwise sit in the orchestrator's context every turn.
    """
    if current.untracked:
        # `codex review --base` reads `git diff`, which omits untracked files.
        raise ValueError(
            f"{len(current.untracked)} untracked file(s) would escape the review; "
            "run `git add -N <path>` or ignore them, then rerun"
        )
    model, effort = reviewer_tier()
    codex = shutil.which("codex")
    if codex is None:
        raise ValueError("Codex CLI not found on PATH")
    # json.dumps quotes the value as a TOML string, which -c parses.
    result = subprocess.run(
        [
            codex,
            "review",
            "--base",
            current.default,
            "-c",
            f"model={json.dumps(model)}",
            "-c",
            f"model_reasoning_effort={json.dumps(effort)}",
        ],
        cwd=directory,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )
    output = result.stdout + result.stderr
    saved = current.git_dir / CODEX_REVIEW_NAME
    saved.write_text(output, encoding="utf-8")
    print(f"review output: {saved}")
    if SANDBOX_ERROR in output:
        raise ValueError(
            "codex review cannot run inside the Codex sandbox; rerun this command "
            "with escalated permissions. Nothing was reviewed or recorded"
        )
    if result.returncode:
        raise ValueError(f"codex review exited {result.returncode}; nothing recorded")
    after = snapshot(directory)
    if after is None or after.state != current.state:
        raise ValueError("The tree changed during the review; nothing recorded")
    record(current, "code-review", from_state=current.state)
    findings = len(FINDING.findall(output))
    if findings:
        print(f"{findings} findings")
        print(
            f"verdict: triage the findings, then recorded code-review on {current.branch}"
        )
    else:
        # FINDING is a guess at codex's format, so zero matches proves nothing.
        print("finding count unverified: no [P#] bullets matched; read the file")
        print(f"verdict: unknown; recorded code-review on {current.branch}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("kind", choices=(*KINDS, *QUERIES))
    parser.add_argument("-C", dest="directory", type=Path, default=Path.cwd())
    parser.add_argument(
        "--from", dest="from_state", help="Input snapshot for this step"
    )
    args = parser.parse_args(argv)
    try:
        current = snapshot(args.directory)
        if current is None:
            raise ValueError("No branch and default-branch merge base found")
        if args.kind == "diff":
            sys.stdout.buffer.write(current.patch)
        elif args.kind == "snapshot":
            print(current.state)
        elif args.kind == "simplify-input":
            review = since_handoff(branch_events(current.git_dir, current.branch))
            if review.get("code-review", (None, None))[1] != current.state:
                raise ValueError(
                    "Run and record a local review of the current snapshot first"
                )
            print(current.state)
        elif args.kind == "review":
            codex_review(args.directory, current)
        else:
            record(current, args.kind, from_state=args.from_state)
            print(f"recorded {args.kind} on {current.branch}")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"review-gate-record: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
