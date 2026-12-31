"""Git helpers shared by the scripts that ask a repo about its branch.

Each returns None rather than raising: callers are report scripts whose
contract is to decline, not traceback, outside a repo.
"""

from __future__ import annotations

import os
import subprocess

# Local branch names tried when origin/HEAD is unset. A caller opts into more
# (thresholds adds "trunk").
LOCAL_DEFAULTS = ("main", "master")


# Read-only and non-interactive by construction: no optional index lock, no
# fsmonitor daemon and no credential prompt, so asking a repo a question
# neither writes to it nor hangs on it.
READ_ONLY_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def git(cwd, *args: str, timeout: float) -> str | None:
    """Stripped stdout of a read-only git command run in `cwd`, or None on any
    failure."""
    try:
        out = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args],
            cwd=cwd,
            env=READ_ONLY_ENV,
            capture_output=True,
            timeout=timeout,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    # UTF-8, not the locale encoding, which may not decode every branch name.
    return out.decode("utf-8", errors="replace").strip()


def default_branch(cwd, local_names: tuple[str, ...], timeout: float) -> str | None:
    """The default branch: origin/HEAD, else the first of `local_names` that exists."""
    # symbolic-ref without --short, so a branch name containing "/" survives
    # the prefix strip; it names a dangling origin/HEAD, which for-each-ref
    # would skip. -q exits 1 when origin/HEAD is unset.
    head = git(
        cwd,
        "symbolic-ref",
        "-q",
        "refs/remotes/origin/HEAD",
        timeout=timeout,
    )
    if head:
        return head.removeprefix("refs/remotes/origin/")
    for candidate in local_names:
        if git(
            cwd,
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/heads/{candidate}",
            timeout=timeout,
        ):
            return candidate
    return None


def default_base(
    cwd, local_names: tuple[str, ...], timeout: float
) -> tuple[str, str] | None:
    """(ref, merge base with HEAD) for the default branch: the local branch,
    else `refs/remotes/origin/<default>`, which is all a clone has whose
    origin/HEAD names a branch with no local copy. None when there is no
    default branch or no merge base. Up to five git calls, each `timeout`."""
    default = default_branch(cwd, local_names, timeout)
    if not default:
        return None
    for ref in (default, f"refs/remotes/origin/{default}"):
        base = git(cwd, "merge-base", ref, "HEAD", timeout=timeout)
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
    found = default_base(cwd, LOCAL_DEFAULTS, timeout)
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
    )
    return (names or "").splitlines()


def default_ref(cwd, local_names: tuple[str, ...], timeout: float) -> str | None:
    """A ref that names the default branch's tip: the local branch if there is
    one, else `origin/<name>`.

    `default_branch` reads origin/HEAD first, so its name may exist only on the
    remote; it falls back to the local names only when origin/HEAD is unset,
    which is the actions/checkout case. A caller that needs something to diff
    against, and so must accept a remote-only branch, asks here.
    """
    name = default_branch(cwd, local_names, timeout)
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
            ):
                return short
    return None
