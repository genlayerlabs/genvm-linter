"""Offline SDK fixtures: the GenLayer standard library of each GenVM line, as shipped in its runner."""

import tarfile
from pathlib import Path

import pytest

from genvm_linter.contract_input import ContractInput
from genvm_linter.lint import safety, sdk_analysis, sdk_source, structure
from genvm_linter.lint.sdk_source import SdkSource

FIXTURES = Path(__file__).parent / "fixtures" / "sdk"
LINES = ("v0.4", "v0.3", "v0.2")


def fixture_hash(line: str) -> str:
    """A `py-genlayer` hash that stands for the runner of line's fixture SDK."""
    return f"fixture-{line}"


@pytest.fixture(scope="session")
def sdk_roots(tmp_path_factory) -> dict[str, SdkSource]:
    roots: dict[str, SdkSource] = {}
    for line in LINES:
        root = tmp_path_factory.mktemp(f"sdk-{line}")
        with tarfile.open(FIXTURES / f"{line}.tar.xz") as archive:
            archive.extractall(root, filter="data")
        roots[line] = SdkSource((root,))
    return roots


def line_of(contract: ContractInput) -> str:
    """The fixture `select_line` would pick if a release shipped exactly these lines."""
    parts = contract.version_parts()
    if parts is not None and parts[:2] >= (0, 2):
        return f"v{parts[0]}.{parts[1]}"
    for runner in ("py-genlayer", "py-genlayer-multi"):
        for line in LINES:
            if contract.dependencies.get(runner) == fixture_hash(line):
                return line
    return "v0.4" if parts is None else "v0.2"


@pytest.fixture(autouse=True)
def offline_sdk(monkeypatch, sdk_roots):
    """Resolve every contract to a fixture SDK by its version line, else its runner hash, else v0.4."""

    def resolve(contract, progress_callback=None):
        del progress_callback
        line = line_of(contract)
        if line not in sdk_roots:
            raise sdk_source.SdkUnavailable(
                f"no fixture for {line}", [("E028", f"{line} unshipped")]
            )
        return sdk_roots[line], []

    monkeypatch.setattr(sdk_source, "resolve_sdk", resolve)
    return sdk_roots


@pytest.fixture(autouse=True)
def analysis_never_crashes(monkeypatch):
    """Lint turns an interpreter crash into W100, which a test checking only some codes would miss."""
    real = sdk_analysis.analyze

    def analyze(source, sdk):
        analysis = real(source, sdk)
        assert "stopped on" not in (analysis.incomplete or ""), analysis.incomplete
        return analysis

    for module in (safety, structure):
        monkeypatch.setattr(module, "analyze", analyze)
