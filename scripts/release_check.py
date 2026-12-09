"""Decide whether a pushed vX.Y.Z tag may be published as a GitHub Release.

    release_check.py --repo DIR --tag vX.Y.Z --sha SHA --main REF --check-runs FILE

Eligible only when the tag equals the package version in DIR/pyproject.toml,
SHA is an ancestor of REF, and the latest GitHub Actions attempt of every
required check for SHA completed successfully. FILE holds the check runs as
JSON lines, as `gh api --paginate .../commits/SHA/check-runs --jq
'.check_runs[] | tojson'` prints them; taking a file keeps this script
offline and testable. Exits 0 when eligible, 1 with one line per problem otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import gitutil

# The check-run names GitHub gives the jobs in .github/workflows/test.yml: a
# matrix job is named after its matrix value. Renaming a job there without
# updating this list makes every release ineligible, never wrongly eligible.
REQUIRED_CHECKS = (
    "test (ubuntu-latest)",
    "test (macos-latest)",
    "test (windows-latest)",
    "quality",
)
TAG = re.compile(r"v\d+\.\d+\.\d+")
# A local ancestry check, so a slow answer is a hung one.
GIT_SECONDS = 20


def check_problems(runs: list[dict]) -> list[str]:
    """Why the required checks do not authorize publication, if they do not."""
    latest = {}
    # Another app can post a check with the same name; only Actions ran ours.
    for run in runs:
        if run["app"]["slug"] != "github-actions":
            continue
        # A rerun gets a higher id, so a stale success cannot outvote it.
        if run["name"] not in latest or run["id"] > latest[run["name"]]["id"]:
            latest[run["name"]] = run
    problems = []
    for name in REQUIRED_CHECKS:
        run = latest.get(name)
        if run is None:
            problems.append(f"{name}: missing")
        elif run["status"] != "completed" or run["conclusion"] != "success":
            problems.append(f"{name}: {run['status']}/{run['conclusion']}")
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, required=True, help="checkout to check")
    parser.add_argument("--tag", required=True, help="the pushed tag, e.g. v1.2.3")
    parser.add_argument("--sha", required=True, help="the commit the tag names")
    parser.add_argument("--main", required=True, help="ref the SHA must descend into")
    parser.add_argument(
        "--check-runs", type=Path, required=True, help="JSON lines of check runs"
    )
    args = parser.parse_args(argv)

    problems = []
    pyproject = tomllib.loads(
        (args.repo / "pyproject.toml").read_text(encoding="utf-8")
    )
    version = pyproject["project"]["version"]
    if not TAG.fullmatch(args.tag) or args.tag != f"v{version}":
        problems.append(f"tag {args.tag} does not match package version v{version}")
    # merge-base --is-ancestor prints nothing and answers by exit status, so
    # gitutil's None (any failure) is the "not an ancestor" case.
    ancestry = gitutil.git(
        args.repo,
        "merge-base",
        "--is-ancestor",
        args.sha,
        args.main,
        timeout=GIT_SECONDS,
        strict=False,
    )
    if ancestry is None:
        problems.append(f"{args.sha} is not an ancestor of {args.main}")
    lines = args.check_runs.read_text(encoding="utf-8").splitlines()
    problems += check_problems([json.loads(line) for line in lines if line.strip()])

    for problem in problems:
        print(f"release_check: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"release_check: {args.tag} at {args.sha} is eligible for publication")
    return 0


if __name__ == "__main__":
    sys.exit(main())
