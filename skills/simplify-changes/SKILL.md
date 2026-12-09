---
name: simplify-changes
description: Use when a change has passed local code review and needs a quality pass before hand-off - duplicated helpers, needless complexity, wasted work, or a fix patched at the wrong depth. The portable simplify step for Claude Code and Codex alike; it edits the tree, so verification must follow it.
compatibility: Requires Git and host support for parallel subagents. The review-gate record step requires agent-config's review-gate-record command.
---

# Simplify Changes

A quality pass over a reviewed diff that applies its own fixes. It hunts
for cost, not bugs: correctness belongs to local code review, which runs
first. Modeled on the `/simplify` command documented for Claude Code,
using the behavior observed in Claude Code 2.1.335 as the reference;
these instructions are this repository's own, so both hosts run the same
procedure.

## 1. Fix the scope

`review-gate-record` below is the command described in
`workflow-orchestration` step 6, including its
`pixi run --manifest-path` form where the project does not pin
agent-config.

The scope is one unified diff that every reviewer receives unchanged.

| Situation                                       | Diff                                                                         |
| ----------------------------------------------- | ---------------------------------------------------------------------------- |
| The caller named a target (range, branch, path) | That target, exactly                                                         |
| No target, `review-gate-record` is available    | `review-gate-record diff`: committed, staged, unstaged and untracked changes |
| No target, no recorder                          | `git diff <merge-base with the default branch>` plus untracked files         |

Working changes belong to the scope: review usually runs before the last
commit. When the review gate is in use, first save the reviewed state
with `S=$(review-gate-record simplify-input)`. It fails when the tree is
not the state local review recorded; then run and record that review
again, on either host, rather than simplifying unreviewed code.

## 2. Four independent reviews

Dispatch four reviewers at once (on Codex, `reviewer` roles; on Claude,
parallel subagents), each given the same diff and one angle. None sees
another's output.

- **Reuse.** New code that duplicates a helper the codebase already has.
  Search shared modules and neighbours of the changed files; name the
  existing function to call.
- **Complexity.** State that could be derived, near-copies, deep
  nesting, dead code, an abstraction with one caller. Name the simpler
  form.
- **Efficiency.** Repeated computation or I/O, independent work run in
  sequence, cost added to startup or a hot path, long-lived closures
  that pin a large scope. Name the cheaper form.
- **Altitude.** Whether each change fixes the cause at the right level.
  A special case bolted onto shared machinery signals a fix too shallow;
  name the general change to the mechanism.

Each finding is `file:line`, a one-line summary, and its concrete cost:
what is duplicated, wasted, or harder to maintain.

## 3. Reconcile, then edit

Merge findings that point at the same lines. Accept a finding only when
the edit keeps behavior identical and stays inside the diff's scope.
Skip, with a one-line reason each:

- false positives, after reading the code the finding cites;
- edits outside the scoped diff;
- edits that would change behavior, an interface, or a test's meaning;
- brevity that costs clarity.

Apply the accepted edits. Report each applied fix and each skip with its
reason.

## 4. Hand back to the workflow

Simplification rewrote the tree, so the tree verified before it is no
longer the tree that exists. Record the transition, then let the
enclosing workflow verify the result:

```bash
review-gate-record simplify --from "$S"
V=$(review-gate-record snapshot)   # then run the project's verification
review-gate-record verify --from "$V"
```

Any edit after `verify` reopens the gate.

## Common mistakes

| Mistake                                    | Instead                                                      |
| ------------------------------------------ | ------------------------------------------------------------ |
| Giving each reviewer a different slice     | Same diff to all four; the angle differs, not the input      |
| Running reviewers in sequence              | One dispatch, four reviewers                                 |
| Fixing bugs found along the way            | Report them; correctness goes back through local code review |
| Accepting every finding                    | Read the cited code; skip what does not survive              |
| Calling the pass done without verification | The enclosing workflow verifies the resulting tree           |
