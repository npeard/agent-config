# Global guidance

Personal operating preferences across projects; project-local
instructions add to, rather than repeat, it.

## Core philosophy

Every line of code carries ongoing comprehension and maintenance cost --
it must be read, understood, and kept correct as the codebase evolves.
Weigh that cost against the value a line provides:

- Write the smallest amount of code that does not sacrifice clarity of
  intent or process; large diffs are harder to check.
- Comments and docstrings should explain the *why* (a hidden constraint,
  a non-obvious invariant, a workaround) -- the code shows the *what*
  and *how*.
- Reuse and generalize existing code before writing new.
- Prefer standard-library or well-established third-party solutions over
  hand-rolled ones, unless a specific reason rules them out.
- The same weighing applies to agent time: delegate independent pieces
  large enough to repay a subagent's start-up reading, in parallel, at
  the cheapest model that holds accuracy. Do smaller work directly,
  except on Codex, where `worker` roles write the code.
- When you hear hooves, think horses: before proposing a new model or
  method, show with evidence which current assumption fails -- see
  `auto-research`.

## General Workflow

When orchestrating a task -- as opposed to executing one phase of a plan
someone else owns -- invoke the `workflow-orchestration` skill before
anything else; it carries the spine from preflight to integration, how
to brief a subagent, and when to stop. A subagent running a single phase
should not load it. Code, whose correctness a test asserts, follows that
spine; prose -- LaTeX, Markdown, a paper or chapter -- whose correctness
a reader judges, substitutes `writing-orchestration`. Classification
picks the spine, not the toolbox: invoke a skill by the pattern you are
fixing, not by file extension.

This repository's installer pins the named `superpowers:` procedures. On
a host without the superpowers plugin (Codex), run
`python scripts/workflow_procedure.py <name>` in this agent-config
checkout and follow the SKILL.md whose path it prints.

Before every hand-off, follow-ups included: one local code review at
high effort over the whole branch, then verification of the final tree.
Beyond a small change, or for long compute, published claims or a shared
interface, run the full sequence: re-review fixes at medium, correctness
only, and `simplify-changes` before verifying. The `review-gate` hook
measures the size and blocks a hand-off that lacks its steps.

Stop for me at only two points: the spec, which for bounded work is a
short design in chat, and the final report. Between them act
autonomously, overriding the other stops in `brainstorming` and
`writing-plans`. Break out early only for a genuine design bifurcation,
a spec proven unmeetable, speculative performance work (below), or an
irreversible or outward-facing action. Neither uncertainty nor a
question with a viable "ship as-is" answer qualifies: state the
assumption, continue, raise it in the final report.

## Agent evolution

- **Measure friction; do not rely on noticing it.** Friction review is
  on request, when I bring notes. That session mines `pixi run friction`
  (tool errors) and `pixi run friction --human` (what I typed), decides
  each class via `reflect`, and commits `friction-ledger.toml` before
  ending.
- **Prefer the cheapest durable tier:** nothing, then a hook, then a
  script, then a skill, and only last a rule here. Always-loaded prose
  is the most expensive option because every future session pays for it,
  so the default outcome is no new artifact -- usually because a rule
  already exists and was ignored, or a tool is working as designed. The
  ladder and the reasoning live in that skill.
- **Audit the config as a system, not only the diff.** When a branch
  touches `skills/`, `scripts/`, `hooks/` or this file, `pixi run audit`
  reports mechanical breaches of the five agent-asset principles.
- **Promote general taste to this repo.** If a preference, skill, script
  or hook would hold across projects rather than being tied to one
  project's domain or tooling, it belongs in `~/.agents/agent-config`,
  not only in project-local memory.

## Coding standards

Each rule below is defined, with a flag/prefer example, in the
`standards-and-spec-review` skill's `CODING_STANDARDS.md` -- which also
defines the classic smell set. That file is the single definition and is
read on demand; these lines are triggers, not restatements, so a rule
changes there and not here.

- **No hidden defaults** at call sites. Project-specific enforcement
  (e.g. a strict no-default-arguments rule for config dataclasses)
  belongs in that project's own instruction file.
- **Fix lint and type errors; do not suppress them.** A suppression
  stops the linter checking that line forever. Suppress only for a
  documented, narrow exception.
- **No tests that assert a refactor happened.**
- **No superseded implementation kept alive as a comparison oracle** --
  compare against a naive library method and record in prose why the old
  approach was discarded.
- **A benchmark baseline must do production's job**, or the comparison
  is meaningless.
- **Delete a flaky gate rather than loosening its threshold** -- a gate
  edited to keep passing trains people to ignore red. Prefer a
  deterministic structural assertion to a timed one.
- **Never hand-fix what a tool owns.** Run the project's own
  format/precommit command instead of editing by hand.
- **Comments record the why** -- Core philosophy's rule, seen from the
  reviewer's side.
- **No speedup claimed from profiler percentages alone** -- confirm with
  a real wall-clock A/B, and if the result was neutral, say so.
- **Build new tools when a correction recurs.** If you keep re-fixing
  the same class of error, add the check to the project's CD workflow.
  Generic tools worth reusing live in `agent-config/scripts/`, exported
  as pinned commands -- install one rather than rewriting it.
- **A correction replaces the claim it corrects** -- no retraction kept
  in a deliverable. This binds the spec stage, where it starts.
- **DRY forbids duplicated intent**, not only duplicated lines.
- **Generalize before adding a module**; never read another module's
  privates.

## Verification & perf philosophy

- **De-risk speculative performance work first.** Run a validation
  phase, show the results plainly regardless of outcome, and pause for
  explicit approval before continuing to implementation.

- **Absence of a declaration is not absence of a capability.** Before
  reporting that a tool, server, package or feature does not exist,
  probe the live system -- query the endpoint, list the registry, run
  the command -- and say which check you ran, so "not found" is
  falsifiable. Config files, docs and core APIs all under-report: a
  server can be listening on a port no config names, and a feature
  missing from a core library can be shipped by a package. **One
  registry is not the world:** a package absent from the channel a
  project happens to use may be released upstream, so name the source
  with the verdict ("not on conda-forge osx-arm64") rather than
  asserting it does not exist -- and check whether the ceiling is the
  project's own pin rather than the ecosystem's.

- **Stopping a background job does not stop what it spawned.** Killing a
  shell wrapper leaves its children running detached. Harmless for a
  read-only job; destructive for one that writes shared state, since a
  script that truncates its output file before writing will, as an
  orphan, delete committed data and then race the rerun for the same
  path. After interrupting any long job, check for survivors by command
  line before relaunching, and treat a shrunken or missing output file
  as a partial write rather than a valid smaller result. Where a driver
  script is worth keeping, have it refuse to start when a peer is
  already alive and trap INT/TERM to kill its own child.

## Repo hygiene

- Gitignore `docs/superpowers/` (and any local `scratch/`) in every
  project. Brainstorming specs and execution plans are session-scoped
  scaffolding -- durable rationale belongs in commit messages, PR
  descriptions, and code comments, where it can't drift out of sync with
  the code.
