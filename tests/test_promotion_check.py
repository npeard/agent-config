"""Contract tests for hooks/promotion-check.py.

The hook is a pure JSON filter -- a payload on stdin, an optional payload on
stdout -- so it is exercised through that contract as a subprocess. No git or
filesystem state is involved, and the tests stay valid however the internals
are refactored.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import platform_paths_helper as pp
import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "promotion-check.py"
# run_hook pins the hook's master repo to MASTER through AGENT_CONFIG_REPO, so
# the self-guard cases do not depend on whether this machine has the config
# installed at ~/.agents/agent-config.
PROJECTS = Path.home() / "Documents" / "Projects"
MASTER = str(PROJECTS / "agent-config")
OTHER = str(PROJECTS / "other-project")


@pytest.fixture(autouse=True)
def private_stamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # The once-per-agent marker lives under the temp directory; without this a
    # test's session id would leak into other tests and into real sessions.
    # TMPDIR must exist, or tempfile ignores it and uses the system directory.
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("TMPDIR", str(state))
    monkeypatch.setenv("TEMP", str(state))
    monkeypatch.setenv("TMP", str(state))


def run_hook(payload: dict, home: Path | None = None) -> str:
    env = os.environ | {"AGENT_CONFIG_REPO": MASTER}
    if home is not None:
        # With no override the hook finds the master repo through
        # ~/.agents/agent-config, so a scratch home lets a test build the
        # whole scenario instead of testing whatever this machine has installed.
        env = {k: v for k, v in env.items() if k != "AGENT_CONFIG_REPO"} | {
            "CLAUDE_CONFIG_REPO": "",
            "HOME": str(home),
            "USERPROFILE": str(home),
        }
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return result.stdout.strip()


def fired(payload: dict, home: Path | None = None) -> bool:
    out = run_hook(payload, home)
    if not out:
        return False
    # A fired hook must emit the shape Claude Code expects, not just text.
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert parsed["hookSpecificOutput"]["additionalContext"]
    return True


def write(path: str) -> dict:
    return {"tool_input": {"file_path": path}}


def test_codex_bash_payload_emits_posttooluse():
    """Codex's Bash-shaped payload reaches the existing promotion advisory."""
    out = run_hook(
        {
            "cwd": OTHER,
            "session_id": "codex-session",
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "echo guidance > AGENTS.md"},
            "tool_response": {},
        }
    )
    assert json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"


def seen(session: str, agent: str | None) -> dict:
    payload = {"session_id": session, **write(f"{OTHER}/AGENTS.md")}
    if agent:
        payload["agent_id"] = agent
    return payload


def test_identical_advisory_is_emitted_once_per_agent():
    assert fired(seen("s1", "a1"))
    assert not fired(seen("s1", "a1"))
    # A different agent never saw the first advisory.
    assert fired(seen("s1", "a2"))
    # The orchestrator (no agent_id) is its own reader, and a new session resets.
    assert fired(seen("s1", None))
    assert not fired(seen("s1", None))
    assert fired(seen("s2", "a1"))


def test_no_session_id_always_fires():
    assert fired(write(f"{OTHER}/AGENTS.md"))
    assert fired(write(f"{OTHER}/AGENTS.md"))


class TestMatchesRealFilenames:
    """The patterns are lowercase but os.path.normcase only lowercases on
    Windows, so on macOS and Linux the hook silently never fired for the
    real, capitalised filenames it exists to catch."""

    @pytest.mark.parametrize(
        "path",
        [
            f"{OTHER}/CLAUDE.md",
            f"{OTHER}/claude.md",
            f"{OTHER}/AGENTS.md",
            f"{OTHER}/nested/dir/CLAUDE.md",
            f"{OTHER}/skills/my-skill/SKILL.md",
            f"{OTHER}/skills/my-skill/skill.md",
            f"{OTHER}/memory/some-fact.md",
            f"{OTHER}/.claude/memory/some-fact.md",
        ],
    )
    def test_fires(self, path: str):
        assert fired(write(path)), path


class TestIgnoresEverythingElse:
    @pytest.mark.parametrize(
        "path",
        [
            f"{OTHER}/src/main.py",
            f"{OTHER}/README.md",
            f"{OTHER}/docs/design.md",
            f"{OTHER}/skills/my-skill/reference.md",
        ],
    )
    def test_silent(self, path: str):
        assert not fired(write(path)), path


class TestMasterRepoSelfGuard:
    """Editing the master repo is the promotion, so nagging there is noise."""

    @pytest.mark.parametrize(
        "path",
        [
            f"{MASTER}/AGENTS.md",
            f"{MASTER}/skills/quantikz/SKILL.md",
            # normpath must collapse the traversal before the prefix test,
            # which is the bug class fixed in 237c1d7.
            f"{MASTER}/skills/../AGENTS.md",
            f"{MASTER}//AGENTS.md",
            f"{MASTER}/./AGENTS.md",
        ],
    )
    def test_silent_inside_master(self, path: str):
        assert not fired(write(path)), path

    def test_sibling_with_shared_prefix_still_fires(self):
        """`agent-config-other` is not inside `agent-config`; a plain
        startswith without the separator would swallow it."""
        assert fired(write(f"{MASTER}-other/CLAUDE.md"))


class TestPayloadHandling:
    def test_missing_file_path_is_silent(self):
        assert not fired({"tool_input": {}})

    def test_empty_payload_is_silent(self):
        assert not fired({})

    def test_falls_back_to_tool_response_filepath(self):
        assert fired({"tool_response": {"filePath": f"{OTHER}/CLAUDE.md"}})

    def test_tool_input_wins_over_tool_response(self):
        assert not fired(
            {
                "tool_input": {"file_path": f"{OTHER}/src/main.py"},
                "tool_response": {"filePath": f"{OTHER}/CLAUDE.md"},
            }
        )


class TestInstalledSymlinkPaths:
    """The installer links ~/.claude/skills/<name> into the master repo, so
    editing the config through its installed path must still be recognised as
    editing the master repo."""

    def test_silent_through_a_link_into_the_master_repo(self, tmp_path: Path):
        """Constructed in a scratch home rather than read off the real one.
        Keying on whether this machine happens to have the config installed
        meant the assertion skipped on every CI runner, so the case the
        hook's realpath exists for went unexercised exactly where nobody
        would notice. link_dir is the installer's own primitive -- a junction
        on Windows, a symlink elsewhere -- and needs elevation on neither.
        """
        master = tmp_path / ".agents" / "agent-config"
        (master / "skills" / "quantikz").mkdir(parents=True)
        (master / "skills" / "quantikz" / "SKILL.md").write_text("x", encoding="utf-8")
        installed = tmp_path / ".claude" / "skills"
        installed.mkdir(parents=True)
        pp.link_dir(master / "skills" / "quantikz", installed / "quantikz")
        assert not fired(write(str(installed / "quantikz" / "SKILL.md")), home=tmp_path)

    def test_env_override_beats_the_installed_link(self, tmp_path: Path):
        """Resolution order: AGENT_CONFIG_REPO first, the link second."""
        linked = tmp_path / ".agents" / "agent-config"
        override = tmp_path / "clone"
        for repo in (linked, override):
            (repo / "skills" / "x").mkdir(parents=True)
            (repo / "skills" / "x" / "SKILL.md").write_text("x", encoding="utf-8")
        env = os.environ | {
            "AGENT_CONFIG_REPO": str(override),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
        }

        def fires(path: Path) -> bool:
            return bool(
                subprocess.run(
                    [sys.executable, str(HOOK)],
                    input=json.dumps(write(str(path / "skills" / "x" / "SKILL.md"))),
                    capture_output=True,
                    text=True,
                    check=True,
                    env=env,
                ).stdout.strip()
            )

        assert not fires(override)
        assert fires(linked)

    def test_still_fires_for_a_link_outside_the_master_repo(self, tmp_path: Path):
        """The other half of the same contract: resolving links must not turn
        into resolving them away, or the hook goes silent for everything."""
        master = tmp_path / ".agents" / "agent-config"
        master.mkdir(parents=True)
        elsewhere = tmp_path / "other-project" / "skills" / "quantikz"
        elsewhere.mkdir(parents=True)
        (elsewhere / "SKILL.md").write_text("x", encoding="utf-8")
        link = tmp_path / "linked-skill"
        pp.link_dir(elsewhere, link)
        assert fired(write(str(link / "SKILL.md")), home=tmp_path)

    @pytest.mark.skipif(
        os.name == "nt",
        reason=(
            "creating a file symlink on Windows needs elevation or Developer "
            "Mode; junctions are directory-only so they cannot substitute. "
            "The hook's path-canonicalisation is still covered by the other "
            "tests in this file."
        ),
    )
    def test_still_fires_for_a_symlink_outside_the_master_repo(self, tmp_path: Path):
        target = tmp_path / "CLAUDE.md"
        target.write_text("x")
        link = tmp_path / "linked-CLAUDE.md"
        link.symlink_to(target)
        assert fired(write(str(link)))


def bash(command: str, cwd: str = OTHER) -> dict:
    return {"tool_input": {"command": command}, "cwd": cwd}


class TestBashWrites:
    """Sessions are routinely told to edit files with `sed`, a heredoc or a
    short script rather than the Write and Edit tools, and in such a session a
    hook registered only for Write|Edit never fires at all. Verified on this
    repo's own history: 22 commits of exactly the work this hook exists to
    catch, zero firings.
    """

    @pytest.mark.parametrize(
        "command",
        [
            f"sed -i '' 's/a/b/' {OTHER}/CLAUDE.md",
            f"sed -i.bak 's/a/b/' {OTHER}/skills/s/SKILL.md",
            f"echo hi >> {OTHER}/CLAUDE.md",
            f"echo hi > {OTHER}/memory/fact.md",
            f"cat > {OTHER}/CLAUDE.md <<EOF\nbody\nEOF",
            f"tee -a {OTHER}/CLAUDE.md < /dev/null",
            f"cp draft.md {OTHER}/CLAUDE.md",
            f"mv draft.md {OTHER}/skills/s/SKILL.md",
            f"printf x > {OTHER}/CLAUDE.md 2>/dev/null",
            f"true; echo hi > {OTHER}/CLAUDE.md",
            f"(true);(true)&&(printf hi)>| {OTHER}/CLAUDE.md",
            f"wc -l <<<hello; printf x >> {OTHER}/CLAUDE.md",
            pytest.param(
                r"printf x > C:\Projects\other\CLAUDE.md",
                marks=pytest.mark.skipif(
                    sys.platform != "win32", reason="a drive path is relative on POSIX"
                ),
            ),
            r"cp from '/outside/a b/CLAUDE.md'",
        ],
    )
    def test_a_write_shaped_command_fires(self, command: str):
        assert fired(bash(command)), command

    def test_a_relative_path_resolves_against_the_payload_cwd(self):
        """Resolving against the hook process's own cwd instead would land in
        whatever directory Claude Code happened to start the hook in."""
        assert fired(bash("echo hi > CLAUDE.md", cwd=OTHER))

    @pytest.mark.parametrize(
        "command",
        [
            f"grep -rn TODO {OTHER}/CLAUDE.md",
            f"cat {OTHER}/CLAUDE.md",
            f"ls {OTHER}/skills",
            f"wc -l {OTHER}/CLAUDE.md {OTHER}/skills/s/SKILL.md",
            "grep CLAUDE.md -r .",
            f'echo ">" "{OTHER}/CLAUDE.md"',
            f"cat <<EOF\nbody > {OTHER}/CLAUDE.md\nEOF",
        ],
    )
    def test_a_read_only_command_is_silent(self, command: str):
        assert not fired(bash(command)), command

    def test_a_read_redirected_elsewhere_does_not_flag_the_file_read(self):
        """`> out.txt` makes the command write-shaped, but CLAUDE.md is still
        only being read. Flagging every path in any write-shaped command would
        make the advisory fire on searches."""
        assert not fired(bash(f"grep TODO {OTHER}/CLAUDE.md > out.txt"))

    @pytest.mark.parametrize(
        "command",
        [
            f"echo hi > {OTHER}/notes.md",
            f"sed -i '' 's/a/b/' {OTHER}/src/main.py",
            f"echo hi > {MASTER}/AGENTS.md",
            f"sed -i '' 's/a/b/' {MASTER}/skills/quantikz/SKILL.md",
        ],
    )
    def test_uninteresting_or_master_repo_targets_are_silent(self, command: str):
        assert not fired(bash(command)), command

    def test_an_unparsable_command_is_silent(self):
        assert not fired(bash("echo 'oops > x/CLAUDE.md"))

    def test_no_part_of_the_command_reaches_the_output(self):
        """The command is the one field here that can carry text the session
        did not author -- a filename pasted from another tool's output, say --
        so quoting any of it back would be the untrusted-content-into-context
        path principle 5 exists to forbid. The message is fixed prose.
        """
        marker = "ZZUNIQUEZZ"
        out = run_hook(bash(f"echo hi > {OTHER}/{marker}/CLAUDE.md"))
        assert out
        assert marker not in out
        assert OTHER not in out


class TestRegistration:
    """A Bash branch that nothing routes Bash events to is dead code.

    Asserted through register_hooks' own parser rather than by matching the
    marker text, so this checks the registration the harness would receive.
    One marker with an alternation rather than two markers: apply() finds an
    existing entry by filename alone, so two markers for one file under one
    event fight over a single entry and `--check` never comes back clean.
    """

    def test_the_hook_is_registered_for_bash_as_well_as_write_and_edit(self):
        import register_hooks

        declared = register_hooks.declared_hooks()
        matchers = [m for name, event, m in declared if name == HOOK.name]
        assert len(matchers) == 1, matchers
        assert set(matchers[0].split("|")) == {"Write", "Edit", "Bash"}

    def test_registration_is_idempotent(self):
        import register_hooks

        settings: dict = {}
        register_hooks.apply(settings, register_hooks.declared_hooks())
        assert register_hooks.apply(settings, register_hooks.declared_hooks()) == []


def registered_argv(host, filename, monkeypatch):
    if host == "claude":
        import register_hooks

        monkeypatch.setattr(register_hooks, "INTERPRETER", sys.executable)
        command, args = register_hooks.command_for(filename)
        return [command, *args]
    import register_codex_hooks

    platform = register_codex_hooks.platform_paths
    monkeypatch.setattr(platform, "posix_interpreter", lambda _: sys.executable)
    monkeypatch.setattr(platform, "windows_interpreter", lambda _: sys.executable)
    unix, windows = register_codex_hooks.command_for(HOOK.parent.parent, filename, ())
    return windows if sys.platform == "win32" else shlex.split(unix)


def run_registered(argv, command, event, cwd):
    payload = bash(command, cwd=OTHER)
    payload.update(hook_event_name=event, tool_name="Bash")
    result = subprocess.run(
        argv,
        input=json.dumps(payload),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    assert not result.stderr
    return result.stdout


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize(
    ("filename", "event", "target", "message"),
    [
        ("promotion-check.py", "PostToolUse", "CLAUDE.md", "master AGENTS.md"),
        ("prose-writing.py", "PreToolUse", "chapter.tex", "writing-orchestration"),
    ],
)
def test_registered_command_loads_shared_parser(
    host, filename, event, target, message, tmp_path, monkeypatch
):
    argv = registered_argv(host, filename, monkeypatch)
    command = f"(true);(true)&&(printf hi)&> {target}"
    assert message in run_registered(argv, command, event, tmp_path)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_prose_writing_ignores_a_heredoc_body_after_compound_punctuation(
    host, tmp_path, monkeypatch
):
    """The body is data: only the redirect before the heredoc is a destination."""
    argv = registered_argv(host, "prose-writing.py", monkeypatch)
    decoy = "(true);(true)&&(cat)> out.bin <<EOF\nbody > chapter.tex\nEOF"
    real = "(true);(true)&&(cat)> chapter.tex <<EOF\nbody\nEOF"
    assert run_registered(argv, decoy, "PreToolUse", tmp_path) == ""
    assert "writing-orchestration" in run_registered(argv, real, "PreToolUse", tmp_path)
