# Compute job safety worked cases

Numbered as the rules in `SKILL.md` cite them. Open the one case you are
acting on; reading this end to end buys nothing.

### 1. Polling a long compute from a large context

**What happened:** session 3ede61fe, 2026-10-20, implementer "Stage 3
Task 3 report computes" (Opus). It waited on hour-long computes with
`until ...; sleep 30` loops that ran into the ~590 s Bash timeout,
waking about every 10 minutes. Each wake found the prompt cache expired
and rewrote the whole context: 80 such turns above 100k context wrote
42.1M of its 43.3M cache-write tokens, and the agent peaked at 724,459
tokens over 592 turns. Same shape: bf2b0c84 (75 turns, 12.2M) and
6ada315c (43 turns, 10.5M).

**What to do:** launch detached, record PID, log, and output path, and
return "waiting on <job>, output at <path>, done when <condition>". The
orchestrator waits in the background and dispatches a fresh small agent
on completion.

### 2. 48 processes on 32 cores

**What happened:** doqs, 2026-10-20. This case comes from the user's
account, not a transcript. One session launched 48 Python processes and
slowed the whole machine, starving its own supervising agents and other
projects.

**What to do:** count processes x threads against 50% of logical cores
across everything running, and set thread counts explicitly.

### 3. 70 threads, GPU idle

**What happened:** doqs handoff, 2026-10-05. Three training figures ran
about 70 threads on 32 cores while the GPU sat idle. Orphaned processes
later deleted `.h5` outputs, and `RESUME=True` silently skipped work.

**What to do:** train dense networks on the GPU and fail loudly if it is
absent; for the orphans, follow the interruption rules in `SKILL.md`.

### 4. Dense network trained on CPU

**What happened:** recurring, from the user's account; no transcript is
cited. Agents trained dense networks on CPU for no reason.

**What to do:** use the GPU, or stop and say why not.

### 5. Long compute launched on unreviewed code

**What happened:** sector-solver code went straight to cost measurement.
Reading and profiling then found every momentum sector paying a needless
certification solve, all 24 sector matrices held at once, a correlator
holding about 134 full vectors (5.8 GB), and a missing complex conjugate
in a fidelity formula -- all review-findable. A census on that code
would have been about 180 h of output from code about to change. An L =
20 benchmark hid the cost an L = 24 profile exposed.

A later doqs batch (~25 h over three stages) ran after only a per-task
review and a production-size profile. The whole-branch review afterwards
found a gain ratio wrong under truncated CG, no stall exit (up to 1490
of 2000 iterations wasted) and a hot loop refactoring the same band per
ket -- a re-run.

**What to do:** profile at production size, review the whole of the code
the job imports, then launch with it frozen.
