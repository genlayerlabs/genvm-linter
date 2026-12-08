"""Names a contract takes from the SDK must exist in the SDK of the line its version line selects."""

import pytest

from genvm_linter.lint.safety import check_safety

from .contracts import contract


def missing(source: str) -> list:
    return [w for w in check_safety(source) if w.code == "E030"]


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ("class C(gl.Contract): pass", "Contract"),
        ("x = gl.vm.run_nondet_unsafe", "run_nondet_unsafe"),
        ("x = gl.get_contract_at", "get_contract_at"),
        ("from genlayer.storage import allow_storage", "allow_storage"),
        ("import genlayer.py.storage", "py"),
    ],
)
def test_v02_names_are_wrong_in_v04(statement, name):
    (warning,) = missing(contract(statement))
    assert f"`{name}`" in warning.msg


def test_v02_names_are_right_in_v02():
    source = contract(
        """
        @allow_storage
        class Item:
            n: u64

        class C(gl.Contract):
            items: DynArray[Item]

            def __init__(self):
                pass

            @gl.public.write
            def w(self, a: Address) -> None:
                gl.vm.run_nondet_unsafe(lambda: 1, lambda r: True)
                gl.get_contract_at(a).emit().put(1)
        """,
        line="v0.2",
    )
    assert missing(source) == []


def test_v04_names_are_right_in_v04():
    source = contract("""
        from genlayer.storage import allow

        @allow
        class Item:
            n: u64

        class C(gl.contract.Contract):
            items: gl.storage.DynArray[Item]

            def __init__(self):
                pass

            @gl.public.write
            def w(self, a: Address) -> None:
                gl.vm.run_nondet_default(lambda: 1, lambda r: True)
                gl.contract.get_at(a).emit().put(1)
                x = gl.evm.contract_interface
                y = gl.wasi
        """)
    assert missing(source) == []


def test_v04_names_are_wrong_in_v02():
    source = contract(
        """
        class C(gl.contract.Contract):
            def __init__(self):
                pass
        """,
        line="v0.2",
    )
    # `gl` is a lazy proxy object in v0.2, checked through the module it forwards to
    (warning,) = missing(source)
    assert "`contract` is not defined by `genlayer.gl`" in warning.msg
    source = contract("from genlayer.gl.vm import run_nondet_default", line="v0.2")
    assert [w.msg.split("`")[1] for w in missing(source)] == ["run_nondet_default"]


def test_same_process_lints_both_lines():
    v02 = contract("x = gl.get_contract_at", line="v0.2")
    v04 = contract("x = gl.get_contract_at")
    assert missing(v02) == []
    assert len(missing(v04)) == 1
    assert missing(v02) == []


def test_without_a_version_line_the_pinned_runner_decides():
    from .conftest import fixture_hash

    source = (
        f'# {{ "Depends": "py-genlayer:{fixture_hash("v0.2")}" }}\n'
        "from genlayer.gl import get_contract_at\n"
    )
    assert missing(source) == []
    assert [w.code for w in check_safety(source.replace(fixture_hash("v0.2"), "test"))] == ["E030"]


def test_star_import_names_missing_from_the_line():
    source = contract("""
        class C(gl.contract.Contract):
            m: TreeMap[Address, u256]
            n: gl.storage.TreeMap[Address, u256]

            def __init__(self):
                pass

            def total(self, xs: DynArray[u8]) -> u256:
                try:
                    return u256(0)
                except ValueError as err:
                    return u256(len(str(err)))
        """)
    warnings = missing(source)
    assert [w.msg.split("`")[1] for w in warnings] == ["TreeMap", "DynArray"]
    assert "genlayer.types (star import)" in warnings[0].msg


def test_star_import_names_of_v02_are_fine():
    source = contract(
        """
        class C(gl.Contract):
            m: TreeMap[Address, u256]

            def __init__(self):
                pass
        """,
        line="v0.2",
    )
    assert missing(source) == []


def test_sdk_type_aliases_are_defined():
    source = contract("""
        def validator(result: gl.vm.Result) -> bool:
            return True
        """)
    assert missing(source) == []
