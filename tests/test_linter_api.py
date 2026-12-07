"""The GenVMLinter API Studio uses, and its suggestions."""

from genvm_linter import GenVMLinter
from genvm_linter.linter import _get_suggestion
from genvm_linter.rules import Severity

from .contracts import contract


def test_lint_source_reports_sdk_rules_with_suggestions():
    source = contract("""
        class C(gl.contract.Contract):
            def __init__(self):
                pass

            @gl.public.write
            def w(self) -> None:
                gl.nondet.exec_prompt("q")
        """)
    (result,) = GenVMLinter().lint_source(source, "c.py")
    assert result.rule_id == "E010"
    assert result.severity is Severity.ERROR
    assert result.suggestion is not None
    assert "run_nondet_default" in result.suggestion
    assert "run_nondet()" not in result.suggestion


def test_suggestions_name_current_apis():
    assert "# v0.4.0" in (_get_suggestion("W010") or "")
    assert "gl.storage.allow" in (_get_suggestion("E014") or "")
    assert "bigint" in (_get_suggestion("E015") or "")
    assert "receive hook" in (_get_suggestion("E019") or "")
    assert "# v0.4.0" in (_get_suggestion("W012") or "")
    for removed in ("E017", "E018"):
        assert _get_suggestion(removed) is None


def test_readme_example_is_clean():
    import re
    from pathlib import Path

    from genvm_linter.lint.safety import check_safety
    from genvm_linter.lint.structure import check_structure

    readme = (Path(__file__).parent.parent / "README.md").read_text()
    example = next(
        block
        for block in re.findall(r"```python\n(.*?)```", readme, re.S)
        if block.startswith("# v0.4.0")
    )
    assert check_safety(example) == []
    assert check_structure(example) == []


def test_lint_file_reads_a_multi_file_contract(tmp_path):
    import json

    (tmp_path / "__init__.py").write_text(
        "import genlayer as gl\n\nclass C(gl.contract.Contract):\n    def __init__(self):\n        pass\n"
    )
    (tmp_path / "runner.json").write_text(json.dumps({"Depends": "py-genlayer-multi:test"}))
    (tmp_path / "version").write_text("v0.4.0\n")
    for path in (tmp_path, tmp_path / "__init__.py"):
        assert GenVMLinter().lint_file(path) == []
