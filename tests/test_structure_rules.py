"""Contract structure: public methods, storage types and the header, with facts taken from the SDK."""

import textwrap

import pytest

from genvm_linter.lint.structure import check_structure

from .contracts import HEADERS, body_line, codes, contract


def structure(source: str) -> list:
    return check_structure(source)


def code_set(source: str) -> set[str]:
    return set(codes(structure(source)))


class TestPublicMethods:
    @pytest.mark.parametrize(
        "decorator",
        [
            "@gl.public.write",
            "@gl.public.write.payable",
            "@gl.public.write.min_gas(leader=100, validator=20)",
            "@gl.public.write.min_gas(leader=100, validator=20).payable",
        ],
    )
    def test_write_variants_are_public(self, decorator):
        source = contract(f"""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                {decorator}
                def m(self, *args) -> None:
                    pass
            """)
        assert codes(structure(source)) == ["E021"]

    def test_view_without_return_annotation(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.view
                def v(self):
                    return 1
            """)
        assert codes(structure(source)) == ["W020"]

    def test_aliased_decorator(self):
        source = contract("""
            from genlayer import public

            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @public.view
                def v(self, **kw) -> int:
                    return 1
            """)
        assert codes(structure(source)) == ["E021"]

    def test_private_helpers_need_no_self(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @staticmethod
                def helper(x: int) -> int:
                    return x

                @classmethod
                def make(cls) -> int:
                    return 1

                def _private(*args) -> None:
                    pass
            """)
        assert structure(source) == []

    def test_public_static_method_needs_self(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @staticmethod
                @gl.public.view
                def v(x: int) -> int:
                    return x
            """)
        assert "E022" in code_set(source)

    def test_public_init_and_dunder(self):
        source = contract("""
            class C(gl.contract.Contract):
                @gl.public.write
                def __init__(self):
                    pass

                @gl.public.write
                def __receive__(self) -> None:
                    pass
            """)
        assert codes(structure(source)) == ["E012", "E019"]

    def test_public_names_the_sdk_rejects(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def __handle_undefined_method__(self) -> None:
                    pass

                @gl.public.view
                def __secret(self) -> int:
                    return 1
            """)
        warnings = structure(source)
        assert codes(warnings) == ["E013", "E013"]
        assert "called by the VM only" in warnings[0].msg
        assert "must not start with `__`" in warnings[1].msg

    def test_receive_hook_removed_in_v04(self):
        source = contract("""
            class Base:
                def __receive__(self) -> None:
                    pass

            class C(Base, gl.contract.Contract):
                def __init__(self):
                    pass

                def __receive__(self) -> None:
                    pass
            """)
        warnings = structure(source)
        assert codes(warnings) == ["E019", "E019"]
        assert all("removed in v0.4" in w.msg for w in warnings)
        assert sorted(w.line for w in warnings) == [
            body_line(source, "class Base") + 1,
            body_line(source, "class C(") + 4,
        ]

    def test_receive_hook_is_fine_in_v03(self):
        source = contract(
            """
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                def __receive__(self) -> None:
                    pass

                def __on_bridge__(self) -> None:
                    pass
            """,
            line="v0.3",
        )
        assert structure(source) == []

    def test_receive_hook_is_not_required(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass
            """)
        assert structure(source) == []

    def test_v02_spelling(self):
        source = contract(
            """
            class C(gl.Contract):
                def __init__(self):
                    pass

                @gl.public.write.payable
                def m(self, *args) -> None:
                    pass
            """,
            line="v0.2",
        )
        assert codes(structure(source)) == ["E021"]


class TestStorage:
    def test_valid_v04_storage(self):
        source = contract("""
            import typing

            @gl.storage.allow
            class Item:
                n: u64
                names: gl.storage.DynArray[str]

            class C(gl.contract.Contract):
                by_id: gl.storage.TreeMap[u64, Item]
                by_addr: gl.storage.TreeMap[Address, gl.storage.Array[u8, typing.Literal[4]]]
                big: bigint
                blob: gl.storage.Pickled[dict]

                def __init__(self):
                    pass
            """)
        assert structure(source) == []

    def test_tree_map_keys_need_only_be_storable(self):
        source = contract("""
            @gl.storage.allow
            class Key:
                n: u64

                def __lt__(self, other: "Key") -> bool:
                    return self.n < other.n

            class C(gl.contract.Contract):
                a: gl.storage.TreeMap[Key, str]
                b: gl.storage.TreeMap[bigint, str]
                c: gl.storage.TreeMap[bytes, str]
                d: gl.storage.TreeMap[i32, gl.storage.TreeMap[Address, u8]]

                def __init__(self):
                    pass
            """)
        assert structure(source) == []

    def test_bare_allow_import(self):
        source = contract("""
            from genlayer.storage import allow

            @allow
            class Item:
                n: u64

            class C(gl.contract.Contract):
                items: gl.storage.DynArray[Item]

                def __init__(self):
                    pass
            """)
        assert structure(source) == []

    def test_missing_allow(self):
        source = contract("""
            from dataclasses import dataclass

            @dataclass
            class Item:
                n: u64

            class C(gl.contract.Contract):
                items: gl.storage.DynArray[Item]
                by_key: gl.storage.TreeMap[str, Item]

                def __init__(self):
                    pass
            """)
        warnings = structure(source)
        assert codes(warnings) == ["E014"]
        assert warnings[0].line == body_line(source, "class Item")
        assert "@allow" in warnings[0].msg

    def test_inherited_allow(self):
        source = contract("""
            @gl.storage.allow
            class Base:
                n: u64

            class Item(Base):
                m: u64

            class C(gl.contract.Contract):
                item: Item

                def __init__(self):
                    pass
            """)
        assert structure(source) == []

    @pytest.mark.parametrize(
        ("annotation", "code", "sdk_words"),
        [
            ("int", "E015", "use `bigint` or one of sized integers"),
            ("list[str]", "E016", "use `DynArray` instead of a list"),
            ("dict[str, str]", "E016", "use `TreeMap` instead of a dict"),
            ("gl.storage.TreeMap[str, int]", "E015", "sized integers"),
            ("gl.storage.DynArray[list[u8]]", "E016", "DynArray"),
        ],
    )
    def test_builtin_types_the_sdk_rejects(self, annotation, code, sdk_words):
        source = contract(f"""
            class C(gl.contract.Contract):
                f: {annotation}

                def __init__(self):
                    pass
            """)
        warnings = structure(source)
        assert codes(warnings) == [code]
        assert sdk_words in warnings[0].msg

    def test_nested_struct_fields(self):
        source = contract("""
            @gl.storage.allow
            class Item:
                n: int

            class C(gl.contract.Contract):
                item: Item

                def __init__(self):
                    pass
            """)
        warnings = structure(source)
        assert codes(warnings) == ["E015"]
        assert warnings[0].line == body_line(source, "n: int")

    def test_v03_storage(self):
        source = contract(
            """
            @gl.storage.allow
            class Item:
                n: u64

            class C(gl.contract.Contract):
                m: gl.storage.TreeMap[u64, Item]
                bad: int

                def __init__(self):
                    pass
            """,
            line="v0.3",
        )
        assert codes(structure(source)) == ["E015"]

    def test_v02_storage(self):
        source = contract(
            """
            class Item:
                n: u64

            class C(gl.Contract):
                m: TreeMap[str, Item]
                bad: int

                def __init__(self):
                    pass
            """,
            line="v0.2",
        )
        warnings = structure(source)
        assert sorted(codes(warnings)) == ["E014", "E015"]
        assert "allow_storage" in next(w.msg for w in warnings if w.code == "E014")

    def test_v02_allow_storage_after_a_submodule_import(self):
        # importing a submodule first must still run its parent packages first, or the cycle in the
        # v0.2 storage package leaves `allow_storage` undefined
        source = HEADERS["v0.2"].replace(
            "from genlayer import *",
            "import genlayer.py.storage._internal.generate\nfrom genlayer import *",
        ) + textwrap.dedent(
            """
            from dataclasses import dataclass

            @allow_storage
            @dataclass
            class Item:
                n: u64

            class C(gl.Contract):
                m: TreeMap[str, Item]

                def __init__(self):
                    pass
            """
        )
        assert structure(source) == []


class TestContracts:
    def test_two_contracts(self):
        source = contract("""
            class A(gl.contract.Contract):
                def __init__(self):
                    pass

            class B(gl.contract.Contract):
                def __init__(self):
                    pass
            """)
        assert codes(structure(source)) == ["E011"]

    def test_unrelated_class_named_contract(self):
        source = contract("""
            class Contract:
                pass

            class C(Contract):
                @gl.public.write
                def __init__(self):
                    pass
            """)
        assert structure(source) == []


class TestHeader:
    def test_missing_header(self):
        warnings = structure("import genlayer as gl\n")
        assert codes(warnings) == ["W010"]

    def test_multi_runner_counts(self):
        source = '# v0.4.0\n# { "Depends": "py-genlayer-multi:test" }\nimport genlayer as gl\n'
        assert structure(source) == []

    def test_missing_version_line(self):
        warnings = structure('# { "Depends": "py-genlayer:test" }\nimport genlayer as gl\n')
        assert codes(warnings) == ["W010"]
        assert "version line" in warnings[0].msg
        assert "v0.4.0" in warnings[0].msg

    @pytest.mark.parametrize("version", ["v0.4", "v0.4.x", "v0.0.0", "v70000.0.0"])
    def test_malformed_version_line(self, version):
        warnings = structure(
            f'# {version}\n# {{ "Depends": "py-genlayer:test" }}\nimport genlayer as gl\n'
        )
        assert codes(warnings) == ["E028"]

    def test_other_runner_only(self):
        source = (
            '# v0.4.0\n# { "Depends": "py-lib-genlayer-embeddings:test" }\nimport genlayer as gl\n'
        )
        assert codes(structure(source)) == ["W011"]


def test_multi_file_lint_reads_runner_json(tmp_path):
    import json

    from genvm_linter.lint.linter import lint_contract

    (tmp_path / "__init__.py").write_text(
        "import genlayer as gl\n\nclass C(gl.contract.Contract):\n    x: int\n\n    def __init__(self):\n        pass\n"
    )
    (tmp_path / "runner.json").write_text(json.dumps({"Depends": "py-genlayer-multi:test"}))
    (tmp_path / "version").write_text("v0.4.0")
    result = lint_contract(tmp_path)
    assert [w["code"] for w in result.warnings] == ["E015"]


class TestMultiFileContractApi:
    """The public check functions take the SDK from a multi-file contract's version and runner.json."""

    # v0.4 names: v0.2 has no `gl.contract`, and v0.4 rejects `__receive__`
    SOURCE = (
        "import genlayer as gl\n\n"
        "class C(gl.contract.Contract):\n"
        "    def __init__(self):\n"
        "        pass\n\n"
        "    def __receive__(self):\n"
        "        pass\n"
    )

    def _contract(self, tmp_path, version: str, runner: str = "py-genlayer-multi:test"):
        import json

        from genvm_linter.contract_input import read_contract

        (tmp_path / "__init__.py").write_text(self.SOURCE)
        (tmp_path / "runner.json").write_text(json.dumps({"Depends": runner}))
        (tmp_path / "version").write_text(version)
        return read_contract(tmp_path)

    def test_check_structure_uses_the_version_file(self, tmp_path):
        v02 = self._contract(tmp_path, "v0.2.16")
        assert "E019" not in codes(check_structure(self.SOURCE, contract=v02))
        v04 = self._contract(tmp_path, "v0.4.0")
        assert "E019" in codes(check_structure(self.SOURCE, contract=v04))

    def test_check_safety_uses_the_version_file(self, tmp_path):
        from genvm_linter.lint.safety import check_safety

        v02 = self._contract(tmp_path, "v0.2.16")
        assert "E030" in codes(check_safety(self.SOURCE, contract=v02))
        v04 = self._contract(tmp_path, "v0.4.0")
        assert "E030" not in codes(check_safety(self.SOURCE, contract=v04))

    def test_w011_names_runner_json(self, tmp_path):
        multi = self._contract(tmp_path, "v0.4.0", runner="py-lib-x:test")
        (warning,) = [w for w in check_structure(self.SOURCE, contract=multi) if w.code == "W011"]
        assert "runner.json" in warning.msg
