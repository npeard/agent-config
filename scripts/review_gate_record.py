"""Record completed review steps for the review-gate hook.

    review-gate-record [-C DIR] [--from STATE] KIND

`snapshot` prints the state of the hand-off: the merge base with the default
branch plus a digest of git blob ids for every path (tracked and untracked)
that differs from it, except that a file above HASH_LIMIT is keyed on its
stat rather than read. Committing reviewed content keeps the state; any edit
changes it. Take it before a local review or verification and pass it back
with --from once that step has finished, so a record names the state the
step saw, not the one that exists afterwards.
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
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import gitutil
from trivial_wrappers import is_test

CODE_REVIEWS = ("code-review", "simplify", "verify")
SMALL_REVIEWS = ("code-review", "verify")
# Changed code lines, tests aside, up to which one review and a verified final
# tree are enough. In a three-task pilot the full sequence cost 3.7 times a
# plain session, nearly all of it review, with no measurable gain on changes
# this size. A mechanical size, not the agent's own judgement, picks the path.
SMALL_CHANGE_LINES = 100
# How far a small change may grow after its review and still count as fixes to
# it; past this the new code needs its own look. Replaced code does not grow
# the change, so a rewrite after the review is not detected.
FIX_LINES = 30
# Logged just before each review. Kept out of the state, whose format an older
# pinned recorder shares with this checkout's hook.
REVIEWED_LINES = "reviewed-lines"
PROSE_REVIEWS = ("narrative-review", "results-review")
KINDS = (*CODE_REVIEWS, *PROSE_REVIEWS, "handoff")
QUERIES = ("snapshot", "diff", "simplify-input", "review")
LOG_NAME = "review-gate.log"
# Every git call the hook makes shares one deadline this far ahead, below the
# hosts' 10 s hook timeout: a host kill at its timeout would read as a passed
# gate.
GIT_BUDGET = 7
# A file above this many bytes is keyed on its stat (size, mtime, ctime,
# inode) instead of hashed, so a dataset or checkpoint does not cost a full
# read on every Stop. It is keyed so whether or not git has its blob, which
# keeps the key across `git add` and commit. On POSIX every write moves ctime
# and no call sets it, so a rewrite that restores mtime (`cp -p`) still
# changes the key. A committed clean
# file stays keyed on stat too, so a rebase, stash or branch switch that
# rewrites it with the same content changes the state once; keying it on its
# blob once committed would instead change the state on every commit. Both
# fail closed: a spurious re-review, never a missed change.
HASH_LIMIT = 16 * 2**20
SCRATCH = ":(top,exclude)docs/superpowers/"
PATHS = ("--", ":/", SCRATCH)
PATCH_FLAGS = ("--binary", "--no-textconv", "--no-ext-diff", "--no-color")
CODE_SUFFIXES = (
    ".py",
    ".jl",
    ".sh",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".rs",
    ".go",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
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
    base_ref: str
    base: str
    root: Path
    git_dir: Path
    state: str
    changed: set[str]
    untracked: list[str]
    lines: int | None
    small: bool


@dataclass
class Checkout:
    branch: str
    git_dir: Path
    root: Path


class SnapshotError(ValueError):
    """Git or the filesystem could not report the state; the hook must say so
    rather than pass."""


class Unreviewable(SnapshotError):
    """The tree holds content the snapshot cannot cover."""


def seconds_left(deadline, share):
    """A git timeout that keeps the calls sharing `deadline`, together rather
    than each, inside the hook timeout; `share` splits it across a helper's
    calls."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired("git", 0)
    return left / share


def run_git(cwd, deadline, *args, stdin, ok_codes, why):
    """gitutil.run_bytes before the deadline; an exit outside `ok_codes` is
    a SnapshotError saying `why`."""
    try:
        return gitutil.run_bytes(
            cwd,
            *args,
            timeout=seconds_left(deadline, 1),
            stdin=stdin,
            ok_codes=ok_codes,
        )
    except subprocess.CalledProcessError as error:
        raise SnapshotError(why) from error


def git_bytes(cwd, deadline, *args, stdin):
    why = f"Git could not read the review diff ({args[0]})"
    return run_git(cwd, deadline, *args, stdin=stdin, ok_codes=(0,), why=why)


def names(output):
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def quote(path):
    """C-style quoting, which `hash-object --stdin-paths` undoes, so a path
    holding a newline or starting with a quote survives its line protocol."""
    out = bytearray(b'"')
    for byte in os.fsencode(path):
        if byte in b'"\\':
            out += b"\\" + bytes([byte])
        elif byte < 0x20 or byte == 0x7F:
            out += b"\\%03o" % byte
        else:
            out.append(byte)
    return bytes(out + b'"\n')


def directory_key(full, deadline):
    """A submodule's checked-out commit. In a directory that is not its own
    repository (an uninitialised submodule, a file replaced by a directory)
    git walks up to the parent's HEAD, which every commit moves. A failure is
    a submodule git cannot read, whose edits would otherwise go unseen."""
    why = f"cannot read the checkout at {full.name}"
    lines = run_git(
        full,
        deadline,
        "rev-parse",
        "--show-toplevel",
        "HEAD",
        stdin=None,
        ok_codes=(0,),
        why=why,
    ).splitlines()
    if len(lines) != 2:
        raise SnapshotError(why)
    if Path(os.fsdecode(lines[0])).resolve() != full.resolve():
        return "directory"
    return f"160000:{lines[1].decode()}"


def trusts_exec_bit(root, deadline):
    """core.filemode: when false (e.g. on some network or FAT filesystems) a commit takes a tracked
    file's mode from the index and gives a new file 100644."""
    value = run_git(
        root,
        deadline,
        "config",
        "--type=bool",
        "core.filemode",
        stdin=None,
        ok_codes=(0, 1),  # 1: unset, which means true
        why="Git could not read core.filemode",
    )
    return value.strip() != b"false"


def content_keys(root, paths, deadline):
    """What a reviewer saw at each path, as git's own blob ids: the index
    names a clean tracked file's blob for free, and `hash-object` without -w
    computes the rest unwritten, through the same clean filters a commit
    applies, so committing reviewed content keeps its key."""
    index = {}
    listing = git_bytes(root, deadline, "ls-files", "-s", "-z", *PATHS, stdin=None)
    for entry in listing.split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        if meta.endswith(b" 0"):  # unmerged stages are left to the worktree
            mode, oid, _ = meta.decode().split(" ")
            index[os.fsdecode(name)] = f"{mode}:{oid}"
    # Index against worktree, from the stat cache: the tracked paths whose
    # index blob is not the worktree content. A submodule's own edits are not
    # its content; its checked-out commit is.
    dirty = git_bytes(
        root,
        deadline,
        "diff",
        "--name-only",
        "--no-renames",
        "--ignore-submodules=dirty",
        "-z",
        *PATHS,
        stdin=None,
    )
    dirty = set(names(dirty))
    exec_bit = trusts_exec_bit(root, deadline) if paths else True
    keys, to_hash = {}, []
    for path in paths:
        key = index.get(path)
        full = root / path
        try:
            # lstat reads no content, so a clean small file still costs none.
            info = full.lstat()
            if stat.S_ISLNK(info.st_mode):
                keys[path] = f"link:{os.readlink(full)}"
                continue
        except (FileNotFoundError, NotADirectoryError):
            # A clean tracked path missing on disk is skip-worktree (outside a
            # sparse cone): its blob is the content, and keying it "deleted"
            # would hide a later change to it.
            keys[path] = key if key and path not in dirty else "deleted"
            continue
        except OSError as error:
            raise SnapshotError(f"cannot read {path}: {error.strerror}") from error
        large = stat.S_ISREG(info.st_mode) and info.st_size > HASH_LIMIT
        if key and path not in dirty and not large:
            keys[path] = key
            continue
        if stat.S_ISDIR(info.st_mode):
            keys[path] = directory_key(full, deadline)
            continue
        if exec_bit:
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
        elif key and key.startswith(("100644:", "100755:")):
            mode = key.partition(":")[0]
        else:
            mode = "100644"
        if large:
            keys[path] = (
                f"{mode}:stat:{info.st_size}:{info.st_mtime_ns}:"
                f"{info.st_ctime_ns}:{info.st_ino}"
            )
        else:
            keys[path] = mode
            to_hash.append(path)
    if to_hash:
        stdin = b"".join(map(quote, to_hash))
        oids = git_bytes(root, deadline, "hash-object", "--stdin-paths", stdin=stdin)
        oids = oids.decode().split()
        if len(oids) != len(to_hash):
            raise SnapshotError("Git could not hash the worktree")
        for path, oid in zip(to_hash, oids, strict=True):
            keys[path] += f":{oid}"
    return keys


def checkout(cwd, deadline):
    """The branch, git dir and worktree root, or None on a detached HEAD or
    outside a worktree. Cheap: the hook asks this before deciding whether a
    snapshot, which keys every changed path, is needed at all."""
    # Strict: a timeout read as "not a repo" would silently disable the gate.
    branch, ids = (
        gitutil.git(cwd, *args, timeout=seconds_left(deadline, 1), strict=True)
        for args in (
            ("symbolic-ref", "--short", "HEAD"),
            ("rev-parse", "--absolute-git-dir", "--show-toplevel"),
        )
    )
    if not (branch and ids):
        return None
    git_dir, root = ids.splitlines()
    return Checkout(branch, Path(git_dir), Path(root))


def snapshot(cwd, deadline):
    where = checkout(cwd, deadline)
    return snapshot_of(where, deadline) if where else None


def snapshot_of(where, deadline):
    branch, git_dir, root = where.branch, where.git_dir, where.root
    # default_base makes up to five calls with one timeout each.
    found = gitutil.default_base(
        root, gitutil.LOCAL_DEFAULTS, seconds_left(deadline, 5), strict=True
    )
    if not found:
        return None
    base_ref, base = found
    default = base_ref.removeprefix("refs/remotes/origin/")

    untracked = git_bytes(
        root,
        deadline,
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
        *PATHS,
        stdin=None,
    )
    new_files = names(untracked)
    nested = [path for path in new_files if path.endswith("/")]
    if nested:
        # ls-files lists an untracked repository as a bare directory, whose
        # files would escape review.
        raise Unreviewable(
            f"untracked nested repository {nested[0]} cannot be reviewed; "
            "ignore it or add it as a submodule"
        )
    # Base against the worktree: committed, staged and unstaged changes in one
    # list with the index ignored, so staging or committing keeps the state.
    diffed = git_bytes(
        root,
        deadline,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        base,
        *PATHS,
        stdin=None,
    )
    changed = {*names(diffed), *new_files}
    digest = hashlib.sha256()
    for path, key in sorted(content_keys(root, changed, deadline).items()):
        digest.update(os.fsencode(path) + b"\0" + os.fsencode(key) + b"\0")
    lines = changed_lines(root, base, changed, new_files, deadline)
    is_report = any(path.endswith(PROSE_SUFFIXES) for path in changed)
    return Snapshot(
        branch,
        default,
        base_ref,
        base,
        root,
        git_dir,
        f"{base}:{digest.hexdigest()}",
        changed,
        new_files,
        lines,
        small=not is_report and lines is not None and lines <= SMALL_CHANGE_LINES,
    )


def changed_lines(root, base, changed, untracked, deadline):
    """Code lines added and deleted, tests aside, or None where a file git
    calls binary, one above HASH_LIMIT or an unreadable one leaves the size
    unknown."""
    counted = {
        path
        for path in changed
        if path.endswith(CODE_SUFFIXES) and not is_test(Path(path))
    }
    for path in counted:
        try:
            if (root / path).lstat().st_size > HASH_LIMIT:
                return None
        except (FileNotFoundError, NotADirectoryError):
            continue  # deleted: only its old lines count
        except OSError:
            return None
    if not counted:
        return 0
    code = [f":(top,glob)**/*{suffix}" for suffix in CODE_SUFFIXES]
    flags = ("--numstat", "--no-renames", "-z")
    stats = git_bytes(root, deadline, "diff", *flags, base, "--", *code, stdin=None)
    total = 0
    for entry in filter(None, stats.split(b"\0")):
        added, deleted, path = entry.split(b"\t", 2)
        if os.fsdecode(path) in counted:
            if added == b"-":
                return None
            total += int(added) + int(deleted)
    for path in counted.intersection(untracked):
        try:
            content = (root / path).read_bytes()
        except OSError:
            return None
        # As git counts them, so committing the file keeps the size.
        total += content.count(b"\n") + (content[-1:] not in (b"", b"\n"))
    return total


def patch(current, deadline):
    """The patch behind a snapshot, for a reviewer to read. Kept out of the
    state: the hook would pay for a large file's full diff on every Stop."""
    parts = [
        git_bytes(
            current.root,
            deadline,
            "diff",
            *PATCH_FLAGS,
            current.base,
            *PATHS,
            stdin=None,
        )
    ]
    for path in current.untracked:
        # --no-index exits 1 when the sides differ, as they always do here.
        parts.append(
            run_git(
                current.root,
                deadline,
                "diff",
                "--no-index",
                *PATCH_FLAGS,
                "--",
                "/dev/null",
                path,
                stdin=None,
                ok_codes=(0, 1),
                why="Git could not diff an untracked file",
            )
        )
    return b"".join(parts)


def required_kinds(changed, small):
    kinds = ()
    if any(path.endswith(CODE_SUFFIXES) for path in changed):
        kinds += SMALL_REVIEWS if small else CODE_REVIEWS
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


def missing(required, current, events):
    """The required kinds `current` does not yet satisfy. Without simplify in
    `required` (a small change) one review stands while its findings are
    fixed, and verification covers the fixed tree."""
    state = current.state
    last = since_handoff(events)
    code_pos, reviewed = last.get("code-review", (-1, ""))
    simplify_pos, transition = last.get("simplify", (-1, ""))
    verify_pos, verified = last.get("verify", (-1, ""))
    simplified = (
        ":" in reviewed
        and code_pos < simplify_pos
        and transition == f"{reviewed}>{state}"
    )
    size_pos, size = last.get(REVIEWED_LINES, (-1, ""))
    only_fixes = (
        reviewed.partition(":")[0] == current.base
        and size_pos == code_pos - 1  # logged with this review
        and size.isdigit()
        and current.lines is not None
        and current.lines - int(size) <= FIX_LINES
    )
    one_review = "simplify" not in required and (reviewed == state or only_fixes)
    ready_pos = code_pos if one_review else simplify_pos
    satisfied = {
        "code-review": reviewed == state or simplified or one_review,
        "simplify": simplified,
        "verify": (simplified or one_review)
        and ready_pos < verify_pos
        and verified == state,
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
    if kind == "verify":
        needed = SMALL_REVIEWS if current.small else CODE_REVIEWS
        if from_state != state or missing(needed, current, events) not in ([], [kind]):
            raise ValueError(
                "Verification must cover the final state, after a completed "
                "local review and, for a change that is not small, simplification"
            )
    required = required_kinds(current.changed, current.small)
    if kind == "handoff" and missing(required, current, events):
        raise ValueError("Hand-off requires completed review and verification")
    if kind == "code-review" and current.lines is not None:
        append(current.git_dir, current.branch, REVIEWED_LINES, current.lines)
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

    Prints only the saved output's path, a finding-count hint and what to do
    next: the body would otherwise sit in the orchestrator's context every turn.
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
            current.base_ref,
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
    after = snapshot(directory, time.monotonic() + GIT_BUDGET)
    if after is None or after.state != current.state:
        raise ValueError("The tree changed during the review; nothing recorded")
    record(current, "code-review", from_state=current.state)
    # codex 0.174 prints the final review to stdout and a transcript repeating
    # it to stderr, so only stdout is counted. The count is a hint, never a
    # verdict: codex's output format drifts, and a guess at "clean" that the
    # format defeats would let findings go unread.
    findings = len(FINDING.findall(result.stdout))
    print(
        f"{findings} [P#] findings recognised in stdout "
        "(a hint only; the review is the file)"
    )
    print("read the file and filter its findings before acting")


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
        # No host timeout here, but the hook's budget: a state the hook cannot
        # compute in time could never be checked.
        current = snapshot(args.directory, time.monotonic() + GIT_BUDGET)
        if current is None:
            raise ValueError("No branch and default-branch merge base found")
        if args.kind == "diff":
            sys.stdout.buffer.write(patch(current, time.monotonic() + GIT_BUDGET))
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
