---
name: workflow-orchestration
description: Use when orchestrating an engineering or research task end-to-end - carries the sequence from problem definition through spec, delegated implementation, review, and integration, and defines which approval gates apply. Invoke before brainstorming, not after. Not for a subagent executing or reviewing a single phase.
compatibility: Requires Superpowers, Git, subagents, and worktrees.
---

# Workflow Orchestration

<SUBAGENT-STOP>
If you were dispatched to execute one phase, or to review one phase, stop
here and do the task you were given. This file is the orchestrator's
contract -- delegation, gates, and the review loop -- and none of it applies
to executing a single phase. Reading it costs you context and changes
nothing about your job.
</SUBAGENT-STOP>

This skill carries the spine and the detail behind each step: which
skill to invoke and why that one, how to brief a subagent, and when to
stop. The master `AGENTS.md` keeps only the triggers and the two
approval points. Cases cited as "example N" live in `examples.md`. On a
host without the superpowers plugin, resolve each named `superpowers:`
procedure with `python scripts/workflow_procedure.py <name>` in the
agent-config checkout and follow the pinned file it prints.

## The spine

0. **Preflight.** `pixi run preflight` (or the project equivalent).
1. **Understand.** `superpowers:brainstorming`; fix a quantifiable
   success metric and surface gaps.
2. **Specify.** `superpowers:writing-plans`, with
   `superpowers:test-driven-development` fixing each phase's tests.
   *Approval point.*
3. **Isolate.** Commit pre-existing WIP, then a feature branch;
   `superpowers:using-git-worktrees` for parallel phases.
4. **Implement.** Delegate phases that repay a subagent's start-up;
   review each with a fresh cheap `standards-and-spec-review` in `phase`
   mode; commit as you go.
5. **Verify.** `superpowers:verification-before-completion`, and the
   compute gate before long jobs.
6. **Review.** Local code review at high effort, fixes, then verify
   again. Beyond a small change, also `standards-and-spec-review` in
   `branch` mode and `simplify-changes` before verifying. Never skipped.
7. **Integrate.** `superpowers:finishing-a-development-branch` after the
   final report. *Approval point.*

## Ceremony scales; the gates do not

Do not run all eight steps on every task; step 6 is never skipped.
Classify the work first; the classification decides the ceremony:

| Class         | Meaning                                                         | Sequence                                        |
| ------------- | --------------------------------------------------------------- | ----------------------------------------------- |
| Spike         | A feasibility question whose output is an answer, not kept code | State the probe, get a nod, investigate, report |
| Bounded       | A well-scoped change to a flow that already exists in the repo  | Short design in chat, nod, then steps 3-7       |
| Architectural | New subsystem, or a change to an interface others depend on     | All of 0-7                                      |

When torn between two classes, take the heavier one. Discovering hidden
complexity mid-task upgrades the class: stop, say so, re-classify.
Nothing downgrades mid-task.

## Gate policy

**Stop for the user at exactly two points:** the finished spec (step 2)
and the final report (step 7). For a Spike or Bounded task the nod in
the table above is the first of the two, not a third.

This deliberately **overrides** the other stops in `brainstorming` (pick
an approach, approve each part) and `writing-plans` (choose an execution
method), which exist for supervised use. Consolidate them into the step
2 gate.

Break out early only for:

- A **genuine design bifurcation** -- two defensible paths whose choice
  changes the deliverable, not merely a detail you could pick and note.
  A question whose "ship as-is" option is viable is not one: take it,
  note it, ask at step 7.
- A spec proven **unmeetable**. Report what was attempted and why.
- **Speculative performance work**, after its validation phase: show the
  results and wait for approval, as `AGENTS.md` asks.
- An **irreversible or outward-facing action**: pushing, opening a PR,
  posting anything, deleting data, touching a remote.

"I am uncertain" is not a gate. Do the parts that do not depend on the
uncertainty, then state the assumption you made and continue.

## Step detail

### 0. Preflight

`pixi run preflight` (or the project's equivalent). Add `--with-tests`
when starting fresh work; add `--check-updates` weekly rather than every
session, since it costs a network round trip per hook repo. If the
project has no such script, install agent-config's exported `preflight`.

### 1. Understand -- `superpowers:brainstorming`

Invoke it *before* exploring the codebase, not after: it governs how to
explore. Two obligations beyond the skill's own text:

- **Force a quantifiable success metric.** "Faster" and "cleaner" are
  not metrics. Push until there is a number and a baseline, or an
  explicit artifact ("a report answering X"). Do not proceed without
  one.
- **Hunt for gaps preemptively.** Assume the user knows the outcome they
  want and some obstacles, but not necessarily what the code already
  contains. Surface conceptual and implementation gaps now; a gap found
  during implementation is one the user could have triaged in a
  sentence.

### 2. Specify -- `superpowers:writing-plans`

The spec is a handoff artifact for subagents, so it is written for a
reader with no conversation context. Use
`superpowers:test-driven-development` to fix each phase's tests in the
spec, and see the master `AGENTS.md` on what not to test (no tests that
merely assert a refactor happened; no superseded implementation kept
alive as an oracle).

Specify *intent and interfaces*, not source code. A subagent that is
handed code transcribes it; one that is handed a clear contract and its
tests arrives at the implementation and catches spec errors on the way.
Give every correctness target a tolerance: an unbounded one ("no
orphaned processes") makes every edge "important". The spec ends with an
**Accepted limitations** section of fail-closed tolerances, grown in
review.

Specs stay gitignored under `docs/superpowers/`, so **hand subagents
absolute paths** -- a worktree does not contain the parent checkout's
untracked files, though it can read them by absolute path.

### 3. Isolate -- `superpowers:using-git-worktrees`

Commit any pre-existing WIP on the current branch before branching --
never carry it silently onto the new branch. Feature branch always.
Worktrees only when parallel phases would otherwise collide in the same
tree; a sequential plan does not need them.

### 4. Implement

Pick the mechanism deliberately:

| Skill                                     | Use when                                                       |
| ----------------------------------------- | -------------------------------------------------------------- |
| `superpowers:subagent-driven-development` | Executing a multi-phase plan in *this* session. The default.   |
| `superpowers:executing-plans`             | Implementing the plan yourself, with one review at the end.    |
| `superpowers:dispatching-parallel-agents` | Fanning out 2+ phases with no shared state or ordering.        |
| `superpowers:systematic-debugging`        | The moment anything breaks. Before proposing a fix, not after. |

**Every subagent brief contains:** the absolute path to the spec; which
phase it owns and which phases are already done; the project's task
commands; the *names* of any skills it should invoke; and these
instructions:

- Run the project's format/precommit itself before reporting. The
  orchestrator running the formatter is a smell -- a subagent stopped
  early.

- Launch a job that outlasts a few minutes detached and return; see
  `compute-job-safety`'s "Long jobs".

- Batch independent shell commands into one call; each costs over a
  second of harness overhead (example 4).

- Run the narrowest test target that covers the change; the full suite
  runs once, at step 5 (example 3).

- Report only what the orchestrator needs to act on; put detail in a
  file and give its path. A report sits in the orchestrator's context
  for every later turn.

**Delegate reading when it is a sweep.** Research, or a search across
many files, goes to a subagent that returns a summary; do not also
research the topic. Whatever the orchestrator reads is re-sent on every
later call (example 6). Read a few known files directly. When several
subagents need the same spec, plan or source file, write one digest to
`scratch/` and hand them its path rather than letting each re-read the
originals.

Name skills, never quote them -- reading one to brief someone else pays
for it twice. Name `standards-and-spec-review` and the mode; let the
reviewer load it.

**Review each phase before starting the next.** When a phase subagent
reports, the orchestrator dispatches a *separate* cheap reviewer running
`standards-and-spec-review` in `phase` mode over that phase's diff, and
its findings are fixed before moving on. Batched to the end, a phase 1
defect gets built on by phases 2 and 3.

| Reviewer              | Model                        | Context                              | Owns                                                                     |
| --------------------- | ---------------------------- | ------------------------------------ | ------------------------------------------------------------------------ |
| Per-phase             | Cheapest that holds accuracy | Fresh: phase diff + spec + standards | Standards conformance, spec fulfillment for that phase                   |
| Orchestrator (step 6) | Session model                | Whole branch                         | Architecture, cross-phase coherence, whether the spec was the right spec |

Two constraints that are the whole point of the split:

- **The reviewer is never the implementer.** A subagent reviewing its
  own output shares its assumptions, so it ratifies rather than finds.
  The implementer's self-check is mechanical only.
- **The per-phase reviewer spawns nothing.** It is a leaf (hence `phase`
  mode), so review cost stays linear in phases.

**Fix rounds resume the implementer only while it is small.** This
overrides `subagent-driven-development`'s "resume rounds 1-3". A resume
re-reads its whole context, so past the `agent-resume-size` hook's cap
dispatch a fresh fix agent with the previous report file, the findings
and the diff range (example 2). **After a usage- or session-limit pause,
always dispatch fresh**: the cache is cold, so a resume rewrites the
whole context (example 1).

**Model tier:** the cheapest model that holds accuracy. Mechanical
search, call-site updates and file moves need no frontier model;
design-sensitive work and review do.

On Codex the tier is an `agent_type`, never a `model`: each role in
`~/.codex/agents/` pins its own model and effort, and the
`spawn-agent-model` hook denies a spawn that names none. Roughly,
`explorer` is Explore, `worker` and `reviewer` are Sonnet, `debugger` is
Opus and above, `runner` and `light` are Haiku. The Codex orchestrator
dispatches implementation to `worker` roles rather than writing it
itself: every turn it takes re-sends its whole context at the session
model's price.

**Commit as you go**, one logical change per commit, messages explaining
*why*.

### 5. Verify -- `superpowers:verification-before-completion`

Evidence before assertions, always. Run the command, read the output,
then claim. For long-running scripts, smoke-verify under a timeout and
confirm the metric is moving the right way; being killed by the timeout
is expected, not a failure.

**Compute gate: review before any job expected to run over about an
hour.** Profile one representative unit *at production size* (launched
with a `COMPUTE_PILOT=1` prefix, which `compute-guard` lets through
ungated). Then dispatch a fresh subagent, given the imported modules and
the profile (py-spy or cProfile top-20), whose only job is cheap
speedups: batching, device placement and CPU round trips, grid size
against information gained, vectorization, caching. It writes
`<git-dir>/compute-reviews/<HEAD sha>.md` (`sha:`, `pilot_wall_s:`,
`projected_wall_s:`, `cheap_wins:` with a `- ` item each, applied or why
rejected) and you point `<git-dir>/compute-gate` at it; the launching
agent may not author it, and the subagent must write it with the Write
tool, since `compute-guard` logs the author of each write (a shell write
leaves none, and fails the gate). Each new batch on a changed HEAD is
gated again; `compute-guard` asks before a detached launch without a
complete review. Freeze the imported code while the job runs. After
compute, step 6 covers only the diff since this review. Why:
`examples.md` 5. Launch mechanics: `compute-job-safety`.

### 6. Review

Order matters, and the obvious order is wrong. It runs before every
hand-off, follow-ups included, over the whole branch, once per hand-off.

**A small change takes the short path:** items 1 and 2 below, fix what
survives yourself (on Codex, through a `worker` role), then item 7. The
gate decides what is small: at most `SMALL_CHANGE_LINES` changed code
lines (`review_gate_record.py`), tests aside, and no `.typ` or `.tex`
file. Re-review only when a fix for a serious finding rewrote the logic,
or when the gate asks because the change grew by more than `FIX_LINES`
since. Take the full sequence at any size when the change feeds long
compute, backs a published claim, or alters an interface others depend
on; the gate cannot see those.

**Local review, not PR review.** On Claude Code it is the bundled
`/code-review` at high effort over the working diff; on Codex it is
`review-gate-record review`, which runs
`codex review --base <default branch>` once at the tier pinned in
`~/.codex/agents/reviewer.toml` (never the session model), saves the
output under the git dir and prints only its path and a count of the
`[P#]` findings it recognised -- a hint, never a verdict. Filter the
file's findings, not the console. `codex review --base` ignores
untracked files, so `review` refuses to run while any exist:
`git add -N` each new file (or ignore it) first. Inside the Codex
sandbox it must run escalated; a sandbox failure is not a clean review.
To pin the tier for every `codex review`, set `review_model` in your own
`~/.codex/config.toml`. A PR review (`/code-review:code-review <PR>`) is
a separate operation at step 7 and satisfies nothing here.

**Invoking the recorder.** `review-gate-record` below is on PATH only
where the project pins agent-config. Elsewhere run it as
`pixi run --manifest-path ~/.agents/agent-config/pixi.toml review-gate-record -C "$PWD" ...`
(pixi runs the task in the manifest's directory, so `-C` names your
repo). `code-review` and `simplify` records require `--from`, as shown.

**The gate binds each step to a tree state.**
`review-gate-record snapshot` names the content under review -- the
merge base with the default branch plus the worktree's tracked and
untracked content -- so committing reviewed content keeps the state
while any edit changes it. The `review-gate` hook blocks the Stop of a
branch ahead of the default branch (once per review cycle) until the log
shows, since the last hand-off, a local review of some state, a
simplification starting from exactly that state, and a verification of
exactly the state simplification produced (for a small change, a review
and then a verification of the final state); when a `.typ` or `.tex`
file changed, `narrative-review` and `results-review` too. Any later
edit reopens the gate. A cycle closes when the user next types after
complete records (Claude) or at the next complete Stop (Codex, which has
no prompt hook), so progress turns do not consume them.

1. Local review at high effort, once over the whole branch. On Claude,
   take `S=$(review-gate-record snapshot)` first and run
   `review-gate-record code-review --from "$S"` when `/code-review`
   finishes; on Codex, `review-gate-record review` records it. Do not
   act on the output yet.
2. Filter those findings through `superpowers:receiving-code-review`.
   Verify each finding against the code and discard what does not
   survive. Then classify survivors by failure direction: fail-open or
   wrong on the intended path -> fix and loop; fail-closed and rare (an
   extra block) -> append to the spec's Accepted limitations, do not
   loop, and list each in the final report for the user's approval;
   quality -> `simplify-changes`.
3. Fix the survivors, through a fix subagent when they are sizeable (on
   Codex always a `worker` role; the orchestrator never implements).
   Hand it, and every reviewer, the Accepted limitations, so decided
   trade-offs are neither re-raised nor reversed.
4. `standards-and-spec-review` in `branch` mode over the whole branch --
   house rules and spec fulfillment across phases. Skip axes covered per
   phase only if every phase was reviewed. **Dispatch its two axes as
   parallel subagents**: they read the same diff and never need each
   other's output. That skill sanctions this in `branch` mode only;
   `phase` mode is a leaf.
5. If steps 3-4 changed the tree, run local review once more over the
   fix diff at medium effort, correctness only, recorded as in step 1:
   the gate requires simplification to start from the reviewed tree. A
   clean first review needs no second. This holds on every host; only
   the recording command differs.
6. `simplify-changes` -- reuse, complexity, efficiency, altitude. It
   *applies* its own edits rather than reporting them, so it cannot be
   gated by the filter above; read its diff and revert brevity that
   costs clarity. It records the step from the reviewed state.
7. **Re-run Verify (step 5)** on the tree `simplify-changes` left, and
   record it: `V=$(review-gate-record snapshot)` before, then
   `review-gate-record verify --from "$V"` after it passes.
8. Loop only on surviving findings (correctness, not moved to Accepted
   limitations), over the fix diff.

**Results reviewer.** Before presenting results, dispatch a fresh
subagent given only the results, the question and the run config, not
your reasoning. It checks convergence, conservation and units, whether
rankings are plausible against baselines, and which toggles were on. Fix
its findings before presenting, then
`review-gate-record results-review`.

**Findings massed in the last fix mean stop patching.** Spread across
the branch, review is working; massed in the last fix, that fix added
machinery. Write a short design note (invariants plus Accepted
limitations), prefer removing the mechanism to hardening it, then
re-enter at step 4 with tests and a phase review.

**Loop on correctness only, over the fix diff.** High effort surfaces
uncertain findings, so re-reviews run at medium; quality findings belong
to `simplify-changes`. Leave when no correctness finding survives
outside Accepted limitations and verification passes. Escalate when the
same finding recurs after two fix attempts, a finding implies the spec
was wrong, or three full rounds have completed. Rounds count per
hand-off: a user "proceed" does not reset the cap; say when past it.

**A capacity error is not a round.** A 529 or timeout means the review
never ran: retry with backoff; it counts as neither round nor thrash.

### 7. Integrate -- `superpowers:finishing-a-development-branch`

Once the user approves the final report: merge locally with
`git merge --no-ff`, push, confirm CI, delete the branch locally and
remotely; open a PR only when asked, and follow any release step the
README defines. A fast-forward erases the branch from history; the merge
commit keeps the change reviewable and revertable as one unit. If a PR
is opened, run `/code-review:code-review <PR>` on it: unlike step 6, it
reviews the PR as posted and has separate agents validate each finding
before reporting it.

Before the final report, check the README and top-level docs for claims
the branch made false; the README holds no transient information.
Durable rationale belongs in commit messages and the PR body, not the
uncommitted spec.

## Red flags

| Thought                                                       | Reality                                                        |
| ------------------------------------------------------------- | -------------------------------------------------------------- |
| "I'll explore the code first, then brainstorm"                | Backwards. Brainstorming governs how you explore.              |
| "The metric is obviously 'make it better'"                    | Not a metric. Go back to step 1.                               |
| "I'll put the code in the spec so the subagent gets it right" | A transcribing subagent catches nothing. Specify the contract. |
| "The subagent's work looks fine, I'll just run the formatter" | It stopped early. Find out why.                                |
| "The subagent reviewed its own work and it is clean"          | Self-review ratifies. Dispatch a fresh reviewer.               |
| "I will review all the phases at the end"                     | Phase 1's defect is load-bearing by phase 3. Review per phase. |
| "Review found nothing, so I'm done"                           | Did you re-verify after `simplify-changes` mutated the tree?   |
| "The reviewer said it, so I'll fix it"                        | Filter through `receiving-code-review` first.                  |
| "I'll commit it all at the end"                               | Forecloses bisect and revert. Commit per logical change.       |
| "The diff is small, review is overkill"                       | A small diff drops the later rounds, not the first review.     |
| "I ran a review subagent instead"                             | Only the steps the gate names count. Run them.                 |
| "I can run code review if you'd like"                         | Offering is skipping. Run it before the hand-off.              |
| "Round four will converge it"                                 | Three rounds without convergence is a report, not a loop.      |
| "This round's findings are all in last round's fix"           | Then it added a subsystem. Step 4, with tests.                 |
| "I'll just check they still want the default"                 | If the status quo is viable, take it. Ask at step 7.           |
| "I'm unsure, I should ask"                                    | Only if it blocks. Otherwise assume, state it, continue.       |
