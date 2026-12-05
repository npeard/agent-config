"""Canonical installer inputs shared by the host adapters and preflight."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path


def load_gitutil():
    """The sibling by path: install.py loads this file by path too, so the
    scripts directory is not on sys.path there. Public so install.py takes the
    same module object, not a re-export."""
    if "gitutil" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "gitutil", Path(__file__).resolve().parent / "gitutil.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["gitutil"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop("gitutil", None)
            raise
    return sys.modules["gitutil"]


gitutil = load_gitutil()

GUIDANCE_NAME = "AGENTS.md"
CODEX_HEADER = "<!-- Generated from {source}; rerun this repository's installer to refresh. -->\n\n"


def codex_snapshot(repo: Path) -> str:
    source = (repo / GUIDANCE_NAME).as_posix()
    guidance = (repo / GUIDANCE_NAME).read_text(encoding="utf-8")
    return CODEX_HEADER.format(source=source) + guidance


def instruction_adapters(repo: Path, home: Path) -> tuple[tuple[Path, str], ...]:
    return (
        (home / ".claude" / "CLAUDE.md", f"@{(repo / GUIDANCE_NAME).as_posix()}\n"),
        (home / ".codex" / "AGENTS.md", codex_snapshot(repo)),
    )


ROLES_DIR = Path("codex") / "agents"
ROLE_HEADER = (
    "# Generated from {source}; rerun this repository's installer to refresh.\n\n"
)


def codex_role_adapters(repo: Path, home: Path) -> tuple[tuple[Path, str], ...]:
    """Codex agent roles, which Codex discovers in ~/.codex/agents/.

    Generated copies rather than links, like the AGENTS.md snapshot: the
    header names the source, which is also how is_generated_role()
    recognises a file as ours.
    """
    return tuple(
        (
            home / ".codex" / "agents" / src.name,
            ROLE_HEADER.format(source=src.as_posix()) + src.read_text(encoding="utf-8"),
        )
        for src in sorted((repo / ROLES_DIR).glob("*.toml"))
    )


def is_generated_role(path: Path, repo: Path) -> bool:
    """Whether `path` is a role file this checkout's installer wrote.

    The header tells the reader to rerun the installer rather than edit the
    file, so a file carrying it is the installer's to replace or remove
    without a backup. Backing up regenerated content would only pile dated
    copies into the directory Codex scans for roles.
    """
    prefix = ROLE_HEADER.format(source=(repo / ROLES_DIR).as_posix() + "/").split(";")[
        0
    ]
    try:
        with path.open(encoding="utf-8") as handle:
            return handle.readline().startswith(prefix)
    except (OSError, UnicodeError):
        return False


def stale_roles(repo: Path, home: Path) -> list[Path]:
    """Generated role files whose source role no longer exists."""
    current = {dest for dest, _ in codex_role_adapters(repo, home)}
    installed = home / ".codex" / "agents"
    return (
        [
            path
            for path in sorted(installed.glob("*.toml"))
            if path not in current and is_generated_role(path, repo)
        ]
        if installed.is_dir()
        else []
    )


def skill_destinations(home: Path) -> tuple[Path, Path]:
    return (home / ".claude" / "skills", home / ".agents" / "skills")


def repo_link(home: Path) -> Path:
    """The stable locator for the checkout the installer ran from."""
    return home / ".agents" / "agent-config"


# Pinned so every machine runs the same reviewed procedures. To bump, change
# URL, REV and VERSION together; confirm the commit exists upstream with
# `git ls-remote <url> <rev>` and that its package version matches.
SUPERPOWERS_URL = "https://github.com/obra/superpowers.git"
SUPERPOWERS_REV = "22f0b463e7a5e579904dd6211a520321035526f7"
SUPERPOWERS_VERSION = "7.0.2"
WORKFLOW_PREFIX = "agent-config-superpowers-"


class WorkflowError(LookupError):
    """The pinned checkout or a procedure in it cannot be resolved. Its own
    class, so callers that report it as a checkout problem do not also
    swallow an unrelated KeyError or IndexError."""


def workflow_pin(home: Path) -> Path:
    return (
        home / ".agents" / "agent-config-dependencies" / "superpowers" / SUPERPOWERS_REV
    )


def workflow_sources(checkout: Path) -> dict[str, Path]:
    """Skill directories the pin tracks.

    Tracked files only, matching workflow_pin_problem: an untracked
    skills/x/SKILL.md passes verification and must not be linked as a skill.
    """
    try:
        listed = gitutil.run(
            checkout, "ls-files", "-z", "--", "skills/*/SKILL.md", timeout=5
        )
    except (OSError, subprocess.SubprocessError) as exc:
        stderr = getattr(exc, "stderr", None)
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        detail = f"{exc}: {stderr.strip()}" if stderr and stderr.strip() else exc
        raise WorkflowError(f"cannot list skills in {checkout}: {detail}") from exc
    return {
        WORKFLOW_PREFIX + parts[1]: checkout / "skills" / parts[1]
        for name in sorted(listed.split("\0"))
        if len(parts := name.split("/")) == 3 and (checkout / name).is_file()
    }


CANNOT_VERIFY = "cannot verify checkout with Git"
MODIFIED = "has missing or modified files"


def workflow_pin_problem(checkout: Path) -> str | None:
    """Check the exact revision and tracked files without contacting upstream."""
    if not checkout.exists():
        return "missing"
    try:
        if (checkout / ".git").is_dir():
            revision = gitutil.run(checkout, "rev-parse", "HEAD", timeout=5)
            if revision != SUPERPOWERS_REV:
                return f"has revision {revision}"
            # Tracked content only: a pinned skill's own script may write a
            # cache or log beside it, which must not condemn the pin forever.
            dirty = gitutil.run(
                checkout,
                "status",
                "--porcelain",
                "--untracked-files=no",
                timeout=5,
            )
            if not dirty and workflow_sources(checkout):
                return None
    except (OSError, WorkflowError, subprocess.SubprocessError):
        return CANNOT_VERIFY
    return MODIFIED


def workflow_procedure(home: Path, name: str) -> Path:
    """Resolve `superpowers:NAME` or `NAME` to the pinned SKILL.md.

    Resolving by path, not by host registration, keeps the answer the same
    whether or not Claude also has the upstream plugin installed.
    """
    short = name.removeprefix("superpowers:")
    if not short or short in (".", "..") or any(c in short for c in "/\\:"):
        raise WorkflowError(f"invalid procedure name {name!r}")
    pin = workflow_pin(home)
    if problem := workflow_pin_problem(pin):
        raise WorkflowError(
            f"pinned checkout {pin} {problem}; run install.py to repair"
        )
    skill = pin / "skills" / short / "SKILL.md"
    if WORKFLOW_PREFIX + short not in workflow_sources(pin):
        raise WorkflowError(f"no pinned procedure named {short!r} under {pin}")
    return skill
