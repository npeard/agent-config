# Workflow orchestration worked cases

Numbered as `SKILL.md` cites them. Open the one case you are acting on;
reading this end to end buys nothing.

### 1. Resume after a session-limit reset

**What happened:** session 3ede61fe, 2026-10-20 16:01, the orchestrator:
"After the reset I'll message the same agent so it carries on from that
point instead of starting over." Four such resumes found a cold cache
and rewrote 373k, 516k, 610k and 722k tokens.

**What to do:** dispatch a fresh agent with the previous report file.

### 2. Fix rounds resumed into one agent

**What happened:** the same implementer grew from 44k to 366k context in
its first run, then about +100k per fix round across three resumed
rounds and one ad-hoc "one more addition" (+103k). The user stopped it
at 724k ("700k tokens in 1 minute?").

**What to do:** past the cap, dispatch a fresh fix agent with the
report, the findings and the diff range.

### 3. Whole test directories per fix

**What happened:** across five doqs sessions, fix and simplify agents
re-ran entire `examples/*/tests` directories; tests took 51-224 min per
session.

**What to do:** run the narrowest target that covers the change, and the
full suite once at step 5.

### 4. Shell call overhead

**What happened:** trivial Bash calls measured about 1.8 s against 30 ms
for Read, at 1.2-2.8k calls per session (36-85 agent-minutes).

**What to do:** batch independent commands into one call.

### 5. Long compute launched on unreviewed code

**What happened:** sector-solver code went straight to cost measurement.
Reading and profiling then found every momentum sector paying a needless
certification solve, all 24 sector matrices held at once, a correlator
holding about 134 full vectors (5.8 GB), and a missing complex conjugate
in a fidelity formula -- all review-findable. A census on that code
would have been about 180 h of output from code about to change. An L =
20 benchmark hid the cost an L = 24 profile exposed.

**What to do:** the step 5 compute gate -- review and simplify, profile
at production size, then launch with the code frozen.

A later doqs batch (~25 h over three stages) ran after only a per-task
reviewer "also acting as the gate" and a production-size profile. The
whole-branch review afterwards found a gain ratio wrong under truncated
CG, no stall exit (up to 1490 of 2000 iterations wasted) and a hot loop
refactoring the same band per ket -- a re-run. The substitute passed for
the gate because it shared the name.

### 6. Orchestrator doing its own research

**What happened:** in a Codex gyros session (2026-11-30) the
orchestrator spawned an evidence subagent, then ran the same datasheet
searches itself. Web results and file reads were over half of its
240k-token context, re-sent on each of 97 calls; its subagents each
re-read the same spec and plotting script.

**What to do:** delegate reading, not only writing; hand parallel
subagents one shared digest instead of the originals.
