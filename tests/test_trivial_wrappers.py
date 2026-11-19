"""Contract tests for scripts/trivial_wrappers.py."""

from __future__ import annotations

from pathlib import Path

import pytest
import trivial_wrappers

FIXTURES = Path(__file__).parent / "fixtures" / "trivial_wrappers"

TWO_ONE_LINERS = "def f(x):\n    return g(x)\n\n\ndef h(x):\n    return x + 1\n"
SPLIT_BASE = "class B:\n" + "".join(
    f"    def m{i}(self):\n        a = {i}\n        return a\n" for i in range(3)
)


def findings(source: str) -> list[tuple[str, tuple[str, ...]]]:
    """(rule, names) per finding, in source order, with no other modules."""
    return [(f.rule, f.names) for f in trivial_wrappers.check(source, "m", {})]


class TestOneLiners:
    def test_one_one_liner_per_file_passes(self):
        assert findings("def f(x):\n    return g(x)\n") == []

    def test_two_one_liners_fail_and_name_both(self):
        assert findings(TWO_ONE_LINERS) == [("one-liners", ("f", "h"))]

    def test_nested_non_method_one_liner_counts(self):
        source = (
            "def f(x):\n    return g(x)\n\n\n"
            "def outer(a):\n    def inner(x):\n        return x * 2\n"
            "    b = inner(a)\n    return b\n"
        )
        assert findings(source) == [("one-liners", ("f", "inner"))]

    def test_methods_do_not_count(self):
        methods = "".join(
            f"    def m{i}(self):\n        return {i}\n" for i in range(4)
        )
        source = "def f(x):\n    return g(x)\n\n\nclass C:\n" + methods
        assert findings(source) == []

    def test_docstrings_and_comments_are_not_code_lines(self):
        body = (
            '    """Doc\n    spanning lines."""\n    # a comment\n\n    return g(x)\n'
        )
        source = f"def f(x):\n{body}\n\ndef h(x):\n{body}"
        assert findings(source) == [("one-liners", ("f", "h"))]

    def test_a_statement_split_over_lines_is_not_a_one_liner(self):
        source = "def k(x):\n    return g(\n        x,\n    )\n\n\n" + TWO_ONE_LINERS
        assert findings(source) == [("one-liners", ("f", "h"))]

    @pytest.mark.parametrize(
        "extra",
        [
            "@pytest.fixture\ndef data():\n    return g()\n",
            "def stub(x):\n    ...\n",
            "def stub(x):\n    pass\n",
        ],
    )
    def test_decorated_and_stub_functions_do_not_count(self, extra):
        assert findings("def f(x):\n    return g(x)\n\n\n" + extra) == []


class TestCallSiteExemption:
    def test_more_than_three_in_file_call_sites_exempt_it(self):
        assert findings(TWO_ONE_LINERS + "f(1)\nf(2)\nf(3)\nf(4)\n") == []

    def test_three_call_sites_do_not(self):
        source = TWO_ONE_LINERS + "f(1)\nf(2)\nf(3)\n"
        assert findings(source) == [("one-liners", ("f", "h"))]

    def test_recursion_is_not_a_call_site(self):
        source = "def f(n):\n    return f(n - 1) + f(n - 2) + f(0) + f(1)\n\n\n"
        assert findings(source + "def h(x):\n    return x\n") == [
            ("one-liners", ("f", "h"))
        ]

    def test_calls_from_importing_modules_count(self, tmp_path):
        (tmp_path / ".git").mkdir()
        lib = tmp_path / "pkg" / "lib.py"
        lib.parent.mkdir()
        lib.write_text(TWO_ONE_LINERS)
        (tmp_path / "pkg" / "use_a.py").write_text(
            "from pkg.lib import f\nf(1)\nf(2)\n"
        )
        (tmp_path / "pkg" / "use_b.py").write_text(
            "from pkg import lib as L\nL.f(1)\nL.f(2)\n"
        )
        assert trivial_wrappers.main(["--gate", str(lib)]) == 0

    def test_package_init_is_keyed_by_the_package_name(self, tmp_path):
        (tmp_path / ".git").mkdir()
        init = tmp_path / "pkg" / "__init__.py"
        init.parent.mkdir()
        init.write_text(TWO_ONE_LINERS)
        (tmp_path / "use_a.py").write_text("from pkg import f\nf(1)\nf(2)\n")
        (tmp_path / "use_b.py").write_text("import pkg\npkg.f(1)\npkg.f(2)\n")
        assert trivial_wrappers.main(["--gate", str(init)]) == 0

    def test_attribute_on_an_importlib_loaded_module_counts(self, tmp_path):
        (tmp_path / ".git").mkdir()
        lib = tmp_path / "lib.py"
        lib.write_text(TWO_ONE_LINERS)
        (tmp_path / "use.py").write_text(
            "lib = load_sibling('lib')\n" + "lib.f(1)\n" * 2 + "x.lib.f(1)\n" * 2
        )
        assert trivial_wrappers.main(["--gate", str(lib)]) == 0

    def test_a_module_that_does_not_import_it_is_not_a_caller(self, tmp_path):
        (tmp_path / ".git").mkdir()
        lib = tmp_path / "lib.py"
        lib.write_text(TWO_ONE_LINERS)
        (tmp_path / "other.py").write_text("from elsewhere import f\n" + "f(1)\n" * 4)
        assert trivial_wrappers.main(["--gate", str(lib)]) == 1

    def test_test_modules_count_as_callers(self, tmp_path):
        (tmp_path / ".git").mkdir()
        lib = tmp_path / "lib.py"
        lib.write_text(TWO_ONE_LINERS)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_lib.py").write_text(
            "from lib import f\n" + "f(1)\n" * 4
        )
        assert trivial_wrappers.main(["--gate", str(lib)]) == 0


class TestThinClass:
    def test_small_class_fails(self):
        source = "class C:\n    def __init__(self, x):\n        self.x = x\n"
        assert findings(source) == [("thin-class", ("C",))]

    def test_eight_code_lines_pass(self):
        body = "".join(f"        self.a{i} = {i}\n" for i in range(7))
        assert findings(f"class C:\n    def __init__(self):\n{body}") == []

    def test_docstrings_and_comments_do_not_reach_eight(self):
        doc = '    """Doc.\n\n    More.\n\n    Still more.\n    """\n    # note\n'
        assert findings(f"class C:\n{doc}    x = 1\n") == [("thin-class", ("C",))]

    @pytest.mark.parametrize(
        "source",
        [
            "@dataclass\nclass C:\n    x: int\n",
            "@dataclasses.dataclass(frozen=True)\nclass C:\n    x: int\n",
            "class C(NamedTuple):\n    x: int\n",
            "class C(typing.TypedDict):\n    x: int\n",
            "class C(enum.Enum):\n    A = 1\n",
            "class C(StrEnum):\n    A = 'a'\n",
            "class C(Protocol[T]):\n    def m(self) -> T: ...\n",
            "class BadInput(ValueError):\n    pass\n",
            "class Slow(UserWarning):\n    pass\n",
        ],
    )
    def test_exempt_kinds(self, source):
        assert findings(source) == []

    def test_override_of_an_external_base_is_reported_not_failed(self):
        source = "class C(nn.Module):\n    def forward(self, x):\n        return x\n"
        result = trivial_wrappers.check(source, "m", {})
        assert [(f.rule, f.fails) for f in result] == [("thin-override", False)]

    def test_override_of_a_local_base_is_reported(self):
        source = SPLIT_BASE + "\n\nclass C(B):\n    def m0(self):\n        return 0\n"
        assert findings(source) == [("thin-override", ("C",))]

    def test_new_methods_only_on_a_local_base_fail(self):
        source = (
            SPLIT_BASE + "\n\nclass C(B):\n    def other(self):\n        return 0\n"
        )
        assert findings(source) == [("thin-class", ("C",))]

    def test_subclass_with_only_init_fails(self):
        source = "class C(nn.Module):\n    def __init__(self):\n        self.x = 1\n"
        assert findings(source) == [("thin-class", ("C",))]


class TestCli:
    def test_gate_message_names_file_rule_names_and_fix(self, tmp_path, capsys):
        path = tmp_path / "m.py"
        path.write_text(TWO_ONE_LINERS)
        assert trivial_wrappers.main(["--gate", str(path)]) == 1
        out = capsys.readouterr().out
        assert f"{path}:5: one-liners: f, h" in out
        assert "inline" in out

    def test_report_mode_prints_failures_and_exits_zero(self, tmp_path, capsys):
        path = tmp_path / "m.py"
        path.write_text(TWO_ONE_LINERS)
        assert trivial_wrappers.main([str(path)]) == 0
        assert "one-liners" in capsys.readouterr().out

    def test_reported_only_items_print_but_pass_the_gate(self, tmp_path, capsys):
        path = tmp_path / "m.py"
        path.write_text(
            "class C(nn.Module):\n    def forward(self, x):\n        return x\n"
        )
        assert trivial_wrappers.main(["--gate", str(path)]) == 0
        assert "thin-override: C" in capsys.readouterr().out

    @pytest.mark.parametrize("name", ["tests/x.py", "test_x.py", "conftest.py"])
    def test_test_files_are_skipped(self, tmp_path, name):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(TWO_ONE_LINERS)
        assert trivial_wrappers.main(["--gate", str(path)]) == 0

    def test_directory_is_walked(self, tmp_path):
        (tmp_path / "a.py").write_text(TWO_ONE_LINERS)
        assert trivial_wrappers.main(["--gate", str(tmp_path)]) == 1

    def test_unparseable_file_fails_rather_than_passing_silently(self, tmp_path):
        path = tmp_path / "broken.py"
        path.write_text("def f(:\n")
        assert trivial_wrappers.main([str(path)]) == 1

    def test_source_with_null_bytes_fails_rather_than_crashing(self, tmp_path):
        path = tmp_path / "nul.py"
        path.write_bytes(b"x = 1\x00\n")
        assert trivial_wrappers.main([str(path)]) == 1


class TestRealScripts:
    def test_pre_cleanup_example_fails(self):
        source = (FIXTURES / "antisymmetric_xx.py").read_text()
        rules = {f.rule for f in trivial_wrappers.check(source, "a", {}) if f.fails}
        assert rules

    def test_cleaned_example_passes(self):
        source = (FIXTURES / "nnn_dipolar_xx.py").read_text()
        assert trivial_wrappers.check(source, "nnn_dipolar_xx", {}) == []
