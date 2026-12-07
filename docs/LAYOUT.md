# How agent-config is built

The [README](../README.md) says what this repo is for and how to install
it. This file is for contributors: how the installer works, the
environment rules every command runs under, and an index of every file
with the reason it exists.

## How the installer works

Both install scripts are thin shims over `install.py`; run that directly
with `pixi run -e dev python install.py` if you prefer. One command,
deliberately: the installer writes the Claude and Codex instruction
adapters, links skills for both hosts, materializes the dev environment,
and registers Claude Code and Codex lifecycle hooks *in that order*.
Registered hooks name the dev environment's python in their command, so
registering before the environment exists writes hooks that cannot
start. Configuration is not trust, so `pixi run preflight` reports
configured and trusted Codex hooks separately.

No elevation and no Developer Mode is required on Windows. Skills are
linked with directory junctions rather than symlinks, since a junction
needs no privilege (`os.symlink` fails there with `WinError 1314`
without one). `~/.claude/CLAUDE.md` is an `@import` stub pointing to
this repo's `AGENTS.md`, while `~/.codex/AGENTS.md` is a generated
snapshot of it; junctions cannot span to a file. Both are handled by
`scripts/platform_paths.py`, the one place each platform difference this
repo cares about is decided.

Re-running the installer is safe -- it replaces existing links, prunes
links to skills this repo no longer has, and backs up anything real it
would otherwise overwrite, file or directory alike
(`<path>.<timestamp>.bak`, dated so that a second run cannot destroy the
first run's backup).

## Environments and commands

This repo is Pixi-managed like the other projects it documents. Every
project carries its own environment with a current interpreter -- never
the system `python3`, which on macOS is still 3.9 and quietly pushes
scripts and hooks into contortions for a version nobody chose.
`pixi run preflight` fails rather than warns if it is running outside a
project-local environment, or below the floor the project declares. A
project with no `pixi.toml` gets a warning instead, since these scripts
run in repos that manage their environments some other way. An env
reached through a symlink counts as local, which is what a git worktree
sharing the parent checkout's `.pixi` has. Only a too-old interpreter
stops the remaining checks -- the alternative was preflight reporting
one failure and inspecting nothing.

`pixi run preflight` also confirms that both instruction adapters match
the canonical guidance and that skills are linked into both host
destinations. Re-run the installer after updating this repository if it
reports an adapter or link as stale.

It also reports dependency updates (`scripts/dep_updates.py`, cached per
project for 24 h; `--offline` reads the cache only), VS Code extension
drift against `vscode-extensions.toml`, and a branch whose upstream is a
branch of another name -- the precondition for a VS Code Sync pushing
onto a shared branch, which has happened.

Hooks in `~/.claude/settings.json` must therefore name this repo's
environment python explicitly, not `python3`. The installer writes that
for you, backing the file up first, so the interpreter cannot drift by
hand.

```
pixi install -e dev                 # one-time: materialize the dev env
pixi run -e dev pre-commit install  # one-time: wire up the git hook
pixi run preflight                  # Step 0 environment check
pixi run format                     # ruff (py) + mdformat (md), autofix
pixi run lint                       # ruff check
pixi run ascii                      # scripts/check_ascii.py
pixi run prose-metrics FILE        # paragraph/caption/section metrics for a .tex, .typ or .md
pixi run plain-math PATH...         # ASCII math stand-ins in prose and figure labels
pixi run spell                      # codespell
pixi run friction                   # recurring friction from transcripts
pixi run burn                       # where a session's tokens went
pixi run toolgaps                   # missing tooling + reusable assets
pixi run skills                     # validate portable Agent Skills metadata
pixi run suppressions               # every noqa must say why
pixi run thresholds                 # assertion bounds a diff loosened
pixi run audit                      # agent-asset principle breaches
                                    #   (--strict fails on warnings too)
pixi run test                       # pytest
pixi run -e report test             # pytest, plus the end-to-end report builds
pixi run precommit                  # pre-commit run --all-files
pixi run all                        # format, lint, ascii, spell,
                                    #   suppressions, thresholds,
                                    #   audit, test
```

## Codex session analytics

Codex capture is opt-in. Run `pixi run capture-codex -- <arguments>` to
execute `codex exec --json` with those arguments and save its JSONL
output under `~/.agents/analytics/codex-exec/v1/`. Analyze captured
command failures with `pixi run friction -- --source codex`. This
adapter captures only non-interactive `codex exec --json` runs and never
reads or consumes interactive Codex session state.

`pixi run burn -- --source codex` reads Codex's own session rollouts
under `~/.codex/sessions/` rather than the capture: per session tree,
the orchestrator's and subagents' input tokens, peak context, context
growth by kind of call, and spawns by role. It reports tokens only;
Codex usage carries no prices, so it never estimates a cost.

## Layout

- `AGENTS.md` -- the canonical global guidance. `~/.claude/CLAUDE.md` is
  a one-line `@` import stub targeting it, and `~/.codex/AGENTS.md` is a
  generated snapshot marked with its source. Neither adapter needs a
  file link or elevated privilege.
- `docs/PORTABILITY.md` -- the boundary between the portable core and
  host-specific adapters, including the support matrix and the
  conservative Agent Skills profile enforced by `pixi run skills`.
- `skills/<name>/` -- each linked to both `~/.claude/skills/<name>/` and
  `~/.agents/skills/<name>/`: a symlink on macOS/Linux, a directory
  junction (no elevation, no Developer Mode) on Windows. `preflight`
  reports a skill this repo carries that is not linked on either host,
  and a link left behind by one that was renamed or deleted -- machine
  state, like hook registration, and the same manual step nothing
  verified. The installer writes the missing links and prunes stale ones
  in both destinations.
- `skills/standards-and-spec-review/CODING_STANDARDS.md` -- the single
  definition of the house coding rules. The canonical `AGENTS.md` names
  them as triggers and points here; nothing restates them.
- `skills/simplify-changes/` -- the simplify step for both hosts: four
  independent quality reviews of one diff, reconciled and applied. It
  consumes the reviewed state that local review recorded.
- `skills/compute-job-safety/` -- interruption and restart safety for
  long-running GPU, cluster, batch, and simulation jobs. It keeps
  process identity, cleanup, and output protection mechanisms in each
  owning project rather than guessing at arbitrary running processes.
- `skills/notebooks/` -- which tool to reach for on a `.ipynb`, how to
  find the notebook MCP server that no config file lists, and why a
  measured result belongs in cell output rather than markdown prose. The
  baseline that motivated it cost 823 tool calls for one notebook.
- `skills/math/` -- what a computer can and cannot verify about an
  equation, the warrant each step needs, and deriving once -- deferred
  to an appendix or where the result is used -- rather than twice.
- `skills/typst/` -- the Typst traps that compile at exit 0 and render
  wrong: numbering patterns that break references, silent overflow,
  `vec` where an arrow was meant, subequations. Split loud failures
  (which the compiler already teaches) from silent ones (which need a
  rule), and states what to verify in the render rather than the exit
  code. Claims are marked verified-on-0.15.1 or reported.
- `skills/latex-toolchain/` -- setting up a LaTeX build: try tectonic
  before concluding a system TeX Live is needed (a CV repo kept one on a
  premise true only of texlive-core), and the pixi, LaTeX Workshop and
  latexindent quirks a fresh setup would otherwise re-learn.
- `skills/scientific-writing/` -- the craft skill section drafters and
  reviewers load for a paper, talk or thesis: a claim ledger before
  prose, one medium per piece of evidence, and changing a figure that
  does not show its claim rather than explaining it in prose. Exists
  because drafters had no craft guidance and recited figures; `genres/`
  holds what differs per reader.
- `install.py` -- creates/repairs both host adapters and skill links,
  then registers the current Claude Code and Codex lifecycle hooks; the
  actual installer behind both shims below.
- `install.sh` -- POSIX shim over `install.py`, for macOS and Linux.
- `install.ps1` -- PowerShell shim over `install.py`, for Windows.
- `scripts/platform_paths.py` -- where every platform difference the
  installer, hook registration, `preflight` and the audit care about is
  decided once: the pixi interpreter layout, what counts as a link,
  junction vs symlink, VS Code's per-OS user-settings directory, which
  checkout a worktree installs from, and how to ask whether a pid is
  alive without killing it on Windows. A library module, not a script.
  Hooks run standalone under whatever interpreter
  `~/.claude/settings.json` names, so only `hooks/environment-drift.py`
  uses it, loading it by absolute path from its own checkout.
- `scripts/vscode_extensions.py` + `vscode-extensions.toml` -- reports
  drift between this machine's installed VS Code extensions and the
  standard set the TOML file declares, each entry with a `reason` so a
  change to it is a decision rather than drift. Exists because an
  unwanted extension (`notebook-mcp-server`) reported writes that never
  reached disk and cost about 4 hours before anyone noticed (ledger:
  notebooks-skill-names-a-server-that-loses-writes), and because nothing
  stated which extensions a machine is expected to have at all. Reads
  the global disabled-extensions state from VS Code's own sqlite db,
  opened read-only (`mode=ro`) so a running VS Code is never contended
  with, and reports a locked or missing db as "enabled state unknown"
  rather than crashing -- a missing required extension is still reported
  in that state, and an installed forbidden one is still reported as
  active. Every external effect (`code --list-extensions`, the db, the
  IDE lock, process liveness) is an injected callable, so no test
  touches the real ones.
- `scripts/installation_contract.py` -- the shared canonical guidance,
  generated adapter formats and host destination tuples used by the
  installer and preflight. It is an import-only contract module, not a
  command.
- `scripts/workflow_procedure.py` -- prints the pinned file for a named
  workflow procedure, the same on Claude and Codex.
- `scripts/release_check.py` -- decides in CI whether a pushed `vX.Y.Z`
  tag may become a GitHub Release: version match, ancestry on `main`,
  and a successful latest attempt of every required check for the tagged
  commit. It reads the check runs from a file so tests can feed it fake
  API responses without publishing anything.
- `hooks/` -- invoked by `~/.claude/settings.json`. Each hook declares
  its own event in a marker comment near the top
  (`# claude-hook: PostToolUse Write|Edit`) and the installer registers
  them, so adding a hook needs no manual edit and cannot silently ship
  inert. A hook may carry several markers and answer several events. A
  test fails if a hook omits its marker; `preflight` reports when this
  machine's registrations are out of date, since that is machine state
  rather than repo state and no test can gate it.
- `scripts/register_codex_hooks.py` -- converges the six supported
  policy mappings in `~/.codex/hooks.json` while preserving foreign
  handlers. It configures hooks; review and trust them through Codex
  `/hooks` before they run.
- `scripts/client_smoke.py` -- the manual pre-release smoke check,
  `pixi run client-smoke`. Fake-binary tests cannot see a Claude Code or
  Codex update that changes hook payloads or hook firing, so this runs
  one short headless session per installed host in a throwaway repo with
  an unreviewed feature branch and reads the repo's opt-in
  `.git/agent-config-hook-trace` (`hook_lib.trace`) to confirm
  `task-list.py` ran and `review-gate.py` blocked at Stop, instead of
  trusting model wording. Its skills check only confirms each `SKILL.md`
  exists in the install directories, not that the host discovers them.
  It needs the user's logins and spends usage, so neither
  `pixi run test` nor CI runs it. A session is killed with its
  descendants on `--timeout` or when the wait is interrupted (terminal
  Ctrl-C also reaches it directly, sharing the terminal's process
  group). A SIGTERM to the script alone, an interruption during cleanup,
  a child reparented before cleanup snapshots the tree, or a helper left
  running after a normal exit can outlive the run unbounded (Claude's
  spend cap covers Claude only; Codex has none). Manual tool; accepted.
- `scripts/capture_codex_exec.py` -- opt-in capture of a
  `codex exec --json` run, as `pixi run capture-codex -- <args>`. It
  exists because the Claude readers below mine transcripts the harness
  writes on its own, and Codex leaves no equivalent on disk: without a
  capture step there is nothing for `friction.py` to read. It wraps only
  non-interactive `codex exec` and never touches interactive session
  state, and it stores each run under a versioned directory
  (`~/.agents/analytics/codex-exec/v1/`) whose version names the reader
  contract, so a format change is a new directory rather than a silently
  misparsed one.
- `scripts/burn.py` -- where a session's tokens actually went, as
  `pixi run burn`. The companion to `friction.py`, and the same shape:
  it reads the transcripts off disk, so observing costs no model
  context, and it always exits 0 because a report is not a gate. It
  exists because this repo measured everything except the bill --
  `friction.py` counts recurring *errors* and `audit_assets.py` bounds
  *static* always-loaded prose, and neither can see the dominant cost,
  which is dynamic: cache reads -- the conversation being re-sent every
  turn -- were 61% of orchestrator spend in the first month measured
  this way, and the mean cost of a turn rose 2.7x between a session's
  first decile and its last. It prices subagent transcripts too (they
  are nested under `<session>/subagents/`, and a top-level-only sweep
  made delegation look free -- they were 23% of spend). Two of its
  numbers are regression signals for changes already made:
  `dispatches_missing_model` should stay at 0 while
  `hooks/agent-model.py` is registered, and review rounds per session
  should fall from the 3-5 seen before step 6 was scoped to the fix
  diff. The `PRICING` table is the one thing that can go stale and still
  produce confident output, so the rates travel with every report. It
  reports the *shape* of read-only output as well as its share --
  median, p90, p99, the largest calls by name, and the fraction of read
  chars coming from results at or over `OVERSIZED_CHARS` -- because the
  share alone cannot say whether a check at the call site would pay for
  itself or just be friction, and that is the evidence a tier-1 decision
  needs. The first run's answer, recorded in the docstring, was that it
  would not: the largest reads wanted the file contents they fetched, so
  a check there redirects the cost instead of removing it.
- `scripts/dep_updates.py` -- dependency updates a pixi project could
  take, from both of its sources. `pixi upgrade --dry-run` owns the
  same-source half; this adds the cross-source half pixi does not look
  at, because an agent once said "no torch 2.14 anywhere" after querying
  only conda-forge while PyPI had it. Cached per project for 24 h, and
  `--ack` silences a declined version until a newer one appears.
- `friction-ledger.toml` -- decisions about recurring friction found by
  `pixi run friction`, each recording a `cause` as well as an `outcome`.
  A decided class is not re-proposed unless its count doubles, which is
  what makes the improvement loop converge rather than nag.
- Each context budget has two bands. Crossing the lower one prints a
  warning, exits 0, and asks the three questions the `reflect` skill
  owns -- is this duplicated prose or duplicated intent, does it add
  context or reinforce decaying behaviour or neither, does it belong in
  a lower tier. Crossing the upper one fails. Warnings are deliberately
  not ledgerable: an exception suppresses a finding until the asset
  changes, which is right for a decision made once and wrong for a
  question whose answer changes as the asset grows. `--strict` promotes
  warnings to failures, for an unsupervised run that has no human to
  ask.
- `audit-ledger.toml` -- accepted exceptions to the five agent-asset
  principles, keyed on asset, principle *and* `finding_id` (a hash of
  the finding's message). An exception holds while the same finding text
  recurs, however the asset is edited, and lapses when the message
  changes: an audit finding is a statement about what the check said, so
  editing unrelated lines of the asset no longer forces a re-grant.
  `pixi run audit --finding-id` prints the ids, so writing an entry
  never means opening the script.
- `skills/reflect/` -- diagnoses *why* a friction recurs before deciding
  what to change, and prefers a hook over a script over a skill over
  prose, because a hook does not gate on context.
- `skills/config-audit/` -- audits the assembled config against five
  agent-asset principles, which `AGENT_ASSET_PRINCIPLES.md` defines on
  demand in the same arrangement as `CODING_STANDARDS.md`. The boundary
  against `reflect` is one sentence: reflect asks why something went
  wrong, this asks whether the system as assembled is still worth what
  it costs, so it needs no incident to run. It consumes
  `pixi run audit --json` rather than re-reading every asset, and it is
  forbidden from proposing new skills -- `reflect` owns the tier ladder,
  and without that boundary an auditing skill becomes the skill factory
  reflect exists to prevent.
- `skills/auto-research/` -- the level above both orchestration skills
  for open-ended research questions: before a new model or method,
  evidence of which current assumption fails. It also has an `AGENTS.md`
  trigger line.
- `skills/writing-orchestration/` -- the prose counterpart to
  `workflow-orchestration`. The split is one sentence:
  `workflow-orchestration` owns deliverables whose correctness a test
  asserts, this one owns deliverables whose correctness a reader judges.
  It substitutes into the shared spine rather than restating it, so the
  two cannot drift, and it says explicitly that classification picks the
  spine and not the toolbox -- otherwise a bifurcation becomes two
  silos.
- `skills/humanizer/` -- removes AI writing patterns without changing
  what the text says. `patterns.md` holds the 35-pattern catalog and is
  read on demand, because the process is what gets internalized while
  the catalog is consulted while editing. That file is also the one
  place a `check-ascii: allow` marker is used: patterns 14, 18 and 19
  are about the shape of the characters themselves, so the examples have
  to contain them.
- `hooks/prose-writing.py` -- fires once per session per project when a
  prose file is about to be written, because the task rarely announces
  itself as writing ("tighten section 3") and the coding spine is what
  gets reached for otherwise.
- `hooks/hook_lib.py` -- not a hook: the module the hooks import for
  what they share (the docstring lists it).
- `hooks/prose-feedback.py` -- after every edit to a `.tex` or `.typ`
  file, reports forward references (blocking feedback) and
  sentence-length metrics against the session's first measurement, and
  advises on sections over the numbers-per-100-words rule
  (`scripts/prose_density.py`), because advice to keep sentences short
  loses to the habit of writing long ones and a number does not.
- `hooks/plain-math.py` -- after a Write or Edit of a `.typ`, `.tex` or
  matplotlib `.py` file, runs `scripts/plain_math.py` on it and blocks
  on ASCII math stand-ins (`3pi/2`, `phi`, `mean |<kappa_b>|`) on the
  lines the tool wrote; findings elsewhere in the file are counted, not
  listed. A label string compiles whether or not it is math, so nothing
  else reported these before a reader did. Claude Code only: Codex's
  apply_patch payload names no single file, so Codex projects use the
  pre-commit hook in the script's docstring instead.
- `hooks/spec-retraction-check.py` -- fires when a *spec* is written
  with retraction-shaped instructions in it ("claims to retract", "what
  the earlier draft claimed"). `AGENTS.md` and `writing-orchestration`
  already carry the rule that a correction replaces the claim it
  corrects, and it was still violated twice in one branch: the rule
  binds the spec stage, the spec is written by the orchestrator, and
  nothing reviewed it. Diff-versus-spec review structurally cannot catch
  this one, because the spec *is* the defect. Advisory, not blocking --
  a spec legitimately records past retractions as background, so the
  patterns are verb-shaped to tell that apart from an instruction.
- `hooks/promotion-check.py` -- fires when an `AGENTS.md`, `CLAUDE.md`,
  memory or skill file is written *outside* this repo, asking whether
  the preference is general enough to belong here instead. It resolves
  links before matching, because the installer links this repo into
  `~/.claude`, so editing the config through its installed path would
  otherwise look like editing a foreign project and the hook would tell
  you to promote a file you are already editing here.
- `hooks/task-list.py` -- injects the project's actual short-form task
  commands at session start. It replaced a rule that said "use the
  project's task commands" with the information that rule was a proxy
  for: the observed failure was not ignorance of the rule but not
  knowing that `pixi run format` existed and covered the work. It parses
  the manifest with a regex rather than `tomllib`, because the
  interpreter that runs a hook is named in `~/.claude/settings.json` --
  a file outside this repo's checks -- and a task list is worth having
  approximately when that file is stale.
- `hooks/environment-drift.py` -- puts preflight's dependency-updates
  and VS Code extension rows in front of every session, silent when
  there is nothing to report. It never waits on the network: it reads
  the dependency cache, and when that is stale starts
  `dep_updates.py --refresh` detached (pid-locked, so concurrent
  sessions do not duplicate it) and says the result arrives next
  session. Both halves were misses the user caught by hand: "no torch
  2.14 anywhere" after querying only conda-forge, and an unwanted
  notebook extension that lost writes.
- `skills/quantikz/` -- drawing and debugging quantum circuit diagrams
  in LaTeX. The one domain skill here rather than a workflow one, and
  the reason `.pre-commit-config.yaml` excludes its directory from
  `mdformat`: the reference material is full of bare backslashes, and
  the formatter turns `\gate` into `\\gate`.
- `hooks/agent-model.py` -- denies an `Agent` dispatch that omits
  `model` when the agent type is a catch-all (`general-purpose`,
  `claude`, or absent), because those inherit the session model and this
  config runs Opus. AGENTS.md already asks for the cheapest model that
  holds accuracy, but the harness default fights the rule: the only way
  to miss it is upward, and forgetting the field costs the most a
  dispatch can cost. It denies rather than advises because an advisory
  is a second request to behave and the first one was already being
  ignored; `opus` stays a valid answer, it just has to be typed. Named
  specialists and `fork` are left alone -- a specialist may pin its own
  model, and `fork` ignores the override.
- `hooks/spawn-agent-model.py` -- the Codex counterpart: denies a
  `spawn_agent` call that does not name a role (`agent_type`, not
  `default`) and `fork_turns`, or that sets a raw `model` without a
  stated reason. Codex's defaults are worse than Claude's. Omitting
  `fork_turns` forks the whole parent conversation into every child. One
  picdev session spent about 57M input tokens in 35 minutes that way,
  with every child on the parent's model.
- `codex/agents/*.toml` -- the Codex agent roles the hook requires. Each
  pins a model, an effort and short `developer_instructions`; its
  `description` is what Codex shows the orchestrator inside the
  `spawn_agent` tool. The installer writes them to `~/.codex/agents/`,
  where Codex discovers them, as generated copies headed with their
  source, and prunes copies whose source is gone.
- `hooks/agent-resume-size.py` -- denies a `SendMessage` that would
  resume a subagent whose context is over the hook's cap (the docstring
  has the cost, the cap and the silent cases).
- `hooks/poll-guard.py` -- denies a subagent's sleep-polling Bash or
  PowerShell call (the docstring has the measured case and the rules).
- `hooks/compute-guard.py` -- denies uncapped `pytest -n` (with the
  capped command to re-issue), asks before a benchmark on a loaded
  machine, and notes a test run over 120 s (the docstring has the
  measured case).
- `hooks/review-gate.py` -- blocks a main-session Stop on a branch ahead
  of the default until a local review, a simplification starting from
  the reviewed state and a verification of its result (narrative and
  results reviews for `.typ`/`.tex`) are logged since the last hand-off
  for the current tree (the docstring has the measured case).
- `hooks/notify.py` -- plays a sound and posts a desktop banner when the
  turn genuinely comes back to you: the work finished (`Stop`), a tool
  wants permission (`Notification`), or Claude is asking a question
  (`AskUserQuestion`). "Finished" is the load-bearing word. `Stop` also
  fires each time the main loop yields to wait on a background subagent,
  which in an orchestrated task is once per subagent round-trip; the
  hook tells the two apart by the `background_tasks` the host puts in
  the payload for exactly this purpose, and stays quiet while any are in
  flight. A prompt merely sitting idle is not announced at all, since
  the turn that left it open was announced when it ended. Only the
  orchestrating agent pings: a payload carrying `agent_id` (the host
  adds it inside a subagent) and the subagent notification types are
  silent, and there is one ping per turn, with no delayed follow-up.
  Sounds are a table at the top of the file, so they are
  version-controlled and a new machine sounds like this one;
  `CLAUDE_NOTIFY_OFF=1 claude` mutes a single session,
  `CLAUDE_NOTIFY_SOUND_DONE=Tink` overrides one reason.
  Terminal-agnostic because the sound comes from the OS rather than a
  BEL written to a tty, so a bare terminal, the VSCode integrated
  terminal and tmux all behave alike. It replaces the
  `singularityinc.claude-notifier` VSCode extension, which did the same
  job but kept its sounds in a machine-local file the installer knows
  nothing about -- so a new machine came up silent until someone
  remembered an extension. On macOS the banner is posted by
  `terminal-notifier` when it is installed and by `osascript` otherwise;
  the `osascript` path is attributed to Script Editor and is dropped
  silently if that app has no notification permission, so
  `brew install terminal-notifier` is the fix for a missing banner.
- `scripts/` -- generic CD tools (`check_ascii.py`, `preflight.py`,
  `friction.py`, `burn.py`, `toolgaps.py`, `validate_skills.py`,
  `suppressions.py`, `thresholds.py`, `prose_metrics.py`,
  `prose_density.py`, `jupyter_mcp.py`, which starts a detached
  JupyterLab so the notebooks skill's MCP server has something to talk
  to) meant to be reused rather than rewritten from scratch; the
  exported ones are installed, not copied (see the README's "Use the
  gates in another project"). Each runs standalone by file path, as host
  hooks load it; `preflight.py` skips its two link-related checks unless
  `platform_paths.py` is beside it, and says so rather than failing to
  start. Plus `register_hooks.py` and `audit_assets.py`, which are
  specific to this repo -- the first to its install, the second because
  it knows this layout rather than describing a capability every project
  has. `audit_assets.py` also owns the always-loaded context ceilings,
  which `tests/test_context_budget.py` imports rather than restating, so
  the gate and the report share one definition of each number.
  `check_ascii.py` lets a single file opt out with a reason-bearing
  `check-ascii: allow` marker in its first ten lines; a marker with no
  reason fails rather than skipping, so the exemption is documented
  rather than silent. `prose_metrics.py` reports paragraph, sentence,
  caption and section sizes for a LaTeX, Typst or Markdown file, so
  prose density is measured rather than judged by eye; it is a report,
  not a gate. `prose_density.py` reuses its parser to count numbers and
  code names in prose against those in tables, figures and captions, and
  gates on optional thresholds, so "prose carries claims, artifacts
  carry values" is checked rather than remembered. `value_owners.py`
  lists the `#val`/`\val` keys cited by more than one exhibit, so a
  value stated in two tables or captions is found rather than noticed;
  it is a report. `questions_lint.py` flags research questions in a
  `QUESTIONS.md` that need more than one sentence (several `?`, an
  `and`-joined second question, two framing sentences); it is a report.
  `surface_area.py` reports the modules, public symbols and import edges
  a branch added to a Python package, and flags new modules with one
  caller or a read of another module's privates, because a LOC diff does
  not show how many concepts a reader must now hold; it is also a
  report, and the one script that needs a third-party package (`grimp`).
  `trivial_wrappers.py` is the mechanical half of rule 13: it fails a
  file holding more than one one-line function with three or fewer call
  sites, or a class under eight code lines that is not a declaration
  (dataclass, enum, exception and the like), and reports small classes
  that override a base method; `--gate` makes it fail, and is the
  exported `trivial-wrappers` hook. `plain_math.py` flags ASCII
  stand-ins for math (`phi`, `3pi/2`, `|<x>|`, `J1`, `kappa_b`) in Typst
  and LaTeX prose and in the string literals a matplotlib script passes
  to a label, title, tick or legend call, outside `$...$`; a reasoned
  `math-ok` comment exempts a line, and its docstring is also the
  exported `plain-math` hook. `check_forward_refs.py` is the gate: it
  fails when a LaTeX or Typst document cites a label defined later in
  reading order (appendices and floats excepted), because a reader
  cannot yet follow a pointer to text they have not read.
- `scripts/new_report.py` + `scripts/report_plotting.py` -- the
  `new-report` scaffold for a report built from results, and the helpers
  its figure scripts import; see the module docstrings.
- `scripts/report_check.py` -- `report-check`, the scaffold's gate for
  the figure registry, the `#fig` calls and (with `--compile`) the Typst
  build; see its module docstring.
- `scripts/review_gate_record.py` -- `review-gate-record`, which logs
  each review step against the tree state it covered, from any project
  and either host, and runs Codex's local review at the tier in the
  installed `$CODEX_HOME/agents/reviewer.toml` (generated from
  `codex/agents/reviewer.toml`); the hook imports it so the log has one
  writer. `code-review` and `simplify` records require `--from`, and the
  command is on PATH only where a project pins agent-config.
- `scripts/gitutil.py` -- `git`, `default_branch` and
  `branch_changed_files`, the shared git calls for preflight, thresholds
  and the review gate (preflight inlines `git` as a fallback so it still
  runs alone); each returns None on failure rather than raising. The
  caller supplies the timeout.
- `.mdformat.toml` -- Markdown formatter settings. The plugin list is
  duplicated in `.pre-commit-config.yaml` because pre-commit builds the
  hook its own environment; both are required, and dropping either
  corrupts skill frontmatter or GFM tables.
- `docs/superpowers/` -- brainstorming specs and plans for this repo's
  own evolution (gitignored, local-only).
