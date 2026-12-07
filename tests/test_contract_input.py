"""Reading a contract's runner and GenVM version, single-file and multi-file."""

import json
import zipfile

import pytest

from genvm_linter.contract_input import from_source, read_contract

RUNNER = json.dumps({"Depends": "py-genlayer-multi:test"})


def test_single_file_version_line():
    contract = from_source('# v0.4.0\n# { "Depends": "py-genlayer:abc" }\nx = 1\n')
    assert contract.version == "v0.4.0"
    assert contract.version_parts() == (0, 4, 0)
    assert contract.dependencies == {"py-genlayer": "abc"}
    assert contract.has_header


def test_single_file_without_version():
    contract = from_source('# { "Depends": "py-genlayer:abc" }\nx = 1\n')
    assert contract.version is None
    assert contract.dependencies == {"py-genlayer": "abc"}


@pytest.mark.parametrize("line", ["v0.4.0-rc1", " v0.4.0", "0.4.0"])
def test_version_formats_genvm_accepts(line):
    source = f'#{line}\n# {{ "Depends": "py-genlayer:abc" }}\n'
    contract = from_source(source)
    if line.strip().startswith("v"):
        assert contract.version_parts() == (0, 4, 0)
    else:
        assert contract.version is None


def test_multi_file_directory(tmp_path):
    (tmp_path / "__init__.py").write_text('# { "Depends": "py-genlayer:ignored" }\nx = 1\n')
    (tmp_path / "runner.json").write_text(RUNNER)
    (tmp_path / "version").write_text("v0.4.0\n")
    for path in (tmp_path, tmp_path / "__init__.py"):
        contract = read_contract(path)
        assert contract.multi_file
        assert contract.version_parts() == (0, 4, 0)
        assert contract.dependencies == {"py-genlayer-multi": "test"}
        assert contract.source.endswith("x = 1\n")


def test_multi_file_zip(tmp_path):
    archive = tmp_path / "contract.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("contract/__init__.py", "x = 1\n")
        out.writestr("runner.json", RUNNER)
    contract = read_contract(archive)
    assert contract.multi_file
    assert contract.version is None
    assert contract.dependencies == {"py-genlayer-multi": "test"}


@pytest.mark.parametrize(
    ("version_member", "expected"),
    [("version", (0, 4, 0)), ("contract/version", None)],
)
def test_zip_version_is_read_at_the_root_only(tmp_path, version_member, expected):
    # GenVM reads `version` from the archive root; packing moves the source directory's `version` there
    archive = tmp_path / "contract.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("contract/__init__.py", "x = 1\n")
        out.writestr("runner.json", RUNNER)
        out.writestr(version_member, "v0.4.0\n")
    assert read_contract(archive).version_parts() == expected


def test_directory_without_runner_json_is_a_single_file_contract(tmp_path):
    (tmp_path / "__init__.py").write_text('# v0.4.0\n# { "Depends": "py-genlayer:abc" }\nx = 1\n')
    contract = read_contract(tmp_path)
    assert not contract.multi_file
    assert contract.version_parts() == (0, 4, 0)
    assert contract.dependencies == {"py-genlayer": "abc"}


@pytest.mark.parametrize("version", ["v0.0.0", "v0.4", "v1.2.x", "v70000.0.0", "v0.4.0-rc1.2"])
def test_versions_genvm_rejects(version):
    assert (
        from_source(f'# {version}\n# {{ "Depends": "py-genlayer:abc" }}\n').version_parts() is None
    )
