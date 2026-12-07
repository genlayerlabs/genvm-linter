"""`stubs` writes the real SDK of the release, not hand-written definitions."""

from pathlib import Path

from genvm_linter import stubs
from genvm_linter.validate import sdk_loader


def test_stubs_copy_the_sdk(monkeypatch, tmp_path, sdk_roots):
    (root,) = sdk_roots["v0.4"].roots
    monkeypatch.setattr(
        stubs, "download_artifacts", lambda version, progress_callback=None: tmp_path / "x"
    )
    monkeypatch.setattr(sdk_loader, "extract_sdk_paths", lambda tarball, deps: ([Path(root)], []))
    monkeypatch.setattr(stubs, "CACHE_DIR", tmp_path / "stubs")

    out = stubs.generate_stubs("v0.6.0")

    vm = out / "genlayer" / "vm" / "__init__.pyi"
    assert vm.read_text() == (root / "genlayer" / "vm" / "__init__.py").read_text()
    assert "def run_nondet_default" in vm.read_text()
    assert (out / "VERSION").read_text() == "v0.6.0"


def test_stale_hand_written_stubs_are_replaced(monkeypatch, tmp_path, sdk_roots):
    (root,) = sdk_roots["v0.4"].roots
    monkeypatch.setattr(
        stubs, "download_artifacts", lambda version, progress_callback=None: tmp_path / "x"
    )
    monkeypatch.setattr(sdk_loader, "extract_sdk_paths", lambda tarball, deps: ([Path(root)], []))
    monkeypatch.setattr(stubs, "CACHE_DIR", tmp_path / "stubs")
    old = tmp_path / "stubs" / "v0.6.0" / "genlayer" / "gl"
    old.mkdir(parents=True)
    (old / "__init__.pyi").write_text("def get_contract_at(): ...")

    out = stubs.generate_stubs("v0.6.0")

    assert not (out / "genlayer" / "gl").exists()
    assert (out / "genlayer" / "contract" / "__init__.pyi").is_file()
