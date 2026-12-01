"""Canonical installer inputs shared by the host adapters and preflight."""

from __future__ import annotations

from pathlib import Path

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
    header names the source, which is also how prune_roles() recognises a
    file as ours.
    """
    return tuple(
        (
            home / ".codex" / "agents" / src.name,
            ROLE_HEADER.format(source=src.as_posix()) + src.read_text(encoding="utf-8"),
        )
        for src in sorted((repo / ROLES_DIR).glob("*.toml"))
    )


def skill_destinations(home: Path) -> tuple[Path, Path]:
    return (home / ".claude" / "skills", home / ".agents" / "skills")


def repo_link(home: Path) -> Path:
    """The stable locator for the checkout the installer ran from."""
    return home / ".agents" / "agent-config"
