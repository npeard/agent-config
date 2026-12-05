"""Git helpers shared by the scripts and hooks that ask a repo about its branch.

Each returns None rather than raising: callers are hooks and report scripts
whose contract is to decline, not traceback, outside a repo. The one
exception is `strict`: a caller for whom a timeout read as "not a repo" would
silently switch off a gate (the review gate) has it raise TimeoutExpired.
"""

from __future__ import annotations

import os
import subprocess

# Local branch names tried when origin/HEAD is unset. A caller opts into more
# (thresholds adds "trunk"); widening this one would make the review gate
# start gating repos it has never gated.
LOCAL_DEFAULTS = ("main", "master")


def run(cwd, *args: str, timeout: float) -> str:
    """Stripped stdout of a git command run in `cwd`; raises on any failure.

    Read-only and non-interactive by construction: no optional index lock, no
    fsmonitor daemon and no credential prompt, so asking a repo a question
    neither writes to it nor hangs on it.
    """
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True,
        # git emits UTF-8; the locale codepage (cp1252) cannot decode a
        # branch name like that and leaves stdout None.
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=timeout,
    ).stdout.strip()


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


def default_branch(
    cwd, local_names: tuple[str, ...], timeout: float, strict: bool
) -> str | None:
    """The default branch: origin/HEAD, else the first of `local_names` that exists."""
    # Without --short, so a branch name containing "/" survives the prefix strip.
    head = git(
        cwd, "symbolic-ref", "refs/remotes/origin/HEAD", timeout=timeout, strict=strict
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
            strict=strict,
        ):
            return candidate
    return None


def branch_changed_files(
    cwd, pathspec_excludes: tuple[str, ...], timeout: float
) -> list[str] | None:
    """Repo-root-relative paths changed since HEAD left the default branch.

    None when there is no default branch or no merge base. Pass excludes as
    `:(top,exclude)dir/` so they match from the repo root, as the `:/` include does.
    """
    default = default_branch(cwd, LOCAL_DEFAULTS, timeout, strict=False)
    if not default:
        return None
    # A clone whose origin/HEAD names a branch with no local copy has only the
    # remote-tracking ref to compare against.
    base = git(
        cwd, "merge-base", default, "HEAD", timeout=timeout, strict=False
    ) or git(
        cwd,
        "merge-base",
        f"refs/remotes/origin/{default}",
        "HEAD",
        timeout=timeout,
        strict=False,
    )
    if not base:
        return None
    names = git(
        cwd,
        "diff",
        "--name-only",
        f"{base}..HEAD",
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
