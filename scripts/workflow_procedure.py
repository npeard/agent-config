#!/usr/bin/env python
"""Print the pinned file for a named workflow procedure.

Both hosts call this instead of relying on a host registration, so the name
resolves to the same pinned file even when Claude also has the upstream plugin.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import installation_contract


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="procedure name, e.g. superpowers:brainstorming")
    parser.add_argument("--home", type=Path, default=Path.home())
    args = parser.parse_args(argv)
    try:
        print(installation_contract.workflow_procedure(args.home, args.name))
    except installation_contract.WorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
