#!/usr/bin/env python
"""Flag files dense with definitions too thin to justify existing.

CODING_STANDARDS rule 13 and the Lazy Element / Middle Man smells are
judgement calls, and judged one definition at a time each thin helper looks
harmless. The defect is their density: a file built as a stack of
forwarders, where the reader jumps several names deep to reach the logic.
So the rules are per file:

- ``one-liners``: at most one non-method function (module-level or nested)
  whose body is a single code line. A one-liner with more than 3 call sites
  -- in its own file plus every module of the repo that imports it -- has
  earned its name and does not count. Decorated functions (fixtures,
  registrations, ``@overload``) and stubs (``...`` or ``pass``) do not count.
- ``thin-class``: a class with fewer than 8 code lines in its body, except
  dataclasses, NamedTuple, TypedDict, Enum, Protocol and exception/warning
  classes, which are declarations rather than indirection.
- ``thin-override`` (reported, never fails): a thin class that overrides a
  method of its base, since polymorphism needs a class however small. A base
  defined in the same file is checked by method name; an external base
  cannot be seen, so any method other than ``__init__`` counts.

Docstrings, comments and blank lines are not code lines. Test files
(``test_*.py``, ``*_test.py``, ``conftest.py``, anything under ``tests/``
or ``test/``) are skipped, since one-line fixtures and small grouping
classes are their idiom; they still count as callers, as importing modules.

Usage:
    python scripts/trivial_wrappers.py [--gate] PATH...

PATH is a ``.py`` file or a directory searched recursively. Prints
``path:line: <rule>: <names> -- <fix>``. Without ``--gate`` it exits 0;
with it, exits 1 on any ``one-liners`` or ``thin-class`` finding. A file
that cannot be read or parsed fails in both modes, since nothing was
checked.

Deliberately crude, like surface_area.py: call sites are loads of the bare
name, and an importing module is matched by the imported module's last
dotted component, so a same-named module elsewhere in the repo adds callers.
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

MAX_ONE_LINERS = 1
EXEMPT_CALL_SITES = 3
MIN_CLASS_LINES = 8
EXEMPT_BASES = {
    "NamedTuple",
    "TypedDict",
    "Enum",
    "IntEnum",
    "StrEnum",
    "Flag",
    "IntFlag",
    "Protocol",
    "BaseException",
    "Exception",
}
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class Finding:
    line: int
    rule: str
    names: tuple[str, ...]
    fails: bool
    fix: str


def functions(node: ast.AST, *, in_class: bool) -> Iterator[FunctionNode]:
    """Every non-method function; one nested in a method is not a method."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, FunctionNode):
            if not in_class:
                yield child
            yield from functions(child, in_class=False)
        else:
            yield from functions(
                child, in_class=in_class or isinstance(child, ast.ClassDef)
            )


def docstring_lines(tree: ast.Module) -> set[int]:
    docs = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Module | ast.ClassDef | FunctionNode)
            and ast.get_docstring(node, clean=False) is not None
        ):
            first = node.body[0]
            docs.update(range(first.lineno, first.end_lineno + 1))
    return docs


def is_stub(func: FunctionNode) -> bool:
    body = func.body[1:] if ast.get_docstring(func) is not None else func.body
    return not body or (
        len(body) == 1
        and (
            isinstance(body[0], ast.Pass)
            or (
                isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and body[0].value.value is Ellipsis
            )
        )
    )


def base_name(node: ast.expr) -> str:
    """``Protocol`` for ``typing.Protocol[T]``; ``""`` for anything else."""
    if isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def is_declaration(cls: ast.ClassDef) -> bool:
    if any(base_name(d) == "dataclass" for d in cls.decorator_list):
        return True
    return any(
        name in EXEMPT_BASES or name.endswith(("Error", "Exception", "Warning"))
        for name in map(base_name, cls.bases)
    )


def method_names(cls: ast.ClassDef) -> set[str]:
    return {n.name for n in cls.body if isinstance(n, FunctionNode)}


def overrides(cls: ast.ClassDef, local: dict[str, ast.ClassDef]) -> list[str]:
    """The methods of ``cls`` that override one of its bases'."""
    bases = [b for b in map(base_name, cls.bases) if b not in {"", "object"}]
    if not bases:
        return []
    if all(b in local for b in bases):
        inherited = set().union(*(method_names(local[b]) for b in bases))
        return sorted(method_names(cls) & inherited)
    return sorted(method_names(cls) - {"__init__"})


def check(source: str, stem: str, callers: dict[tuple[str, str], int]) -> list[Finding]:
    """Findings for one module, given ``(stem, name)`` call sites elsewhere."""
    tree = ast.parse(source)
    lines = source.splitlines()
    docs = docstring_lines(tree)

    def code_lines(first: int, last: int) -> int:
        return sum(
            n not in docs and lines[n - 1].strip()[:1] not in {"", "#"}
            for n in range(first, last + 1)
        )

    uses = Counter(
        n.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    )
    one_liners = []
    for func in functions(tree, in_class=False):
        if func.decorator_list or is_stub(func):
            continue
        if code_lines(func.body[0].lineno, func.end_lineno) != 1:
            continue
        # A recursive call is the function using itself, not a caller.
        own = sum(
            isinstance(n, ast.Name)
            and n.id == func.name
            and isinstance(n.ctx, ast.Load)
            for n in ast.walk(func)
        )
        if (
            uses[func.name] - own + callers.get((stem, func.name), 0)
            <= EXEMPT_CALL_SITES
        ):
            one_liners.append(func)
    found = []
    if len(one_liners) > MAX_ONE_LINERS:
        one_liners.sort(key=lambda f: f.lineno)
        found.append(
            Finding(
                one_liners[MAX_ONE_LINERS].lineno,
                "one-liners",
                tuple(f.name for f in one_liners),
                True,
                f"{len(one_liners)} one-line functions with at most "
                f"{EXEMPT_CALL_SITES} call sites; keep at most {MAX_ONE_LINERS}: "
                "inline the rest at their call sites",
            )
        )
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    local = {c.name: c for c in classes}
    for cls in classes:
        size = code_lines(cls.body[0].lineno, cls.end_lineno)
        if size >= MIN_CLASS_LINES or is_declaration(cls):
            continue
        if over := overrides(cls, local):
            fix = f"{size} code lines, overrides {', '.join(over)}; reported only"
            found.append(Finding(cls.lineno, "thin-override", (cls.name,), False, fix))
        else:
            fix = (
                f"{size} code lines (< {MIN_CLASS_LINES}): inline it into its "
                "caller or merge it into the class it serves"
            )
            found.append(Finding(cls.lineno, "thin-class", (cls.name,), True, fix))
    return sorted(found, key=lambda f: f.line)


def is_test(path: Path) -> bool:
    name = path.name
    return (
        name == "conftest.py"
        or name.startswith("test_")
        or path.stem.endswith(("_test", ".test", ".spec"))
        or bool({"tests", "test"} & set(path.parts[:-1]))
    )


def repo_root(path: Path) -> Path:
    path = path.resolve()
    return next((p for p in path.parents if (p / ".git").exists()), path.parent)


@cache
def repo_callers(root: Path) -> dict[Path, Counter]:
    """Per module under ``root``, its loads of imported names.

    Keys are ``(module stem, name)``: ``from a.lib import f; f()``,
    ``from a import lib; lib.f()`` and an importlib-loaded ``x.lib.f()`` all
    count toward ``("lib", "f")``.
    """
    index = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(p.startswith(".") for p in rel.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        names, modules = {}, {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    modules[a.asname or a.name] = a.name.rpartition(".")[2]
            elif isinstance(node, ast.ImportFrom):
                stem = (node.module or "").rpartition(".")[2]
                for a in node.names:
                    # The imported name may be a function or a submodule.
                    names[a.asname or a.name] = (stem, a.name)
                    modules[a.asname or a.name] = a.name
        counts = Counter()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in names:
                    counts[names[node.id]] += 1
            elif isinstance(node, ast.Attribute):
                # A module loaded by importlib binds no import, so a bare
                # ``lib.f`` or ``pkg.lib.f`` is read as the module ``lib``.
                value = node.value
                if isinstance(value, ast.Name):
                    module = modules.get(value.id, value.id)
                else:
                    module = getattr(value, "attr", "")
                counts[(module, node.attr)] += 1
        index[path.resolve()] = counts
    return index


def callers_of(path: Path) -> Counter:
    total = Counter()
    for other, counts in repo_callers(repo_root(path)).items():
        if other != path.resolve():
            total.update(counts)
    return total


def python_files(paths: list[str]) -> Iterator[Path]:
    for name in paths:
        path = Path(name)
        yield from sorted(path.rglob("*.py")) if path.is_dir() else [path]


def main(argv: list[str] | None = None) -> int:
    # Escape what stdout cannot encode; see check_ascii.main.
    sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gate", action="store_true", help="exit 1 on any failure")
    parser.add_argument("paths", nargs="+", help="files or directories to scan")
    args = parser.parse_args(argv)
    failed = broken = False
    for path in python_files(args.paths):
        if is_test(path):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            # A package's __init__.py is imported by the package's name.
            stem = path.resolve().parent.name if path.stem == "__init__" else path.stem
            findings = check(source, stem, callers_of(path))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            print(f"{path}: cannot be checked ({exc})", file=sys.stderr)
            broken = True
            continue
        for f in findings:
            print(f"{path}:{f.line}: {f.rule}: {', '.join(f.names)} -- {f.fix}")
            failed |= f.fails
    return int(broken or (args.gate and failed))


if __name__ == "__main__":
    sys.exit(main())
