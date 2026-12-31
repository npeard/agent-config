---
name: scientific-writing
description: Use when drafting, revising, or reviewing a scientific paper, talk, thesis section, or project README -- including when paragraphs recite what a figure or equation shows, captions repeat body numbers, a claim recurs across text, captions and appendix, or a revision is called "just a line edit".
compatibility: Before/after measurement comes from `prose-metrics` (section 4). Figure inspection needs the rendered figure, not only its source.
---

# Scientific writing

Each paragraph makes one claim. Its evidence lives in exactly one place
-- a figure, an equation, a table, or prose -- that shows it without
help. Prose explaining visible evidence is repetition. Invisible
evidence is a defect in the artifact, not a gap for prose.

Name the genre, then read `genres/<genre>.md` (`paper`, `talk`,
`thesis`, `readme`): it fixes the reader and where depth goes. For a
report whose figures come from computed results, also read `reports.md`.

For a new section or document the claim ledger is the spec: show its
rows in chat before drafting. A line edit needs no such stop.

## 1. Claim ledger first

No prose before the section's ledger rows exist. One row per paragraph:
**claim** (one sentence); **evidence**; **medium + location** (Fig. 3b,
Eq. (7), Table I, or prose); **deferred detail + pointer** (what moves
where); **transition** (what the claim licenses in the next row).

**Revising starts with a reverse outline**, even for a line edit: one
row per existing paragraph -- its claim, and where its evidence actually
is -- before changing a word. It exposes what a line edit polishes:
recited evidence, and a repeated claim as two rows. Each row ends kept,
moved (where), or cut for a reason: redundant, textbook for the genre's
reader, or contradicted by the artifact. Moving evidence to a figure
never cuts the claim it supports.

A summary, ranking or comparison is a claim: own row, own evidence.

**One answer per question.** The ledger opens with the questions the
work set out to answer, from the brief or spec, each with one answer.
Every other row supports an answer or is method. The introduction states
every answer, and each answer has a figure whose caption lead states it.

**Frame before evidence.** A section opens with its question and why the
reader needs the answer, and a results section then gives its answer,
all before any equation, figure or number. The first section opens from
a case the reader knows. Equations follow `math`'s "Introducing an
equation".

## 2. Evidence routing

Pick the one medium that shows the evidence most directly:

- a trend, comparison or shape -- a figure;
- an exact relation or scaling -- an equation;
- exact values a reader will look up -- a table;
- prose, only when none of those can.

**Inspect the rendered artifact, not its source**, and ask: *is the
evidence visible enough that explaining it in prose, in the body or the
caption, would be repetitive?* Matching the prose's numbers to the plot
is not this question. Read the pointed panel itself: a pointer to a
panel that does not show the claim is a claim-integrity error.

- **Yes**: the prose states the claim and points to the artifact.
- **No**: change the artifact until the answer is yes -- log axes and a
  reference slope for a power law, labelled ticks for a threshold,
  colour for real versus imaginary, a panel removed, an equation
  rearranged so the dependence is explicit.
- **Cannot change it** (no plotting code, out of scope): record the
  change in the medium cell -- "Fig. 2, CHANGE: integer m ticks" -- and
  report it. The prose still states only the claim.
- **Same quantity, same scale.** In a panel grid, share x and y ticks
  and labels wherever the quantity matches, and draw one colorbar per
  plotted quantity on one normalization for the whole figure, not one
  per row. Break the shared scale only for incommensurate quantities,
  and say so in the caption.

**Sufficiency check.** Delete the artifact: a paragraph still standing
on its own numbers duplicated the evidence. Delete the pointer: the
claim should fall. A claim unsupported even *with* the artifact needs
scoping down or a better artifact.

**Caption and body share a claim, not words.** The caption's lead
sentence states what the figure establishes; the rest carries only what
the plot cannot -- panel key, symbols, conditions, method. The body
states the claim, why this artifact is the right kind of evidence for
it, and how the artifact was made, then what the claim licenses next or
where it breaks. A value a figure or table shows appears in neither,
except the one or two that carry the argument (section 4); outside
methods, prose names no code module.

**One primary figure per question**, with a panel per evidence tier
(analytic, synthetic, real); a tier gap is a result shown by adjacent
panels, not a new section, since sectioning by tier repeats one quantity
across exhibits. A table is for lookup only, and an exhibit like any
other.

**An appendix holds derivations only**, behind a pointer from the body;
its exhibits face the ablation read (`figures-alone.md` section 5). A
load-bearing claim never lives only in an appendix. Derivation placement
is `math`'s "Derive once, then refer".

## 3. Paragraphs and sentences

**Do not answer an objection the reader has not raised.** A sentence
defending a choice nobody questioned is the tell. Cut it.

**Do answer the one a domain reader will raise.** Each method choice in
the simulation or analysis -- a model, estimator, optimizer, error
model, fit metric, cutoff, gate, normalization -- gets one or two
sentences on what it is and why, since without them the result cannot be
trusted or reproduced. Presentation and wording choices get none. Name a
solver only when the choice changes the result, as a local optimizer
that misses a second minimum does.

**Every reference points backward.** The reader reads in order. Only a
float, or an appendix named from the main body, may be named before it
appears: an appendix pointing to a later appendix is a forward
reference. Plain words count: "as we show below" and "Sec. V will" are
forward references.

**Revising cuts sentences before it shortens them.** A measured author
rewrite, at a median of 21 words a sentence, kept one sentence for every
three it removed. A sentence the request did not ask for needs a reason.
In a revision not asked to add content, the `prose-metrics` sentence
count (section 4) must not rise, and should fall when the request is to
tighten. If it rose, drop clauses rather than split them and cut again
before reporting.

**A revision replaces the claim it revises.** Brief it as "state Y",
never "retract X": a drafter told to retract writes a retraction, and
the reader never held X.

Style:

- one independent clause per sentence. Drop the clause after `;`, `:` or
  `---` first, and split only when both halves carry a claim the
  paragraph needs;
- purpose in the first person: "We seek the program of minimum S among
  all nonnegative dwell times...";
- a sentence over 30 words: drop a clause first.

The topic sentence is the claim; setup and procedure follow it. One
claim per paragraph.

From Strunk 1918, with its rule numbers:

- **8, 9**: the paragraph is the unit; it opens with its topic sentence.
- **10**: active voice when the actor matters; passive when the object
  is the topic.
- **11**: positive form, except a real negative result.
- **12, 13**: concrete language; omit needless words.
- **15, 16, 18**: parallel form; related words together; emphasis at the
  end.

## 4. Numeric budgets

Defaults a genre file may override:

- paragraph: at most 5 sentences or about 120 words;
- caption beyond its panel key: at most 3 sentences;
- section: a word budget, set atop the ledger;
- numbers in body prose: at most 4 numeric literals per 100 words in any
  top-level section of 100 words or more. Prose states the claim; a
  table or figure carries the value, so move a run of values there and
  keep the one or two that carry the argument. Captions, tables and
  figure bodies are counted apart and excluded.

The `prose-feedback` hook speaks after a `.tex` or `.typ` edit only when
it finds something to flag, such as a forward reference or an over-long
sentence; silence is not a measurement. Take the sentence count from
`prose-metrics`, before the first edit and again at the end. A listed
forward reference is a defect.

Run
`pixi run --manifest-path ~/.agents/agent-config/pixi.toml prose-metrics ABSOLUTE_FILE [--json]`;
it does not gate. The same hook names up to three top-level sections
over the numbers rule after an edit; it advises rather than blocks,
because the excess is a property of the whole section, not of the lines
just written. Without the hook, run `prose-density FILE... --depth 1`,
which counts prose numbers and code names per section (add
`--max-numbers-per-100 4` to make it exit 1 on a breach).

Run `prose-density`, `value-owners`, `questions-lint` and
`prose-metrics --captions` through the same `pixi run --manifest-path`
prefix, with absolute paths: outside this repo the bare names are not
commands.

## 5. Precision

- **A term of art is not jargon.** Write "propagator", not "the forward
  trajectory of all basis states"; `$k = 0, \pi$`, not "the two
  self-conjugate ones". A paraphrase needs a gloss the term did not.
- **Otherwise, take the shorter word when the meaning is the same**:
  "use", not "utilize"; "many", not "numerous". Readers tend to rate an
  author lower for needlessly long words (Oppenheimer 2006). Keep the
  longer word when it is more precise: that study's own simplifier
  turned "institutional theory" into "social theory", a different claim.
  Judge each word; a long-word count flags terms of art.
- **Attribute findings by citation number.** Write "`[1]` found lower
  noise at zero detuning." Remove author names used for attribution in
  prose, including "et al." forms. Keep names in bibliography entries
  and established terms such as Allan deviation.
- **Every symbol a reader sees is compiled math.** That covers prose,
  captions, and figure text: axis labels, ticks, titles, colorbars,
  legends, annotations. An ASCII stand-in compiles and renders, so no
  build catches it:
  ```
  Flag:   ax.set_title("mean |<kappa_b>|"); ticks "pi/2", "3pi/2"; "J1/J2 model"; "rho"
  Prefer: ax.set_title(r"mean $|\langle\kappa_b\rangle|$"); r"$3\pi/2$"; "$J_1$/$J_2$ model"
  ```
  The `plain-math` hook checks each edit to a `.tex`, `.typ` or
  matplotlib script. Without it, run
  `pixi run --manifest-path ~/.agents/agent-config/pixi.toml plain-math PATH...`.
  An English word that is also a letter name ("beta testers") takes a
  `math-ok: <reason>` comment on its line.
- **One name per quantity.** Synonym churn ("spinon", "localized
  excitation", "the defect") reads as several objects.
- **A coined term needs a reason in the ledger**: every use costs the
  reader a definition.
- **Claim-first never strengthens a claim** beyond what the pointed
  artifact shows. A question the original posed stays one until it does.
- **Fix an overclaim by scoping it**, with a pointer: "is insensitive to
  the choice of target (Fig. 2)". Never by reciting more of the plot.
- **Hedge only where uncertainty is real**, and name it.
- **Process before results.** Before the first result, say how the
  evidence was made and how much: the size of each split (training,
  validation, test), whether each is frozen or freshly generated, and
  how many samples a model saw in training. Every reported statistic
  names its split.

## 6. Review checks

Per section:

- **Claim integrity**: every claim traces to a citation, a figure, a
  derivation or the author's own result. Never invent a number,
  citation, reference or attribution; when a sentence needs a fact you
  do not have, ask, or write the weaker sentence you can support. A
  ranking or a mechanism is a claim and must meet `auto-research`'s bar.
- **Your own diff**: every symbol is defined before its first use; no
  equation or result was dropped without a stated decision; no edit
  weakened the argument; every reference still lands on text that says
  what it is cited for; nothing was added that was not asked for.
- **Why-this-way test**: section 3's method-choice rule, per choice.
- **Skim test**: the topic sentences alone reconstruct the argument.
- **Removal test**: section 2's sufficiency check, per paragraph.
- **Repetition audit**: section 2's caption-and-body rule, per claim.
- **Fresh expert reader**: a subagent playing the genre's reader, given
  only the rendered text and figures, says what each section established
  and which sentences it would skip.

**Arc review**, after any draft or revision beyond line edits, a single
section included. One fresh subagent on a Sonnet-tier model, with the
description "Arc review", gets the compiled document, the diff and this
brief, not your reasoning:

> Read the whole document, then the diff. Return: (1) each break in the
> arc from question to conclusion; (2) each headline claim of the
> abstract, introduction and conclusion, with the place its evidence is,
> marked unsupported or broader than its evidence where it is; (3) each
> claim the diff adds, drops, strengthens or weakens; (4) anything the
> diff removed that another section relies on; (5) any symbol standing
> for two quantities, or quantity with two symbols; (6) a ranked cut
> list, naming every exhibit you inspected. Report only what a referee
> would want fixed; "none" is a valid answer to any item.

Check each finding against the text before acting on it. The final
report says what the review found, or that it did not run and why.

Per whole draft:

- **Figures-alone test**, for a paper or report: Reader 1 scores the
  figures' evidence per question, blind Reader 2 infers the questions
  (`figures-alone.md`).
- **`prose-metrics` shared numerics**: each needs a reason the figure
  cannot show the value.
- **`value-owners FILE...`**: a value key cited by more than one exhibit
  keeps one owner; the ablation read (`figures-alone.md` section 5) cuts
  the rest.
- **`questions-lint QUESTIONS.md`**: one sentence per question, since a
  compound question licenses an exhibit per clause.

## 7. Red flags

Quoted from agent runs, and from agent sentences an author cut.

| Thought                                                                                                                                                               | Reality                                                                                                                                |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| "This is line edits and claim fixes, with the argument unchanged, so no outline."                                                                                     | The reverse outline runs for a line edit too.                                                                                          |
| "It also says the OBC 90th percentile is below 10^-3 at m >= 5, which I read off the band"                                                                            | Reciting the plot is not a fix. Scope the claim; point to the figure.                                                                  |
| "The figure shows OBC about 20-30x above PBC, with the same slope. The old text never mentioned this, so I added a sentence stating it."                              | Shown by the figure, so not said in prose. If it matters and is not obvious, annotate the figure.                                      |
| "adds a sentence covering panels F and G, and states the C_YZ exception."                                                                                             | A contradicting panel means the claim is scoped wrong. Narration hides it.                                                             |
| "...and the engineered program transports it as the target does"                                                                                                      | Panel H shows it 1.5-2 sites off; the original asked whether.                                                                          |
| "which makes it the hardest target here"                                                                                                                              | A ranking with no ledger row or evidence.                                                                                              |
| (A revision that splits long sentences and removes none)                                                                                                              | Revising cuts sentences first. The count should not rise.                                                                              |
| "to a mean absolute error of $0.43$ sites against $0.45$"                                                                                                             | The figure shows it. Cut it, do not update it.                                                                                         |
| "This is a choice of presentation rather than of physics."; "the obstruction is exact rather than a matter of degree"; "this is a design error and not Trotter error" | An answer to an objection nobody raised. Cut it.                                                                                       |
| "We use it as a test of sign structure rather than as a model of a one-dimensional metal" (added by a revision run)                                                   | A new sentence needs a reason the request gave. This one has none.                                                                     |
| "The three examples thus differ in what reduction gives up."                                                                                                          | A synthesis no ledger row asked for. Each example already made its claim.                                                              |
| "warm-starting each step from the previous solution"; "a bound-constrained quasi-Newton solver (L-BFGS-B) suffices" (added by a revision run)                         | Solver internals that do not change the result. State the problem; justify only result-affecting method choices (section 3).           |
| "The number of points in the Brillouin zone --- and hence the number of pulses per Floquet cycle --- is at most $2^d$ times larger..."                                | Two clauses and an aside. Drop first; split only what the claim needs.                                                                 |
| `This example and the RKKY model of Sec.~\ref{sec:rkky} are complementary` (before that section)                                                                      | A forward reference. Point backward, or cut it.                                                                                        |
| (A paragraph per figure, walking through what each panel shows)                                                                                                       | A PI: "I can see them and would ask for detail if I felt it were needed." Say why it is the right test, and how it was made.           |
| "New labelled tables carry the values taken out of prose."                                                                                                            | Relocation is not a cut, and neither is a merge that keeps every value. The exhibit count rose; cut the values a figure already shows. |
| (A table repeating values a figure's caption already states)                                                                                                          | Two exhibits, one value. Keep the figure; cut the table.                                                                               |
| (Filled an empty `\cite{}` with a key of its own choosing)                                                                                                            | Not asked for. An empty citation is the author's to fill.                                                                              |
