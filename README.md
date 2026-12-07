# agent-config

Working habits, skills and guard-rail hooks for Claude Code and Codex,
tuned for research software: Python under Pixi, GPU and cluster jobs,
notebooks, and papers in LaTeX or Typst. Install it once and every
project on the machine shares it.

It lets you hand a coding agent a whole task -- from spec to merged
branch -- and be interrupted twice, while hooks block the habits that
waste the most time and money.

## Goals

- **Reuse good tools rather than rebuild them.** Where a maintained tool
  already does the job, this repo points to it. The workflow names the
  [superpowers](https://github.com/obra/superpowers) skills for
  brainstorming, planning and code review instead of carrying copies of
  its own; what lives here fills the gaps those tools leave.
- **Encode durable process, not implementation detail.** How to scope a
  task, when to stop and ask, what counts as evidence, how a reader
  judges a paper: these hold whichever model or tool carries them out.
  Advice about one tool's quirks goes stale as tools improve, so it is
  kept out of the always-loaded guidance.
- **Leave mechanical checks to machines.** Anything a script can check
  -- formatting, a non-ASCII character, a subagent dispatched without a
  model, a stale installation -- is checked by a hook, a pre-commit gate
  or CI, not by an agent remembering to look. The agent's attention goes
  to what needs judgment: whether a design is right, whether a paragraph
  makes its claim.

## What you get

- **Hand off a whole task.** The agent follows one sequence --
  understand, specify, branch, implement with subagents, verify, review,
  integrate -- built on
  [superpowers](https://github.com/obra/superpowers). It stops for you
  at the finished spec and at the final report, and works on its own in
  between. Papers and thesis chapters run the same sequence, with a
  reader rather than a test as the judge.
- **Hooks for the expensive mistakes.** An instruction in a prompt can
  be ignored; a hook cannot. One refuses a subagent dispatch that names
  no model, so a delegated search never silently runs on the most
  expensive one. Two more stop a subagent from sleep-polling a long job
  and stop a session from resuming a subagent whose context is already
  huge. In the session that prompted them, sleep-polling caused 95% of
  the tokens written to the prompt cache, and one resume re-sent over
  700k tokens.
- **It measures itself.** `pixi run burn` reads session transcripts off
  disk and reports where the tokens and dollars went;
  `pixi run friction` finds failures that keep recurring. Neither spends
  any model context. The first cost report found that cache reads -- the
  conversation re-sent every turn -- were 61% of the main session's
  spend.
- **Writing help that checks as well as advises.** Skills cover
  scientific papers, talks and thesis chapters, equations, Typst, and
  removing AI-sounding prose. After each LaTeX or Typst edit a hook
  reports sentence length, forward references and inline equations long
  enough to need a display line, and another blocks plain-text math such
  as `3pi/2` in a figure label.
- **Know-how for research code.** Stopping and restarting long GPU jobs
  without orphaned processes or overwritten results, keeping a session
  to its share of the machine, and editing notebooks reliably -- the
  baseline that prompted that skill took 823 tool calls for one
  notebook.
- **You hear when it needs you.** A sound and a desktop notification
  when the work finishes or a tool needs permission, once per task
  rather than once per subagent, on macOS, Linux and Windows.
- **Checks for your other projects, with no install.** The commit-time
  checks this repo runs on itself -- non-ASCII characters, plain-text
  math, functions too thin to exist -- are published as pre-commit hooks
  any project can pin by version.

## Install

You need [Pixi](https://pixi.sh), [Git](https://git-scm.com), and
[Claude Code](https://claude.com/claude-code) or Codex. The installer
fetches the workflow procedures from obra/superpowers at one pinned
commit (`SUPERPOWERS_REV` in `scripts/installation_contract.py`) into
`~/.agents/agent-config-dependencies/`, verifies it, and links each
skill as `agent-config-superpowers-<name>` for both hosts. No
marketplace plugin is needed; an installed Claude plugin is left alone.
Resolve a procedure name to its pinned file with
`scripts/workflow_procedure.py superpowers:<name>`.

Local review needs no plugin: Claude Code's bundled `/code-review`, or
on Codex `review-gate-record review`, which runs `codex review` at the
reviewer role's tier. `codex review` ignores untracked files, so
`review` refuses while any exist; `git add -N` them first.

Then clone the repo and run the installer. macOS and Linux:

```
git clone https://github.com/npeard/agent-config.git
agent-config/install.sh
```

Windows (PowerShell, no administrator rights needed):

```
git clone https://github.com/npeard/agent-config.git
agent-config\install.ps1
```

To update, `git pull` and run the installer again. `pixi run preflight`
reports a missing or stale pinned workflow checkout and names the
repair. A repeat install reuses a verified checkout, so it works
offline.

### Run a tagged release

A machine you rely on should run a release, not a working branch. Keep a
dedicated ordinary clone (not a worktree) for it, checked out at a tag,
and do your own edits elsewhere: the installed hooks, skills and
`~/.claude/CLAUDE.md` point into this clone, so whatever it has checked
out is what every session runs. On Windows use `install.ps1` with the
same arguments.

```
git clone https://github.com/npeard/agent-config.git agent-config-release
cd agent-config-release
git checkout --detach vX.Y.Z
./install.sh
```

Before tagging, run `pixi run client-smoke` on a machine logged in to
Claude Code and Codex: it checks that the real CLIs still fire the hooks
and find the skills. A session is killed with its descendants on
`--timeout` or when the wait is interrupted (terminal Ctrl-C also
reaches it directly, sharing the terminal's process group). A SIGTERM to
the script alone, an interruption during cleanup, a child reparented
before cleanup snapshots the tree, or a helper left running after a
normal exit can outlive the run unbounded (Claude's spend cap covers
Claude only; Codex has none). Manual tool; accepted.

**Upgrade** by selecting the newer tag and installing again. Native
skill links and hook registrations converge to that release, and your
own skills, roles and hooks are left in place.

```
git fetch --tags
git checkout --detach vNEW
./install.sh
```

**Roll back** in two steps, and in this order. The newer installer first
removes the pinned workflow links only it knows about
(`agent-config-superpowers-<name>` links into the dependency store;
other links with that prefix are kept). Then the older release's
installer converges native skill links and hook registrations back to
its own set. Skipping the first step leaves the newer release's workflow
links behind, because the older installer cannot tell them from yours.
`--remove-workflow` needs no network.

```
./install.sh --remove-workflow    # still on vNEW
git checkout --detach vOLD
./install.sh
```

**If installing the newer tag fails** to fetch its pinned dependency,
the installer stops before changing guidance, skills or hooks, so the
previous release's registrations stay active. They now run the newer
tag's files, because the clone has already moved. Either rerun
`./install.sh` once the network is back, or restore the previous release
with the rollback steps above.

Each install or transition leaves timestamped `.bak` copies of the
generated `~/.codex/AGENTS.md` and `~/.claude/settings.json` (v0.1.12
does too); they are safe to delete.

On a new machine, also:

- **Run `pre-commit install` in every clone**, this one included
  (`pixi run -e dev pre-commit install`). Git hooks are not cloned, so
  the gates stay off until you do; preflight reports a clone that lacks
  them.
- **On macOS, put `code` on PATH** with VS Code's "Shell Command:
  Install 'code' command in PATH". The extension check finds the CLI
  inside the app bundle without it, but your shell does not.
- **Codex hooks need trusting once in Codex's `/hooks`.** Preflight
  cannot see that trust, so it keeps warning until Codex is installed
  and you have done it.

### What the installer changes

Read this before installing over an existing setup:

- `~/.claude/CLAUDE.md` becomes a one-line import of this repo's
  `AGENTS.md`, and `~/.codex/AGENTS.md` a generated copy of it. Your own
  global instructions there are moved to `<file>.<timestamp>.bak` and no
  longer load, so fold what you want to keep into your fork's
  `AGENTS.md`.
- Each skill is linked into `~/.claude/skills/` and `~/.agents/skills/`.
  Skills already there are left alone.
- Hooks are added to `~/.claude/settings.json`, backed up first, and to
  `~/.codex/hooks.json`. Codex runs a hook only after you trust it
  through Codex `/hooks`.

To see the result without touching your real config:

```
pixi run -e dev python install.py --home /tmp/trial-home --skip-env
```

### Make it your own

This config encodes one person's preferences, so fork it rather than
installing it unchanged. The parts most likely to need editing:

- `AGENTS.md` -- the always-loaded guidance, including when the agent
  may stop and ask you.
- `vscode-extensions.toml` -- one machine's required and forbidden VS
  Code extensions, checked at every session start. Edit it or empty it.
- `hooks/agent-model.py` -- the hook that makes every subagent dispatch
  name a model.
- `hooks/notify.py` -- the sounds. `CLAUDE_NOTIFY_OFF=1` mutes it.

## Use the gates in another project

A gate is a check that fails a commit. These need neither the installer
above nor Pixi: pre-commit fetches them itself. Pin a release tag rather
than copying a script, since a copy stops getting fixes; nothing changes
in a project until you move its tag.

Add this repo to the project's `.pre-commit-config.yaml`, listing any of
the hooks in the table below, then run `pre-commit install` once:

```yaml
repos:
  - repo: https://github.com/npeard/agent-config
    rev: v0.1.0
    hooks:
      - id: check-ascii
      - id: plain-math
        files: '(\.typ|(?<!\.code)\.tex|/(figures|plots?)/[^/]*\.py)$'
```

| Hook               | Fails on                                                                 |
| ------------------ | ------------------------------------------------------------------------ |
| `check-ascii`      | Any non-ASCII character in Python or Markdown                            |
| `plain-math`       | Plain-text math (`alpha`, `x^2`) in plot labels and documents            |
| `trivial-wrappers` | Python files dense with one-line functions and thin classes              |
| `forward-refs`     | A LaTeX or Typst document citing a label before the label appears        |
| `report-check`     | A report whose figure list disagrees with its document or figure scripts |

Narrow a hook with `files:` or `exclude:` in the project's own config.

For the commands you run yourself, add a Pixi git dependency on the same
tag. In `pyproject.toml` (in a `pixi.toml`, the table is
`[pypi-dependencies]`):

```toml
[tool.pixi.pypi-dependencies]
agent-config = { git = "https://github.com/npeard/agent-config", tag = "v0.1.0" }
```

That installs the five gates above as commands, plus

- `preflight` -- checks the project is fit to start work in: pre-commit
  installed, tests green, default branch, clean tree, and whether a
  newer agent-config release than the pinned tag exists (cached for 24
  h).
- `new-report REPORT_DIR --shared SHARED_DIR --title TITLE --author AUTHOR`
  -- scaffolds a report whose figures are built from saved results.
- `jupyter-mcp --port PORT --token TOKEN --timeout SECONDS --root DIR`
  -- starts JupyterLab and prints the `claude mcp add` command that
  connects Claude Code to it.
- `review-gate-record [-C DIR] [--from STATE] KIND` -- records a
  completed local review, simplification, verification or hand-off
  against the tree state it covered, for the review-gate hook on either
  host; `review` runs Codex's local review at the tier in the installed
  `$CODEX_HOME/agents/reviewer.toml` (generated from the repo's
  `codex/agents/reviewer.toml`) and records it. `code-review`,
  `simplify` and `verify` records require `--from` the state the step
  saw (`review-gate-record snapshot`). Outside a project that pins
  agent-config, run it as
  `pixi run --manifest-path ~/.agents/agent-config/pixi.toml review-gate-record -C "$PWD" ...`.

Every command takes `--help`. Its name and options are the compatibility
promise; anything else in `scripts/` may change between versions. To
upgrade, run
`pre-commit autoupdate --repo https://github.com/npeard/agent-config`
and set the Pixi `tag` to match.

To move a project off copied scripts: delete the copies, replace the
local hooks that ran them with the hooks above (keeping their `files:`),
point Pixi tasks at the commands, and run `pre-commit run --all-files`.
Expect new findings the first time, since the current tools check more
than old copies did.

## Contributing

```
pixi install -e dev
pixi run -e dev pre-commit install
pixi run all          # format, lint, spelling, audit, tests and more
```

`pixi task list` shows the rest. Two rules shape most changes here.
Prefer the cheapest tool that fixes a problem -- nothing, then a hook,
then a script, then a skill, and a rule in `AGENTS.md` last, because
every session pays to read that file. And a change to a skill, hook or
script is checked as part of the whole set: `pixi run audit` reports
breaches of the five principles in
`skills/config-audit/AGENT_ASSET_PRINCIPLES.md`.

[docs/LAYOUT.md](docs/LAYOUT.md) covers how the installer works and
lists every file with the reason it exists.
[docs/PORTABILITY.md](docs/PORTABILITY.md) separates the portable core
from the Claude Code and Codex adapters.

To release, set `version` in `pyproject.toml`, merge to `main`, tag that
commit `vX.Y.Z` to match, and push the tag. CI publishes the GitHub
Release only once the tagged commit is on `main` and its test jobs on
all three platforms and the Linux quality job have passed; rerunning a
release that already published is harmless. Never move a tag once
pushed: projects pin it.

## License

MIT; see `LICENSE`. `skills/humanizer/` is adapted from
[blader/humanizer](https://github.com/blader/humanizer) and carries its
own MIT notice in `skills/humanizer/LICENSE`.
