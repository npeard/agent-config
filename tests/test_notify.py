"""Contract tests for hooks/notify.py.

The hook's whole observable effect is which command it spawns, so `spawn` is
the seam: every test here asserts on the argv list rather than on a sound
anyone can hear. Two of them run the file as a subprocess instead, because
"declines instead of tracebacking" is a property of the process, not of a
function.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "notify.py"


def load():
    """The hook as a module.

    Imported by path because hooks/ is not a package and the filename is not
    guaranteed to be an identifier -- its siblings are prose-writing.py and
    task-list.py.
    """
    spec = importlib.util.spec_from_file_location("notify_hook", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def notify():
    return load()


@pytest.fixture
def spawned(notify, monkeypatch):
    """Every argv the hook would have run, in order.

    The double returns True because the real `spawn` reports whether it
    started anything, and arm() takes its marker back when it did not. A
    stub that returned None would make every arming look like a failure.
    """
    calls: list[list[str]] = []

    def record(argv):
        calls.append(argv)
        return True

    monkeypatch.setattr(notify, "spawn", record)
    monkeypatch.delenv("CLAUDE_NOTIFY_OFF", raising=False)
    # The suite itself may run inside a headless session.
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    return calls


def feed(notify, monkeypatch, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    notify.main()


@pytest.mark.parametrize(
    ("entrypoint", "pings"),
    [("sdk-cli", False), ("cli", True), ("claude-vscode", True)],
)
def test_a_headless_session_does_not_ping(
    notify, monkeypatch, spawned, entrypoint, pings
):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    monkeypatch.setattr(notify, "banner_argv", lambda *_: ["banner"])
    feed(notify, monkeypatch, {"hook_event_name": "Stop"})
    assert bool(spawned) is pings


def test_codex_stop_payload_still_notifies(notify):
    """Codex's mapped Stop payload retains notify's existing disposition."""
    assert (
        notify.reason(
            {
                "cwd": "/w/thesis",
                "session_id": "codex-session",
                "hook_event_name": "Stop",
            }
        )
        == "review"
    )


def test_portability_docs_mark_agent_and_interaction_hooks_unsupported():
    """Codex must not be presented as supporting unmapped Claude-only policy."""
    portability = (HOOK.parent.parent / "docs" / "PORTABILITY.md").read_text()
    assert "agent-model" in portability
    assert "notification/question" in portability
    assert "unsupported" in portability.lower()


# The bare names sound_argv() is asked to resolve across this file: every
# SOUNDS value, plus the one an override test substitutes.
MAC_SOUND_NAMES = ("Hero", "Glass", "Funk", "Tink")


def mac_sounds_present(notify, monkeypatch, tmp_path):
    """Make every bare macOS sound name resolve, without a real Mac.

    The darwin branch of sound_argv() checks Path.is_file() against
    MAC_SOUND_DIR, a fixed macOS path (/System/Library/Sounds) that exists
    only on an actual Mac.

    Real files under a redirected MAC_SOUND_DIR, not a patched Path.is_file:
    patching the method made *every* is_file() in the process return True, so
    the end-to-end cases below -- which check real files on disk -- were
    unconditionally satisfied and a regression in them could not fail.
    Every assertion here reads the resolved path back off notify.MAC_SOUND_DIR
    or matches the bare filename, so redirecting the constant leaves them
    intact.
    """
    sounds = tmp_path / "Sounds"
    sounds.mkdir(exist_ok=True)
    for name in MAC_SOUND_NAMES:
        (sounds / f"{name}.aiff").write_bytes(b"")
    monkeypatch.setattr(notify, "MAC_SOUND_DIR", sounds)


class TestReason:
    @pytest.mark.parametrize(
        "payload",
        [
            {"hook_event_name": "Stop"},
            {"hook_event_name": "Stop", "background_tasks": []},
        ],
        ids=["field-absent", "field-empty"],
    )
    def test_stop_with_nothing_in_flight_is_the_turn_finishing(self, notify, payload):
        """Absent and empty have to behave alike. The field is optional in
        the host's schema, so reading a missing key as "something is running"
        would mute every turn on a host that omits it."""
        assert notify.reason(payload) == "review"

    @pytest.mark.parametrize(
        "task",
        [
            {"id": "a1", "type": "subagent", "status": "running", "description": "x"},
            {"id": "b1", "type": "shell", "status": "running", "command": "sleep 45"},
            {"id": "c1", "type": "workflow", "status": "pending", "description": "x"},
        ],
    )
    def test_work_still_in_flight_stays_silent(self, notify, task):
        """Stop fires every time the main loop yields, including when it
        yields to wait on a subagent it will be woken up for. Announcing
        those is the noise this gate exists to remove."""
        payload = {"hook_event_name": "Stop", "background_tasks": [task]}
        assert notify.reason(payload) is None

    def test_a_continued_stop_is_not_announced_twice(self, notify):
        """stop_hook_active means some Stop hook fed the model more work, so
        the turn this fires for was already announced on the first pass."""
        payload = {"hook_event_name": "Stop", "stop_hook_active": True}
        assert notify.reason(payload) is None

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            ("Fixed.\n\nShall I merge it?", "question"),
            ("Fixed.\n\n**Shall I merge it?**\n", "question"),
            ("Which one?\n\n- A: merge\n- B: hold", "question"),
            ("Which one?\n\n1. merge\n2. hold\n\nI would merge.", "question"),
            ("Before I merge:\n\n1. Keep the flag?\n2. Rename it?", "question"),
            ("**Why did it fail?**\n\nThe path was stale.", "review"),
            ("Why did it fail? A stale path.", "review"),
            ("Fixed.", "review"),
            (None, "review"),
        ],
    )
    def test_a_reply_that_closes_on_a_question(self, notify, message, expected):
        payload = {"hook_event_name": "Stop", "last_assistant_message": message}
        assert notify.reason(payload) == expected

    @pytest.mark.parametrize(
        ("typed_ago", "woken_ago", "expected"),
        [(5, None, "replied"), (600, None, "review"), (600, 5, "review")],
        ids=["quick", "long", "long-job-closed-by-a-wake-up"],
    )
    def test_a_quick_reply_is_told_from_work(
        self, notify, tmp_path, typed_ago, woken_ago, expected
    ):
        def entry(kind, ago):
            at = datetime.now(UTC) - timedelta(seconds=ago)
            return json.dumps({"origin": {"kind": kind}, "timestamp": at.isoformat()})

        lines = [entry("human", typed_ago)]
        if woken_ago is not None:
            lines.append(entry("task-notification", woken_ago))
        transcript = tmp_path / "t.jsonl"
        transcript.write_text("\n".join(lines))
        payload = {"hook_event_name": "Stop", "transcript_path": str(transcript)}
        assert notify.reason(payload) == expected

    def test_a_message_typed_mid_turn_counts_as_typing(self, notify, tmp_path):
        now = datetime.now(UTC)
        entries = [
            {
                "origin": {"kind": "human"},
                "timestamp": (now - timedelta(seconds=900)).isoformat(),
            },
            {
                "attachment": {"type": "queued_command", "origin": {"kind": "human"}},
                "timestamp": now.isoformat(),
            },
        ]
        transcript = tmp_path / "t.jsonl"
        transcript.write_text("\n".join(map(json.dumps, entries)))
        payload = {"hook_event_name": "Stop", "transcript_path": str(transcript)}
        assert notify.reason(payload) == "replied"

    def test_a_quick_reply_makes_no_sound(self, notify):
        assert notify.SOUNDS["replied"] == ""

    @pytest.mark.parametrize(
        ("notification_type", "expected"),
        [
            ("permission_prompt", "permission"),
        ],
    )
    def test_notifications_that_want_an_answer(
        self, notify, notification_type, expected
    ):
        payload = {
            "hook_event_name": "Notification",
            "notification_type": notification_type,
        }
        assert notify.reason(payload) == expected

    @pytest.mark.parametrize(
        "notification_type", ["worker_permission_prompt", "agent_needs_input"]
    )
    def test_subagent_notifications_are_silent(self, notify, notification_type):
        """Only the orchestrating agent pings; these come from subagents."""
        payload = {
            "hook_event_name": "Notification",
            "notification_type": notification_type,
        }
        assert notify.reason(payload) is None

    @pytest.mark.parametrize(
        "payload",
        [
            {"hook_event_name": "Stop"},
            {
                "hook_event_name": "Notification",
                "notification_type": "permission_prompt",
            },
            {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"},
        ],
        ids=["stop", "notification", "question"],
    )
    def test_an_event_inside_a_subagent_is_silent(self, notify, payload):
        """Claude Code adds agent_id to hook input fired inside a subagent."""
        assert notify.reason({**payload, "agent_id": "a1"}) is None

    @pytest.mark.parametrize(
        "notification_type",
        [
            "idle_prompt",
            "auth_success",
            "quota_auto_resume_fired",
            "computer_use_enter",
            "unheard_of",
        ],
    )
    def test_housekeeping_notifications_are_silent(self, notify, notification_type):
        """The event carries progress and status types too. Pinging on those
        is what teaches someone to ignore the ping. `idle_prompt` is here
        rather than in SOUNDS because a prompt sitting open is not news: the
        turn it belongs to was already announced when it ended."""
        payload = {
            "hook_event_name": "Notification",
            "notification_type": notification_type,
        }
        assert notify.reason(payload) is None

    def test_askuserquestion_is_a_question(self, notify):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}
        assert notify.reason(payload) == "question"

    def test_another_pretooluse_is_silent(self, notify):
        """The settings.json matcher already narrows this, but a hook that
        needs a file it cannot read to be correct misfires the day that file
        is edited by hand."""
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Write"}
        assert notify.reason(payload) is None

    def test_an_unknown_event_is_silent(self, notify):
        assert notify.reason({"hook_event_name": "SessionStart"}) is None


class TestPathClassification:
    @pytest.mark.parametrize(
        "name", ["/System/Library/Sounds/Hero.aiff", "relative/unix.wav"]
    )
    def test_a_path_shaped_string_is_a_path(self, notify, name):
        assert notify.looks_like_a_path(name) is True

    @pytest.mark.parametrize("name", ["Hero", "Tink", "Glass", ""])
    def test_a_bare_name_is_never_a_path(self, notify, name):
        assert notify.looks_like_a_path(name) is False


class TestSoundResolution:
    def test_a_bare_name_resolves_against_the_system_sounds(
        self, notify, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_sounds_present(notify, monkeypatch, tmp_path)
        argv = notify.sound_argv("Hero")
        assert argv[0] == "afplay"
        assert argv[-1] == str(notify.MAC_SOUND_DIR / "Hero.aiff")

    def test_a_path_is_used_as_given(self, notify, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        assert notify.sound_argv("/tmp/custom.wav")[-1] == "/tmp/custom.wav"

    def test_an_unresolvable_name_plays_nothing(self, notify, monkeypatch):
        """Rather than handing afplay a path that does not exist, which fails
        into stderr nobody reads and looks exactly like silence."""
        monkeypatch.setattr(sys, "platform", "darwin")
        assert notify.sound_argv("NotAMacSound") is None

    def test_an_empty_sound_plays_nothing(self, notify):
        assert notify.sound_argv("") is None

    def test_a_bare_name_off_macos_plays_nothing(self, notify, monkeypatch):
        """No other platform has a named system sound set to resolve against."""
        monkeypatch.setattr(sys, "platform", "linux")
        assert notify.sound_argv("Hero") is None

    def test_the_volume_is_passed_to_the_player(self, notify, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_sounds_present(notify, monkeypatch, tmp_path)
        monkeypatch.setattr(notify, "VOLUME", 0.25)
        assert "0.25" in notify.sound_argv("Hero")


class TestBanner:
    def test_applescript_quotes_are_escaped(self, notify, monkeypatch):
        r"""An unescaped " ends the AppleScript literal and the notification
        silently never appears."""
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(notify, "TERMINAL_NOTIFIER", ())
        script = notify.banner_argv("t", 'say "hi" \\ bye')[-1]
        assert r'"say \"hi\" \\ bye"' in script

    def test_the_title_is_the_project_directory(self, notify):
        assert notify.project({"cwd": "/Users/x/Projects/thesis"}) == "thesis"

    def test_a_missing_cwd_still_has_a_title(self, notify):
        assert notify.project({}) == "Claude Code"


class TestEndToEnd:
    def test_stop_plays_the_review_sound_and_names_the_project(
        self,
        notify,
        monkeypatch,
        spawned,
        tmp_path,
    ):
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_sounds_present(notify, monkeypatch, tmp_path)
        feed(notify, monkeypatch, {"hook_event_name": "Stop", "cwd": "/w/thesis"})
        assert any("Hero.aiff" in arg for argv in spawned for arg in argv)
        assert any("thesis" in arg for argv in spawned for arg in argv)

    def test_the_notification_message_is_preferred_over_ours(
        self, notify, monkeypatch, spawned
    ):
        """The host says which tool wants permission; nothing written in this
        repo can be more specific than that."""
        monkeypatch.setattr(sys, "platform", "darwin")
        feed(
            notify,
            monkeypatch,
            {
                "hook_event_name": "Notification",
                "notification_type": "permission_prompt",
                "message": "Claude needs your permission to use Bash",
                "cwd": "/w/thesis",
            },
        )
        assert any("use Bash" in arg for argv in spawned for arg in argv)

    def test_a_silenced_reason_still_shows_its_banner(
        self, notify, monkeypatch, spawned
    ):
        """An empty sound must mute the sound only. A reason silenced down to
        no sound *and* no banner would make the knob indistinguishable from
        deleting the reason."""
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("CLAUDE_NOTIFY_SOUND_REVIEW", "")
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert not any("afplay" in argv[0] for argv in spawned)
        assert spawned

    def test_a_parked_turn_neither_sounds_nor_banners(
        self, notify, monkeypatch, spawned, tmp_path
    ):
        """Not merely silent: no banner either, and nothing spawned at all. A
        banner per subagent round-trip is the same nag by a quieter route."""
        monkeypatch.setattr(sys, "platform", "darwin")
        feed(
            notify,
            monkeypatch,
            {
                "hook_event_name": "Stop",
                "cwd": "/w/thesis",
                "background_tasks": [
                    {"id": "a1", "type": "subagent", "status": "running"}
                ],
            },
        )
        assert spawned == []

    def test_banner_off_leaves_only_the_sound(
        self, notify, monkeypatch, spawned, tmp_path
    ):
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_sounds_present(notify, monkeypatch, tmp_path)
        monkeypatch.setattr(notify, "BANNER", False)
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert [argv[0] for argv in spawned] == ["afplay"]

    def test_an_environment_override_wins(self, notify, monkeypatch, spawned, tmp_path):
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_sounds_present(notify, monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_NOTIFY_SOUND_REVIEW", "Tink")
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert any("Tink.aiff" in arg for argv in spawned for arg in argv)

    def test_off_mutes_everything(self, notify, monkeypatch, spawned):
        monkeypatch.setenv("CLAUDE_NOTIFY_OFF", "1")
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert spawned == []

    def test_off_is_presence_not_truth(self, notify, monkeypatch, spawned):
        """Documented as presence-based so that nothing has to agree on what
        "0" means; the test pins the documented behaviour."""
        monkeypatch.setenv("CLAUDE_NOTIFY_OFF", "0")
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert spawned == []

    def test_an_unset_off_does_not_mute(self, notify, monkeypatch, spawned):
        monkeypatch.setenv("CLAUDE_NOTIFY_OFF", "")
        monkeypatch.setattr(sys, "platform", "darwin")
        feed(notify, monkeypatch, {"hook_event_name": "Stop"})
        assert spawned


class TestProcessContract:
    """Run as the host runs it: a payload on stdin, nothing on stdout.

    A notifier has no reply to make, and a Stop hook that prints an
    unrecognized body is a hook that can interfere with the turn it is only
    supposed to announce.
    """

    def run(self, body: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=body,
            capture_output=True,
            text=True,
            check=False,
            env={"CLAUDE_NOTIFY_OFF": "1", "PATH": "/usr/bin:/bin"},
        )

    @pytest.mark.parametrize("body", ["", "{not json", "null", "[]", "42"])
    def test_a_surprising_payload_declines_instead_of_failing(self, body):
        result = self.run(body)
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""

    def test_a_real_payload_says_nothing(self):
        result = self.run(json.dumps({"hook_event_name": "Stop", "cwd": "/w/x"}))
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""


class TestRegistration:
    def test_it_declares_the_three_events_it_answers(self):
        """One file, three events. The marker parser collects every marker in
        the window, so this is also the regression test for that."""
        sys.path.insert(0, str(HOOK.parent.parent / "scripts"))
        import register_hooks

        declared = [
            (event, matcher)
            for name, event, matcher in register_hooks.declared_hooks()
            if name == "notify.py"
        ]
        assert declared == [
            ("Stop", None),
            ("Notification", None),
            ("PreToolUse", "AskUserQuestion"),
        ]
