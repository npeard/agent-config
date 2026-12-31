# agent-config Tasks

## Follow-up

- [ ] **Citation and URL checking** (tabled 2026-12-31). Links found by
  agent research sometimes open the wrong page, which a liveness check
  passes.
  - Candidate: `check-hallucinations` (MIT, PyPI 0.24.0). It compares
    the title, authors and year with the DOI, arXiv or web record. Known
    from its source and README only: it has not been installed or run.
  - Gap to fill with our own script: it ignores `url` on entries other
    than `@misc`, and reads only `.bib`, not links in Markdown reports.
  - Ruled out: `urlhealth`, which never reads the page. RefChecker is
    widely used but large, and its fabrication check needs an LLM key.
  - Run it as a command before the final report, not as an edit hook:
    lookups are slow and rate-limited. It sends reference titles and
    DOIs to Semantic Scholar, OpenAlex, arXiv and doi.org.
  - Test on a made-up `.bib` first: correct, wrong link, wrong DOI,
    wrong authors, invented.
- [ ] **`arc-review` and `notify` disagree on a blocked Stop.** When
  `arc-review` sends the model back to work, `notify` has already
  announced "done", and stays silent when the work really ends. Fix
  before registering `arc-review`.
