"""Contract classes are found by resolving their bases against the SDK, whatever the spelling."""

import pytest

from genvm_linter.lint.safety import check_safety
from genvm_linter.lint.structure import check_structure

from .contracts import HEADERS


@pytest.mark.parametrize(
    ("line", "imports", "base"),
    [
        ("v0.4", "", "gl.contract.Contract"),
        ("v0.4", "import genlayer\n", "genlayer.contract.Contract"),
        ("v0.4", "from genlayer.contract import Contract\n", "Contract"),
        ("v0.4", "from genlayer.contract import Contract as Base\n", "Base"),
        ("v0.3", "", "gl.contract.Contract"),
        ("v0.2", "", "gl.Contract"),
    ],
)
def test_contract_spellings_enable_contract_scoped_rules(line, imports, base):
    source = HEADERS[line] + imports + f"""
class StoredValue:
    pass

class Storage({base}):
    count: int
    value: StoredValue

    def __init__(self):
        raise ValueError("bad")

    @gl.public.view
    def missing_self() -> int:
        return 1
"""
    structure_codes = {warning.code for warning in check_structure(source)}
    safety_codes = {warning.code for warning in check_safety(source)}

    assert {"E014", "E015", "E022"} <= structure_codes
    assert "W004" in safety_codes


@pytest.mark.parametrize(
    "base",
    ["object", "Exception", "gl.chain.Event", "gl.storage.Root"],
)
def test_unrelated_bases_are_not_contracts(base):
    source = HEADERS["v0.4"] + f"""
class C({base}):
    count: int

    def m():
        raise ValueError("bad")
"""
    assert check_structure(source) == []
    assert check_safety(source) == []
