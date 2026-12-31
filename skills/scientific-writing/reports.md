# A report built from results

A report whose figures come from computed results is a build, not only a
document. Scaffold it with `new-report` and gate it with `report-check`
(static in pre-commit, `--compile` in the document rule), so the prose
and figures can be reworked for hours without recomputing anything:

- **One build DAG**, so one command rebuilds only what changed and an
  undeclared figure input is a visible stale figure.
- **Figures read saved data**, never train or sweep, so a caption or
  label change costs seconds, not a rerun.
- **References live apart from the project**: papers, preprints and
  third-party artifacts go in a gitignored `references/`, excluded from
  spell and lint. Cite each by DOI or arXiv id in the bibliography so a
  fresh clone can fetch it.

**When a figure's method changes, change its siblings.** Find every
artifact that shares or cites the method and regenerate it the same way;
a caption saying "this one differs" invites the question why. A real
reason to differ leads the text.

**Two reports in one directory:** one Snakefile each, with its own
`DOCUMENT` and `BIB` (`""` if outside); share scripts and data, never
another report's `build/`; list shared scripts as figure rule inputs;
name pixi tasks by hand when basenames collide. In a test of five
scaffolded reports, a shared bibliography raised `MissingInputException`
and an `#image` into another report's unbuilt `build/` was not found.
