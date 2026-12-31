---
name: standards-and-spec-review
description: Use when a branch that implements a written spec is finished, before the final report - checks whether it built what the spec asked for, which code review does not. Run once over the whole branch; skip it when there is no written spec.
compatibility: Requires Git. The surface-area and thresholds reports need this repository's Pixi environment.
---

# Spec review

Does the branch do what the spec asked for? `/code-review` looks for
bugs and broken instruction-file rules and never sees the spec. Spec
divergence survives it because each individual line can look correct.

The house rules are defined in `CODING_STANDARDS.md` beside this file.
They are for `/code-review --include-nits` to check, through the
`AGENTS.md` list that points there; this review does not repeat them.

## Process

1. **Pin the fixed point.** Take the caller's ref (SHA, branch, tag).
   Validate with `git rev-parse`, then diff with three dots --
   `git diff <fixed-point>...HEAD` -- so the comparison is against the
   merge base rather than unrelated drift on the other branch. If the
   diff is empty, say so and stop.
2. **Locate the spec.** The caller passes an absolute path, because
   specs live gitignored under `scratch/` and a worktree does not
   contain the parent checkout's untracked files. Failing that, check
   commit messages for issue references. If there is no spec, report "no
   spec available" and stop. Do not reconstruct one from the diff, which
   would only confirm whatever was built.
3. **Check the diff against the spec**, as below.

## What to look for

- **Missing or partial requirements.** Quote the spec line, then show
  what the diff does or does not do about it.
- **Silently narrowed scope.** The most valuable finding: a requirement
  satisfied for the easy case with the hard case quietly dropped. Check
  every quantifiable success metric the spec set and say whether it was
  met, missed, or never measured. Where the project has the `thresholds`
  command, run it with `--base <fixed-point>`: it lists the assertion
  bounds the diff loosened.
- **Scope creep.** Work the spec never asked for. Flag it even when it
  is good work -- it was not agreed. For each Python package the branch
  changed, run
  `pixi run --manifest-path ~/.agents/agent-config/pixi.toml surface-area --repo ABSOLUTE_REPO --package NAME --base <fixed-point>`,
  which lists the new modules, public symbols and import edges.
- **Stale spec.** If the implementation is right and the spec is wrong,
  that is a design bifurcation for the human, not a defect to fix.

## Report

```
Spec: N findings, worst: <one line>
<findings, worst first, each quoting the spec line and the hunk>
```

If the branch matches the spec, say so in one line. Padding a clean
report with speculative nits makes every future clean report
untrustworthy.
