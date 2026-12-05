#!/usr/bin/env python
"""Install agent-config's host adapters. Safe to re-run, on any platform.

Ported from install.sh, which could not run outside a POSIX shell and whose
`ln -s` silently deep-copied on Windows -- printing "Linked ..." for a copy
that would never track another edit. Every link written here is verified
afterwards for that reason.

The ordering below is load-bearing and was arrived at by fixing real
failures. Dependencies come first: the pinned workflow checkout is fetched and
verified, and the pixi environment materialized, before anything active changes,
so a failure leaves the previous registrations working. Then directories, the
instruction adapters, skill links and the prune, and only last hook
registration. Hooks name the dev interpreter in their command, so registering
before that interpreter exists writes hooks that cannot start and reports
success.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _load_platform_paths():
    """Import the sibling module without a package, and without a
    sys.path mutation `ruff --fix` would hoist above (E402) since this repo
    ships zero suppressions. Mirrors scripts/register_hooks.py's loader.
    """
    spec = importlib.util.spec_from_file_location(
        "platform_paths",
        Path(__file__).resolve().parent / "scripts" / "platform_paths.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_installation_contract():
    """Import the required sibling contract without relying on sys.path."""
    spec = importlib.util.spec_from_file_location(
        "installation_contract",
        Path(__file__).resolve().parent / "scripts" / "installation_contract.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


platform_paths = _load_platform_paths()
installation_contract = _load_installation_contract()
gitutil = installation_contract.load_gitutil()

REPO = Path(__file__).resolve().parent


def back_up(dest: Path) -> Path:
    """Move dest aside under a dated name.

    Dated rather than a fixed .bak: with one name a second run destroyed the
    only copy of what the first replaced, and ~/.claude had already lost
    three generations of settings that way. The serial covers two runs
    inside one second, which is what a test does.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = dest.with_name(f"{dest.name}.{stamp}.bak")
    serial = 0
    while backup.exists() or platform_paths.is_link(backup):
        serial += 1
        backup = dest.with_name(f"{dest.name}.{stamp}-{serial}.bak")
    print(f"Backing up existing {dest} to {backup}")
    dest.rename(backup)
    return backup


def clear(dest: Path) -> None:
    """Make dest free without ever destroying anything irreplaceable.

    A link is ours to remove outright: it holds no content of its own and
    what it points at is untouched. Anything else that exists is somebody's
    real data. install.sh tested `-e` and moved it aside; narrowing that to
    files only meant a directory sitting at ~/.claude/CLAUDE.md or at a
    skill path was recursively deleted with no backup at all.
    """
    if platform_paths.is_link(dest):
        # A junction is removed as a directory, a symlink as a file.
        if not dest.is_symlink():
            dest.rmdir()
        else:
            dest.unlink()
    elif dest.exists():
        back_up(dest)


def install_generated_file(dest: Path, expected: str) -> None:
    """Install one exact generated adapter without overwriting user data."""
    if dest.is_file() and not platform_paths.is_link(dest):
        try:
            if dest.read_text(encoding="utf-8") == expected:
                return
        except UnicodeDecodeError:
            # Unreadable text is still user data; clear() preserves its bytes.
            pass
    clear(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(expected, encoding="utf-8")


def install_instructions(home: Path) -> None:
    """Install the exact Claude and Codex adapters from the canonical source."""
    for dest, expected in installation_contract.instruction_adapters(REPO, home):
        install_generated_file(dest, expected)
    for dest, expected in installation_contract.codex_role_adapters(REPO, home):
        if installation_contract.is_generated_role(dest, REPO):
            dest.unlink()
        install_generated_file(dest, expected)
    for path in installation_contract.stale_roles(REPO, home):
        path.unlink()
        print(f"Pruned {path} (role no longer exists)")


def install_link(src: Path, dest: Path) -> str | None:
    """Link dest to src and verify it; return a problem description or None."""
    if (
        platform_paths.verify_link(dest, src)
        and platform_paths.link_target(dest) == src.resolve()
    ):
        return None
    clear(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        platform_paths.link_dir(src, dest)
    except OSError as exc:
        return str(exc)
    # Verified, not trusted: a copy reports success just as loudly.
    if not platform_paths.verify_link(dest, src):
        return "produced a copy rather than a link"
    print(f"Linked {dest} -> {src}")
    return None


def install_skills(installed: Path) -> list[str]:
    """Link every skill this repo carries, and verify each one landed."""
    source = REPO / "skills"
    installed.mkdir(parents=True, exist_ok=True)
    problems = []
    for src in sorted(p for p in source.iterdir() if p.is_dir()):
        if problem := install_link(src, installed / src.name):
            problems.append(f"{src.name}: {problem}")
    return problems


def prune(installed: Path) -> None:
    """Drop links into this repo whose skill is gone.

    A renamed or deleted skill otherwise leaves its link behind, and a stale
    link is offered to every session as a real skill. Only links into this
    repo are pruned: another tool's links, and links from a clone kept
    elsewhere, are not ours to remove.
    """
    if not installed.is_dir():
        return
    for p in sorted(installed.iterdir()):
        if not platform_paths.is_link(p):
            continue
        target = platform_paths.link_target(p)
        if target is None or (REPO / "skills") not in target.parents:
            continue
        if not target.exists():
            clear(p)
            print(f"Pruned {p} -> {target} (skill no longer exists)")


def prepare_workflow(home: Path) -> Path:
    contract = installation_contract
    checkout = contract.workflow_pin(home)
    problem = contract.workflow_pin_problem(checkout)
    if problem is None:
        return checkout
    # A slow disk or a broken git says nothing about the pin's content, so it
    # is not grounds to replace it.
    # The pin directory is named by its revision under the installer's own
    # store, so a real directory at the wrong revision is ours to replace; only
    # a link or a file there is somebody else's and is left alone.
    if (
        problem == contract.CANNOT_VERIFY
        or platform_paths.is_link(checkout)
        or (checkout.exists() and not checkout.is_dir())
    ):
        raise OSError(f"{checkout} {problem}. Move it aside and rerun the installer.")

    checkout.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=checkout.parent) as temp:
        candidate = Path(temp) / "checkout"
        candidate.mkdir()
        git = gitutil.run
        git(candidate, "init", "--quiet", timeout=15)
        git(
            candidate,
            "fetch",
            "--quiet",
            "--no-tags",
            "--depth=1",
            contract.SUPERPOWERS_URL,
            contract.SUPERPOWERS_REV,
            timeout=120,
        )
        git(candidate, "checkout", "--quiet", "--detach", "FETCH_HEAD", timeout=30)
        if fetched := contract.workflow_pin_problem(candidate):
            raise OSError(
                f"Fetched checkout {fetched}; expected {contract.SUPERPOWERS_REV}."
            )
        displaced = None
        if checkout.exists():
            # Only after the replacement verified, so a failed fetch leaves the
            # old pin where it was. Whatever is there is unverified, possibly
            # with the user's edits or commits: kept beside the store, never
            # in the temp dir that is deleted on exit.
            displaced = back_up(checkout)
        try:
            candidate.rename(checkout)
        except OSError:
            # A concurrent install may have published the same verified pin.
            if contract.workflow_pin_problem(checkout) is not None:
                # Restore only into an empty slot; otherwise the backup stays
                # where it is. The rename's own error is the one reported.
                if displaced is not None and not checkout.exists():
                    with contextlib.suppress(OSError):
                        displaced.rename(checkout)
                raise
            if displaced is not None:
                print(
                    f"A concurrent install published the verified pin first; "
                    f"the previous checkout stays at {displaced}"
                )
    return checkout


def owns_workflow_link(home: Path, dest: Path) -> bool:
    target = platform_paths.link_target(dest)
    store = installation_contract.workflow_pin(home).parent.resolve()
    if target is None or store not in target.parents:
        return False
    parts = target.relative_to(store).parts
    return (
        len(parts) == 3
        and len(parts[0]) == 40
        and all(char in "0123456789abcdef" for char in parts[0])
        and parts[1] == "skills"
        and dest.name == installation_contract.WORKFLOW_PREFIX + parts[2]
    )


def prune_workflow(home: Path, installed: Path, keep: dict[str, Path]) -> None:
    for dest in sorted(installed.glob(f"{installation_contract.WORKFLOW_PREFIX}*")):
        if dest.name not in keep and owns_workflow_link(home, dest):
            clear(dest)
            print(f"Pruned managed workflow link {dest}")


def install_workflow(
    home: Path, installed: Path, sources: dict[str, Path]
) -> list[str]:
    problems = []
    for name, source in sources.items():
        dest = installed / name
        if platform_paths.is_link(dest) and not owns_workflow_link(home, dest):
            back_up(dest)
        if problem := install_link(source, dest):
            problems.append(f"{name}: {problem}")
    if not problems:
        prune_workflow(home, installed, sources)
    return problems


def materialize_env() -> int:
    if shutil.which("pixi") is None:
        print(
            "error: pixi is not on PATH. This repo is pixi-managed; install",
            file=sys.stderr,
        )
        print("       pixi from https://pixi.sh and re-run.", file=sys.stderr)
        return 1
    print("Materializing dev environment (pixi install -e dev)...")
    result = subprocess.run(
        ["pixi", "install", "-e", "dev", "--manifest-path", str(REPO / "pixi.toml")],
        check=False,
    )
    return result.returncode


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home(),
        help="install under this home instead of ~",
    )
    parser.add_argument(
        "--skip-env",
        action="store_true",
        help="do not run pixi install or register hooks (the workflow pin is still fetched)",
    )
    parser.add_argument(
        "--remove-workflow",
        action="store_true",
        help="remove only managed upstream skill links before selecting an older release",
    )
    args = parser.parse_args(argv)
    args.home = args.home.resolve()
    destinations = installation_contract.skill_destinations(args.home)
    if args.remove_workflow:
        for installed in destinations:
            prune_workflow(args.home, installed, {})
        return 0

    try:
        workflow = prepare_workflow(args.home)
        sources = installation_contract.workflow_sources(workflow)
    except (
        OSError,
        installation_contract.WorkflowError,
        subprocess.SubprocessError,
    ) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        print(
            f"error: could not prepare the pinned Superpowers checkout: {detail.strip()}",
            file=sys.stderr,
        )
        return 1

    py = platform_paths.interpreter(REPO)
    if not args.skip_env:
        if (rc := materialize_env()) != 0:
            return rc
        if not py.exists():
            print(f"error: expected {py} after pixi install", file=sys.stderr)
            return 1

    install_instructions(args.home)
    problems = []
    for installed in destinations:
        problems.extend(
            f"{installed}: {problem}" for problem in install_skills(installed)
        )
        problems.extend(
            f"{installed}: {problem}"
            for problem in install_workflow(args.home, installed, sources)
        )
        prune(installed)
    # The one stable path hooks and prose use to find this checkout, wherever
    # it was cloned.
    if problem := install_link(REPO, installation_contract.repo_link(args.home)):
        problems.append(f"{installation_contract.repo_link(args.home)}: {problem}")
    if problems:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        return 1

    if args.skip_env:
        return 0

    # --settings is passed explicitly because each registrar defaults to the
    # real home, which would make --home write hooks outside the home named.
    registrars = (
        ("register_hooks.py", args.home / ".claude" / "settings.json"),
        ("register_codex_hooks.py", args.home / ".codex" / "hooks.json"),
    )
    for registrar, settings in registrars:
        result = subprocess.run(
            [str(py), str(REPO / "scripts" / registrar), "--settings", str(settings)],
            check=False,
        )
        if result.returncode != 0:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
