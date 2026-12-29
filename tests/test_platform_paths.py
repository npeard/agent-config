"""The platform seam.

Linking is verified, never trusted: verify_link() is the guard that
catches a copy where a link should be.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

from conftest import run_git

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "platform_paths", REPO / "scripts" / "platform_paths.py"
)
platform_paths = importlib.util.module_from_spec(spec)
spec.loader.exec_module(platform_paths)


class TestInterpreter:
    def test_is_the_dev_envs_bin_python(self):
        got = platform_paths.interpreter(Path("/repo"))
        assert got == Path("/repo/.pixi/envs/dev/bin/python")


class TestVscodeUserDir:
    def test_macos_layout(self, monkeypatch):
        monkeypatch.setattr(platform_paths.sys, "platform", "darwin")
        home = Path("/Users/me")
        assert platform_paths.vscode_user_dir(home) == (
            home / "Library" / "Application Support" / "Code" / "User"
        )

    def test_linux_layout(self, monkeypatch):
        monkeypatch.setattr(platform_paths.sys, "platform", "linux")
        home = Path("/home/me")
        assert platform_paths.vscode_user_dir(home) == (
            home / ".config" / "Code" / "User"
        )


class TestLinkDir:
    def test_a_link_reads_through_to_the_source(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "SKILL.md").write_text("hello", encoding="utf-8")
        dest = tmp_path / "dest"
        platform_paths.link_dir(src, dest)
        assert (dest / "SKILL.md").read_text(encoding="utf-8") == "hello"

    def test_an_edit_at_the_source_is_seen_through_the_link(self, tmp_path):
        # The property that distinguishes a link from a copy, which is the
        # whole point: a copy would still read "before".
        src = tmp_path / "src"
        src.mkdir()
        (src / "SKILL.md").write_text("before", encoding="utf-8")
        dest = tmp_path / "dest"
        platform_paths.link_dir(src, dest)
        (src / "SKILL.md").write_text("after", encoding="utf-8")
        assert (dest / "SKILL.md").read_text(encoding="utf-8") == "after"

    def test_is_link_and_target_agree_with_what_was_made(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        dest = tmp_path / "dest"
        platform_paths.link_dir(src, dest)
        assert platform_paths.is_link(dest)
        assert platform_paths.link_target(dest) == src.resolve()

    def test_a_relative_target_resolves_against_the_link_not_the_cwd(
        self, tmp_path, monkeypatch
    ):
        """Latent today -- link_dir() writes absolute targets -- but a link
        made by hand or by another tool can be relative, and the OS follows
        one relative to the link's own directory. Anchoring it to the process
        cwd instead made the same link read differently depending on where
        preflight was invoked from, so a good link could be called a copy.
        """
        src = tmp_path / "src"
        src.mkdir()
        dest = tmp_path / "dest"
        dest.symlink_to(Path("src"), target_is_directory=True)
        # Somewhere with no "src" of its own, so a cwd-anchored resolve
        # produces a path that does not exist rather than a different one.
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        assert platform_paths.link_target(dest) == src.resolve()

    def test_a_plain_directory_is_not_a_link(self, tmp_path):
        plain = tmp_path / "plain"
        plain.mkdir()
        assert not platform_paths.is_link(plain)
        assert platform_paths.link_target(plain) is None


class TestVerifyLink:
    def test_a_real_link_into_the_repo_verifies(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / "skills" / "one").mkdir(parents=True)
        dest = tmp_path / "installed"
        platform_paths.link_dir(repo / "skills" / "one", dest)
        assert platform_paths.verify_link(dest, repo)

    def test_a_copy_is_refused(self, tmp_path):
        # A copy must not read as a successful install.
        import shutil

        repo = tmp_path / "repo"
        (repo / "skills" / "one").mkdir(parents=True)
        dest = tmp_path / "installed"
        shutil.copytree(repo / "skills" / "one", dest)
        assert not platform_paths.verify_link(dest, repo)

    def test_a_link_pointing_outside_the_repo_is_refused(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        dest = tmp_path / "installed"
        platform_paths.link_dir(elsewhere, dest)
        assert not platform_paths.verify_link(dest, repo)

    def test_a_missing_path_is_refused(self, tmp_path):
        assert not platform_paths.verify_link(tmp_path / "nope", tmp_path)


class TestInstallationCheckout:
    """A worktree resolves to its main checkout: the IDE lock names the folder
    VS Code has open, and installed skills link into the main checkout."""

    def test_a_worktree_resolves_to_the_main_checkout(self, git_repo: Path):
        worktree = git_repo / "a worktree"
        run_git(git_repo, "worktree", "add", "-q", "-b", "feature", str(worktree))
        assert (
            platform_paths.installation_checkout(worktree, timeout=20)
            == git_repo.resolve()
        )

    def test_the_main_checkout_resolves_to_itself(self, git_repo: Path):
        assert (
            platform_paths.installation_checkout(git_repo, timeout=20)
            == git_repo.resolve()
        )

    def test_a_plain_non_git_directory_resolves_to_itself(self, tmp_path):
        assert (
            platform_paths.installation_checkout(tmp_path, timeout=20)
            == tmp_path.resolve()
        )

    def test_a_hung_git_falls_back_to_the_root(self, tmp_path, monkeypatch):
        # A copy of this function without the timeout shipped once; a hung
        # git would then hang preflight and the SessionStart hook with it.
        (tmp_path / ".git").write_text("gitdir: elsewhere\n")

        def hang(argv, **kwargs):
            assert kwargs.get("timeout") == 20, "git must run under the timeout given"
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        monkeypatch.setattr(platform_paths.subprocess, "run", hang)
        assert (
            platform_paths.installation_checkout(tmp_path, timeout=20)
            == tmp_path.resolve()
        )


class TestPidAlive:
    def test_the_current_process_is_alive(self):
        assert platform_paths.pid_alive(os.getpid()) is True

    def test_an_unassigned_pid_is_not_alive(self):
        # Far past any plausible live pid, and not 0/negative, which have
        # special meanings on some platforms.
        assert platform_paths.pid_alive(2**31 - 1) is False
