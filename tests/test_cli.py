"""The CLI's human output."""

import pytest
from click.testing import CliRunner

from genvm_linter import cli
from genvm_linter.lint import sdk_source

from .contracts import contract

SOURCE = contract("""
    class C(gl.contract.Contract):
        def __init__(self):
            pass
    """)


@pytest.fixture
def contract_file(tmp_path):
    path = tmp_path / "c.py"
    path.write_text(SOURCE)
    return path


def test_lint_prints_no_blank_line_without_a_download(contract_file):
    result = CliRunner().invoke(cli.main, ["lint", str(contract_file)])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("✓")


def test_lint_ends_the_progress_line(monkeypatch, contract_file):
    real = sdk_source.resolve_sdk

    def downloading(contract, progress_callback=None):
        assert progress_callback is not None
        progress_callback(1, 2)
        progress_callback(2, 2)
        return real(contract)

    monkeypatch.setattr(sdk_source, "resolve_sdk", downloading)
    result = CliRunner().invoke(cli.main, ["lint", str(contract_file)])
    assert result.exit_code == 0, result.output
    progress, _, rest = result.output.partition("\n")
    assert "(100%)" in progress
    assert rest.startswith("✓")


@pytest.mark.parametrize(
    ("name", "payload"),
    [("c.zip", b"not a zip"), ("c.py", b"# v0.4.0\nx = '\xff'\n")],
)
def test_lint_reports_an_unreadable_contract(tmp_path, name, payload):
    import json

    path = tmp_path / name
    path.write_bytes(payload)
    result = CliRunner().invoke(cli.main, ["lint", "--json", str(path)])
    assert result.exit_code == 1, result.output
    output = json.loads(result.output)
    assert output["ok"] is False
    assert [w["code"] for w in output["warnings"]] == ["E101"]


def _corrupt_zip(path):
    import zipfile

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("contract/__init__.py", "x = 1\n" * 50)
        out.writestr("runner.json", "{}")
    data = bytearray(path.read_bytes())
    start = 30 + len("contract/__init__.py")
    data[start : start + 8] = b"\xff" * 8
    path.write_bytes(bytes(data))


@pytest.mark.parametrize("command", ["lint", "validate"])
def test_a_corrupt_zip_is_an_error_not_a_crash(tmp_path, command):
    import json

    path = tmp_path / "c.zip"
    _corrupt_zip(path)
    result = CliRunner().invoke(cli.main, [command, "--json", str(path)])
    assert isinstance(result.exception, SystemExit), result.output
    output = json.loads(result.output)
    assert output["ok"] is False
    errors = output.get("warnings", output.get("errors"))
    assert [e["code"] for e in errors] == ["E101" if command == "lint" else "E104"]
