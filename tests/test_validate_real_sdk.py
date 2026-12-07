"""Rules the SDK enforces itself are reported by `validate`, which runs the real SDK."""

import sys
from pathlib import Path

import pytest

from genvm_linter.validate import sdk_loader, validator

from .contracts import contract

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="the SDK is Python 3.12 code")


@pytest.fixture
def real_sdk(monkeypatch, sdk_roots):
    (root,) = sdk_roots["v0.4"].roots
    for name in list(sys.modules):
        if name == "genlayer" or name.startswith("genlayer."):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sdk_loader, "resolve_artifact_source", lambda progress_callback=None: root)
    monkeypatch.setattr(
        sdk_loader, "extract_sdk_paths", lambda artifact, deps, version=None: ([Path(root)], [])
    )


def validate(tmp_path, source: str):
    path = tmp_path / "contract.py"
    path.write_text(source)
    return validator.validate_contract(path)


def test_valid_v04_contract(real_sdk, tmp_path):
    result = validate(
        tmp_path,
        contract("""
            class C(gl.contract.Contract):
                by_id: gl.storage.TreeMap[u64, str]

                def __init__(self):
                    pass

                @gl.public.write.min_gas(leader=1, validator=1).payable
                def pay(self) -> None:
                    pass
            """),
    )
    assert result.ok, result.errors
    assert result.schema is not None
    assert result.schema["methods"]["pay"]["payable"] is True


@pytest.mark.parametrize(
    ("body", "words"),
    [
        (
            """
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                def __receive__(self):
                    pass
            """,
            "__receive__",
        ),
        (
            """
            import typing

            class C(gl.contract.Contract):
                a: gl.storage.Array[u8, typing.Literal[-1]]

                def __init__(self):
                    pass
            """,
            "strictly positive",
        ),
        (
            """
            class Key:
                pass

            class C(gl.contract.Contract):
                m: gl.storage.TreeMap[Key, str]

                def __init__(self):
                    pass
            """,
            "allow",
        ),
    ],
)
def test_sdk_rejections(real_sdk, tmp_path, body, words):
    result = validate(tmp_path, contract(body))
    assert not result.ok
    assert words in result.errors[0]["msg"]


def test_contracts_of_both_lines_in_one_process(monkeypatch, sdk_roots, tmp_path):
    for name in list(sys.modules):
        if name == "genlayer" or name.startswith("genlayer."):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(
        sdk_loader, "resolve_artifact_source", lambda progress_callback=None: tmp_path
    )

    def extract(artifact, deps, version=None):
        line = "v0.2" if version is not None and version[:2] == (0, 2) else "v0.4"
        return [Path(root) for root in sdk_roots[line].roots], []

    monkeypatch.setattr(sdk_loader, "extract_sdk_paths", extract)
    v02 = contract(
        """
        class C(gl.Contract):
            m: TreeMap[str, u64]

            def __init__(self):
                pass

            @gl.public.view
            def get(self) -> u64:
                return u64(1)
        """,
        "v0.2",
    )
    v04 = contract("""
        class C(gl.contract.Contract):
            m: gl.storage.TreeMap[str, u64]

            def __init__(self):
                pass

            @gl.public.view
            def get(self) -> u64:
                return u64(1)
        """)
    for name, source in (("a", v02), ("b", v04), ("c", v02)):
        (tmp_path / name).mkdir()
        result = validate(tmp_path / name, source)
        assert result.ok, (name, result.errors)
    sdk_loader.unload_sdk()


def test_multi_file_directory(real_sdk, tmp_path):
    import json

    (tmp_path / "__init__.py").write_text(contract("""
            from .helpers import LIMIT

            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.view
                def limit(self) -> u64:
                    return u64(LIMIT)
            """))
    (tmp_path / "helpers.py").write_text("LIMIT = 3\n")
    (tmp_path / "runner.json").write_text(json.dumps({"Depends": "py-genlayer-multi:test"}))
    (tmp_path / "version").write_text("v0.4.0\n")
    result = validator.validate_contract(tmp_path)
    assert result.ok, result.errors
    assert result.schema is not None
    assert "limit" in result.schema["methods"]


def test_multi_file_zip(real_sdk, tmp_path):
    import json
    import zipfile

    archive = tmp_path / "contract.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr(
            "contract/__init__.py",
            contract("""
                from .helpers import LIMIT

                class C(gl.contract.Contract):
                    def __init__(self):
                        pass

                    @gl.public.view
                    def limit(self) -> u64:
                        return u64(LIMIT)
                """),
        )
        out.writestr("contract/helpers.py", "LIMIT = 3\n")
        out.writestr("runner.json", json.dumps({"Depends": "py-genlayer-multi:test"}))
        out.writestr("version", "v0.4.0\n")
    result = validator.validate_contract(archive)
    assert result.ok, result.errors
    assert result.schema is not None
    assert "limit" in result.schema["methods"]


@pytest.mark.parametrize(
    ("members", "words"),
    [
        ({"../escape.py": "x = 1\n"}, "unsafe"),
        ({"runner.json": "{}"}, "contract/__init__.py"),
    ],
)
def test_zip_without_a_loadable_contract(real_sdk, tmp_path, members, words):
    import zipfile

    archive = tmp_path / "contract.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for name, text in members.items():
            out.writestr(name, text)
    result = validator.validate_contract(archive)
    assert not result.ok
    assert result.errors[0]["code"] == "E104"
    assert words in result.errors[0]["msg"]
    assert not (tmp_path.parent / "escape.py").exists()


def test_not_a_zip(real_sdk, tmp_path):
    archive = tmp_path / "contract.zip"
    archive.write_text("not a zip")
    result = validator.validate_contract(archive)
    assert not result.ok
    assert result.errors[0]["code"] == "E104"
    assert "zip" in result.errors[0]["msg"]
