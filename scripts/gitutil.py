"""Git helpers shared by the scripts and hooks that ask a repo about its branch.

Each returns None rather than raising: callers are hooks and report scripts
whose contract is to decline, not traceback, outside a repo. The one
exception is `strict`: a caller for whom a timeout read as "not a repo" would
silently switch off a gate (the review gate) has it raise TimeoutExpired, and
has a failed default-branch query raise rather than read as "no default".
"""

from __future__ import annotations

import os
import subprocess

# Local branch names tried when origin/HEAD is unset. A caller opts into more
# (thresholds adds "trunk"); widening this one would make the review gate
# start gating repos it has never gated.
LOCAL_DEFAULTS = ("main", "master")


# Read-only and non-interactive by construction: no optional index lock, no
# fsmonitor daemon and no credential prompt, so asking a repo a question
# neither writes to it nor hangs on it.
READ_ONLY_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def run_bytes(
    cwd, *args: str, timeout: float, stdin: bytes | None, ok_codes: tuple[int, ...]
) -> bytes:
    """Raw stdout of a read-only git command run in `cwd`.

    Raw, so non-UTF-8 paths and patches survive. Raises CalledProcessError
    when git exits outside `ok_codes`, and on any other failure.
    """
    cmd = ["git", "-c", "core.fsmonitor=false", *args]
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=READ_ONLY_ENV,
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode not in ok_codes:
        raise subprocess.CalledProcessError(result.returncode, cmd)
    return result.stdout


def run(cwd, *args: str, timeout: float) -> str:
    """Stripped stdout of a read-only git command run in `cwd`; raises on any
    failure."""
    out = run_bytes(cwd, *args, timeout=timeout, stdin=None, ok_codes=(0,))
    # UTF-8, not the locale codepage: cp1252 cannot decode every branch name.
    return out.decode("utf-8", errors="replace").strip()


def git(cwd, *args: str, timeout: float, strict: bool) -> str | None:
    """`run`, or None on any failure (a timeout raises instead when `strict`)."""
    try:
        return run(cwd, *args, timeout=timeout)
    except subprocess.TimeoutExpired:
        if strict:
            raise
        return None
    except (subprocess.SubprocessError, OSError):
        return None


def _ref_query(cwd, *args: str, timeout: float, strict: bool) -> str | None:
    """A ref query's output, or None when git exits 1 for "no such ref". Any
    other failure is None too, unless `strict`: then it raises, since a gate
    that cannot tell a missing default from a failed query cannot rule itself
    out."""
    try:
        out = run_bytes(cwd, *args, timeout=timeout, stdin=None, ok_codes=(0, 1))
    except (subprocess.SubprocessError, OSError):
        if strict:
            raise
        return None
    return out.decode("utf-8", errors="replace").strip() or None


def default_branch(
    cwd, local_names: tuple[str, ...], timeout: float, strict: bool
) -> str | None:
    """The default branch: origin/HEAD, else the first of `local_names` that exists."""
    # symbolic-ref without --short, so a branch name containing "/" survives
    # the prefix strip; it names a dangling origin/HEAD, which for-each-ref
    # would skip. -q exits 1 when origin/HEAD is unset.
    head = _ref_query(
        cwd,
        "symbolic-ref",
        "-q",
        "refs/remotes/origin/HEAD",
        timeout=timeout,
        strict=strict,
    )
    if head:
        return head.removeprefix("refs/remotes/origin/")
    for candidate in local_names:
        if _ref_query(
            cwd,
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/heads/{candidate}",
            timeout=timeout,
            strict=strict,
        ):
            return candidate
    return None


def default_base(
    cwd, local_names: tuple[str, ...], timeout: float, strict: bool
) -> tuple[str, str] | None:
    """(ref, merge base with HEAD) for the default branch: the local branch,
    else `refs/remotes/origin/<default>`, which is all a clone has whose
    origin/HEAD names a branch with no local copy. None when there is no
    default branch or no merge base. Up to five git calls, each `timeout`."""
    default = default_branch(cwd, local_names, timeout, strict)
    if not default:
        return None
    for ref in (default, f"refs/remotes/origin/{default}"):
        base = git(cwd, "merge-base", ref, "HEAD", timeout=timeout, strict=strict)
        if base:
            return ref, base
    return None


def branch_changed_files(
    cwd, pathspec_excludes: tuple[str, ...], timeout: float
) -> list[str] | None:
    """Repo-root-relative paths changed since HEAD left the default branch.

    None when there is no default branch or no merge base. Pass excludes as
    `:(top,exclude)dir/` so they match from the repo root, as the `:/` include does.
    """
    found = default_base(cwd, LOCAL_DEFAULTS, timeout, strict=False)
    if not found:
        return None
    names = git(
        cwd,
        "diff",
        "--name-only",
        f"{found[1]}..HEAD",
        "--",
        ":/",
        *pathspec_excludes,
        timeout=timeout,
        strict=False,
    )
    return (names or "").splitlines()


def default_ref(
    cwd, local_names: tuple[str, ...], timeout: float, strict: bool
) -> str | None:
    """A ref that names the default branch's tip: the local branch if there is
    one, else `origin/<name>`.

    `default_branch` reads origin/HEAD first, so its name may exist only on the
    remote; it falls back to the local names only when origin/HEAD is unset,
    which is the actions/checkout case. A caller that needs something to diff
    against, and so must accept a remote-only branch, asks here.
    """
    name = default_branch(cwd, local_names, timeout, strict)
    for candidate in (name,) if name else local_names:
        for refname, short in (
            (f"refs/heads/{candidate}", candidate),
            (f"refs/remotes/origin/{candidate}", f"origin/{candidate}"),
        ):
            if git(
                cwd,
                "rev-parse",
                "--verify",
                "--quiet",
                refname,
                timeout=timeout,
                strict=strict,
            ):
                return short
    return None
