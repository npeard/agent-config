---
name: auto-research
description: Use when about to propose a new model, method, fit function or explanation because results look poor, or when driving an open-ended research question such as "why is this fit poor" or "find a better estimator". Demands evidence of which current assumption fails before anything new is tried.
---

# Auto-research

When you hear hooves, think horses, not zebras. A poor result is far
more often the current approach failing in a mundane way -- a bad
starting regime, a wrong parameter -- than evidence that the system
needs a new model. So before proposing a new or modified approach,
understand with evidence why the current one is failing. A creative
explanation offered first costs a build-and-evaluate cycle on an idea
the data never asked for, and the real fault survives it (example 1).

**The boundary.** This finds why a model or method misfits the world.
When the evidence points at a code defect, debug the code instead.

## The loop

1. **Revisit the assumptions.** List what the current approach assumes
   about the system -- functional form, parameter regime, starting
   values -- and question from first principles whether each is valid.
2. **Find which assumption is wrong, and show it.** Look before
   theorizing: plot the fit against the data, read the residual, compare
   fitted parameters with what first principles predict. Support the
   conclusion with empirical evidence and say which assumption is
   incorrect, if any, and why.
3. **Only then try the new approach.** Make the change the evidence
   points to, then measure against the current approach whether it is
   actually better -- and if not, why. Repeat from step 1.

**Better means outside the replicate spread.** A gap counts only when it
is wider than the spread between seeds of the same configuration. With
one seed per arm, a gap inside a spread taken from another configuration
ranks nothing; say "at the edge of the seed range" and name the run that
would settle it. **A mechanism is a hypothesis until a run varied it.**
"Phase drift masks the gain" needs a run without drift; until one
exists, the write-up calls it one untested reading (example 2).

Do not get creative in devising new approaches or explanations until
steps 1 and 2 are done.

## Reporting

Before presenting results, give a fresh subagent only the results, the
question and the run config, not your reasoning. It checks convergence,
conservation and units, whether rankings are plausible against the
baselines, and which toggles were on. Fix what it finds first.

Only the final comparison against the baseline enters a write-up as
evidence; rejected arms, diagnostics and iteration history go to commit
messages or notes, since each would become an exhibit no answer needs.

## Red flags

| Thought                                  | Reality                                                                              |
| ---------------------------------------- | ------------------------------------------------------------------------------------ |
| "The fit is poor, so the model is wrong" | Or the fit is stuck in a bad regime. Plot it over the data first.                    |
| "The data seem to show X changing"       | Measure X before building a model around it.                                         |
| "A more flexible model fits better"      | A time-varying envelope would have absorbed the too-small amplitude, not exposed it. |
| "The new approach looks better"          | Better than the current one, by which number? And if not, why not?                   |
| "TCAN beats the TCN" (one seed each)     | Not outside a spread measured at another budget. More seeds, or no ranking.          |
