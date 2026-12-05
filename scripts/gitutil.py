"""Git helpers shared by the scripts and hooks that ask a repo about its branch.

Each returns None rather than raising: callers are hooks and report scripts
whose contract is to decline, not traceback, outside a repo.
"""

from __future__ import annotations

import subprocess

# Local branch names tried when origin/HEAD is unset. A caller opts into more
# (thresholds adds "trunk"); widening this one would make the review gate
# start gating repos it has never gated.
LOCAL_DEFAULTS = ("main", "master")


def git(cwd, *args: str, timeout: float) -> str | None:
    """Stripped stdout of a git command run in `cwd`, or None on any failure."""
    try:
        out = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            # git emits UTF-8; the locale codepage (cp1252) cannot decode a
            # branch name like that and leaves stdout None.
            encoding="utf-8",
            errors="replace",
            check=True,
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    return out.stdout.strip()


def default_branch(cwd, local_names: tuple[str, ...], timeout: float) -> str | None:
    """The default branch: origin/HEAD, else the first of `local_names` that exists."""
    # Without --short, so a branch name containing "/" survives the prefix strip.
    head = git(cwd, "symbolic-ref", "refs/remotes/origin/HEAD", timeout=timeout)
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


def branch_changed_files(
    cwd, pathspec_excludes: tuple[str, ...], timeout: float
) -> list[str] | None:
    """Repo-root-relative paths changed since HEAD left the default branch.

    None when there is no default branch or no merge base. Pass excludes as
    `:(top,exclude)dir/` so they match from the repo root, as the `:/` include does.
    """
    default = default_branch(cwd, LOCAL_DEFAULTS, timeout)
    if not default:
        return None
    # A clone whose origin/HEAD names a branch with no local copy has only the
    # remote-tracking ref to compare against.
    base = git(cwd, "merge-base", default, "HEAD", timeout=timeout) or git(
        cwd, "merge-base", f"refs/remotes/origin/{default}", "HEAD", timeout=timeout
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
    )
    return (names or "").splitlines()
