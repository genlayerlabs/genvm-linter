"""Unit tests for SDK layout compatibility."""

import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from genvm_linter.validate import artifacts, sdk_loader


def _package(name: str) -> ModuleType:
    package = ModuleType(name)
    package.__path__ = []
    return package


def _clear_genlayer_modules(monkeypatch):
    for name in list(sys.modules):
        if name == "genlayer" or name.startswith("genlayer."):
            monkeypatch.delitem(sys.modules, name)


def _make_usable_prebuilt_root(tmp_path: Path) -> Path:
    root = tmp_path / "genvm"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "genvm-modules").write_bytes(b"")
    (root / "runners").mkdir()
    return root


def _write_runner_tar(
    root: Path,
    runner_type: str,
    runner_hash: str,
    files: dict[str, bytes],
    *,
    legacy_version: str | None = None,
) -> Path:
    if legacy_version is None:
        tar_path = root / "runners" / runner_type / runner_hash[:2] / f"{runner_hash[2:]}.tar"
    else:
        tar_path = (
            root
            / "executor"
            / legacy_version
            / "legacy-runners"
            / runner_type
            / runner_hash[:2]
            / f"{runner_hash[2:]}.tar"
        )
    tar_path.parent.mkdir(parents=True, exist_ok=True)

    with tarfile.open(tar_path, mode="w") as runner_tar:
        for name, payload in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            runner_tar.addfile(member, io.BytesIO(payload))
    return tar_path


def _write_runner_zip(
    root: Path,
    runner_type: str,
    runner_hash: str,
    files: dict[str, bytes],
) -> Path:
    zip_path = root / "runners" / runner_type / runner_hash[:2] / f"{runner_hash[2:]}.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, mode="w") as runner_zip:
        for name, payload in files.items():
            runner_zip.writestr(name, payload)
    return zip_path


def _write_sdk_runners(
    root: Path,
    *,
    legacy_version: str | None = None,
) -> tuple[str, str]:
    genlayer_hash = "abgenlayerhash"
    std_hash = "cdstdlibhash"
    runner_manifest = {
        "Seq": [{"Depends": f"py-lib-genlayer-std:{std_hash}"}],
    }
    _write_runner_tar(
        root,
        "py-genlayer",
        genlayer_hash,
        {"runner.json": json.dumps(runner_manifest).encode()},
        legacy_version=legacy_version,
    )
    _write_runner_tar(
        root,
        "py-lib-genlayer-std",
        std_hash,
        {"src/genlayer/__init__.py": b""},
        legacy_version=legacy_version,
    )
    return genlayer_hash, std_hash


def _clear_source_environment(monkeypatch) -> None:
    for env_var in (
        artifacts.GENVM_SOURCE_MODE_ENV,
        artifacts.GENVM_PREBUILT_DIR_ENV,
        artifacts.GENVMROOT_ENV,
    ):
        monkeypatch.delenv(env_var, raising=False)


def test_prebuilt_tree_is_preferred_and_resolves_sdk(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    root = _make_usable_prebuilt_root(tmp_path)
    genlayer_hash, std_hash = _write_sdk_runners(root)
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(root))
    monkeypatch.setattr(artifacts, "CACHE_DIR", tmp_path / "cache")

    def _fail_download(*args, **kwargs):
        raise AssertionError("a usable prebuilt tree must prevent release download")

    monkeypatch.setattr(artifacts, "download_artifacts", _fail_download)

    artifact_path = artifacts.resolve_artifact_source()
    sdk_paths, notes = sdk_loader.extract_sdk_paths(
        artifact_path,
        {"py-genlayer": genlayer_hash},
    )

    assert artifact_path == root
    assert notes == []
    assert sdk_paths == [
        tmp_path / "cache" / "extracted" / "prebuilt" / "py-lib-genlayer-std" / std_hash
    ]
    assert (sdk_paths[0] / "src" / "genlayer" / "__init__.py").is_file()


def test_prebuilt_zip_layout_resolves_transitive_sdk(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    root = _make_usable_prebuilt_root(tmp_path)
    genlayer_hash = "5jgenlayerhash"
    std_hash = "kzstdlibhash"
    runner_manifest = {
        "Seq": [{"Depends": f"py-lib-genlayer-std:{std_hash}"}],
    }
    _write_runner_zip(
        root,
        "py-genlayer",
        genlayer_hash,
        {"runner.json": json.dumps(runner_manifest).encode()},
    )
    _write_runner_zip(
        root,
        "py-lib-genlayer-std",
        std_hash,
        {"genlayer/__init__.py": b""},
    )
    monkeypatch.setenv(artifacts.GENVM_SOURCE_MODE_ENV, "prebuilt")
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(root))
    monkeypatch.setattr(artifacts, "CACHE_DIR", tmp_path / "cache")

    artifact_path = artifacts.resolve_artifact_source()
    sdk_paths, notes = sdk_loader.extract_sdk_paths(
        artifact_path,
        {"py-genlayer": genlayer_hash},
    )

    assert artifact_path == root
    assert notes == []
    assert sdk_paths[0].name == std_hash
    assert (sdk_paths[0] / "genlayer" / "__init__.py").is_file()


def _depends(*deps: str) -> dict[str, bytes]:
    manifest = {"Seq": [{"Depends": dep} for dep in deps]}
    return {"runner.json": json.dumps(manifest).encode()}


def _write_two_line_tree(root: Path) -> None:
    """A v0.2.17 legacy line and a v0.4.0 line, each with its own index."""
    legacy = {
        "py-genlayer": {
            "1aold": _depends("py-lib-genlayer-std:1cstd", "cpython:1zpy"),
            "1blegacy": _depends("py-lib-genlayer-std:1cstd", "cpython:1zpy"),
        },
        "py-lib-genlayer-std": {"1cstd": {"src/genlayer/__init__.py": b""}},
        "py-lib-genlayer-embeddings": {"1demb": _depends("py-lib-protobuf:1eproto")},
        "py-lib-protobuf": {"1eproto": {"google/__init__.py": b""}},
    }
    current = {
        "py-genlayer": {"kzcurrent": _depends("py-lib-genlayer-std:0vstd")},
        "py-genlayer-multi": {"ysmulti": _depends("py-lib-genlayer-std:0vstd")},
        "py-lib-genlayer-std": {"0vstd": {"genlayer/__init__.py": b""}},
        "py-lib-genlayer-embeddings": {"hqemb": _depends("py-lib-protobuf:g6proto")},
        "py-lib-protobuf": {"g6proto": {"google/__init__.py": b""}},
    }
    for runner_type, versions in current.items():
        for runner_hash, files in versions.items():
            _write_runner_zip(root, runner_type, runner_hash, files)
    for runner_type, versions in legacy.items():
        for runner_hash, files in versions.items():
            _write_runner_tar(root, runner_type, runner_hash, files, legacy_version="v0.2.17")

    legacy_data = root / "executor" / "v0.2.17" / "data"
    legacy_data.mkdir(parents=True)
    (legacy_data / "all.json").write_text(
        json.dumps({name: list(versions) for name, versions in legacy.items()})
    )
    (legacy_data / "latest.json").write_text(
        json.dumps({name: list(versions)[-1] for name, versions in legacy.items()})
    )
    current_data = root / "executor" / "v0.4.0" / "data"
    current_data.mkdir(parents=True)
    (current_data / "all.json").write_text(
        json.dumps(
            {
                name: {"latest": list(versions)[-1], "versions": {key: {} for key in versions}}
                for name, versions in current.items()
            }
        )
    )


@pytest.fixture
def two_line_tree(monkeypatch, tmp_path) -> Path:
    root = _make_usable_prebuilt_root(tmp_path)
    _write_two_line_tree(root)
    monkeypatch.setattr(artifacts, "CACHE_DIR", tmp_path / "cache")
    return root


def test_legacy_contract_resolves_its_own_line_transitively(two_line_tree):
    sdk_paths, notes = sdk_loader.extract_sdk_paths(
        two_line_tree,
        {"py-genlayer": "1aold", "py-lib-genlayer-embeddings": "latest"},
    )

    assert sorted(path.name for path in sdk_paths) == ["1cstd", "1demb", "1eproto"]
    assert len(notes) == 2
    assert "newer runner is available in executor v0.2.17 (1blegacy)" in notes[0]
    assert "belongs to executor v0.2.17; executor v0.4.0 ships kzcurrent" in notes[1]


def test_latest_legacy_runner_is_not_reported_as_outdated_within_its_line(two_line_tree):
    _paths, notes = sdk_loader.extract_sdk_paths(two_line_tree, {"py-genlayer": "1blegacy"})

    assert len(notes) == 1
    assert "belongs to executor v0.2.17" in notes[0]


@pytest.mark.parametrize("dependencies", [{}, {"py-genlayer": "latest"}, {"py-genlayer": "test"}])
def test_unpinned_contract_uses_the_newest_line(two_line_tree, dependencies):
    sdk_paths, notes = sdk_loader.extract_sdk_paths(two_line_tree, dependencies)

    assert [path.name for path in sdk_paths] == ["0vstd"]
    assert notes == []


def test_multi_file_runner_resolves_its_sdk(two_line_tree):
    sdk_paths, notes = sdk_loader.extract_sdk_paths(
        two_line_tree,
        {"py-genlayer-multi": "ysmulti", "py-lib-genlayer-embeddings": "hqemb"},
    )

    assert sorted(path.name for path in sdk_paths) == ["0vstd", "g6proto", "hqemb"]
    assert notes == []


def test_header_library_wins_over_the_runner_dependency(two_line_tree):
    sdk_paths, notes = sdk_loader.extract_sdk_paths(
        two_line_tree,
        {"py-genlayer": "kzcurrent", "py-lib-genlayer-std": "1cstd"},
    )

    assert [path.name for path in sdk_paths] == ["1cstd"]
    assert notes[-1] == (
        "py-lib-genlayer-std: using 1cstd, ignoring 0vstd that a dependency asks for"
    )


@pytest.mark.parametrize("index", ['{"py-genlayer": {"versions": null}}', "[]", "{"])
def test_malformed_index_falls_back_to_layout_without_notes(two_line_tree, capsys, index):
    (two_line_tree / "executor" / "v0.4.0" / "data" / "all.json").write_text(index)

    sdk_paths, notes = sdk_loader.extract_sdk_paths(two_line_tree, {"py-genlayer": "1aold"})

    assert [path.name for path in sdk_paths] == ["1cstd"]
    assert notes == []
    assert "ignoring unreadable runner indexes" in capsys.readouterr().err


def test_runner_without_std_dependency_is_rejected(two_line_tree):
    _write_runner_zip(two_line_tree, "py-genlayer", "kzbroken", _depends("cpython:1zpy"))

    with pytest.raises(RuntimeError, match="py-genlayer:kzbroken doesn't depend on"):
        sdk_loader.extract_sdk_paths(two_line_tree, {"py-genlayer": "kzbroken"})


def test_explicit_broken_prebuilt_tree_hard_fails(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    broken_root = tmp_path / "incomplete-genvm"
    broken_root.mkdir()
    monkeypatch.setenv(artifacts.GENVM_SOURCE_MODE_ENV, "prebuilt")
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(broken_root))

    def _fail_download(*args, **kwargs):
        raise AssertionError("explicit prebuilt mode must never fall back to release")

    monkeypatch.setattr(artifacts, "download_artifacts", _fail_download)

    with pytest.raises(RuntimeError, match=r"GENVM_SOURCE_MODE=prebuilt.*unusable"):
        artifacts.resolve_artifact_source()


def test_auto_mode_without_tree_downloads_release(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    bundle = tmp_path / "bundle.tar.xz"
    calls = []

    def _download(version=None, progress_callback=None):
        calls.append((version, progress_callback))
        return bundle

    monkeypatch.setattr(artifacts, "download_artifacts", _download)

    assert artifacts.resolve_artifact_source() == bundle
    assert calls == [(None, None)]


def test_prebuilt_legacy_layout_resolves_sdk(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    root = _make_usable_prebuilt_root(tmp_path)
    genlayer_hash, std_hash = _write_sdk_runners(
        root,
        legacy_version="v0.2.17",
    )
    monkeypatch.setenv(artifacts.GENVM_SOURCE_MODE_ENV, "prebuilt")
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(root))
    monkeypatch.setattr(artifacts, "CACHE_DIR", tmp_path / "cache")

    artifact_path = artifacts.resolve_artifact_source()
    sdk_paths, _notes = sdk_loader.extract_sdk_paths(
        artifact_path,
        {"py-genlayer": genlayer_hash},
    )

    assert artifact_path == root
    assert sdk_paths[0].name == std_hash
    assert (sdk_paths[0] / "src" / "genlayer" / "__init__.py").is_file()


def test_genvmroot_is_a_backwards_compatible_prebuilt_alias(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    root = _make_usable_prebuilt_root(tmp_path)
    monkeypatch.setenv(artifacts.GENVMROOT_ENV, str(root))

    assert artifacts.resolve_artifact_source() == root


def test_genvm_prebuilt_dir_takes_precedence_over_genvmroot(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    preferred_root = _make_usable_prebuilt_root(tmp_path / "preferred")
    alias_root = _make_usable_prebuilt_root(tmp_path / "alias")
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(preferred_root))
    monkeypatch.setenv(artifacts.GENVMROOT_ENV, str(alias_root))

    assert artifacts.resolve_artifact_source() == preferred_root


def test_release_mode_ignores_configured_prebuilt_tree(monkeypatch, tmp_path):
    _clear_source_environment(monkeypatch)
    root = _make_usable_prebuilt_root(tmp_path)
    bundle = tmp_path / "bundle.tar.xz"
    monkeypatch.setenv(artifacts.GENVM_SOURCE_MODE_ENV, "release")
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(root))
    monkeypatch.setattr(
        artifacts,
        "download_artifacts",
        lambda version=None, progress_callback=None: bundle,
    )

    assert artifacts.resolve_artifact_source() == bundle


def test_import_get_schema_prefers_current_sdk_layout(monkeypatch):
    _clear_genlayer_modules(monkeypatch)

    def expected(contract):
        return {"contract": contract}

    module = ModuleType("genlayer._internal.get_schema")
    monkeypatch.setattr(module, "get_schema", expected, raising=False)
    monkeypatch.setitem(sys.modules, "genlayer", _package("genlayer"))
    monkeypatch.setitem(sys.modules, "genlayer._internal", _package("genlayer._internal"))
    monkeypatch.setitem(sys.modules, "genlayer._internal.get_schema", module)

    assert sdk_loader._import_get_schema() is expected


def test_import_get_schema_falls_back_to_legacy_sdk_layout(monkeypatch):
    _clear_genlayer_modules(monkeypatch)

    def expected(contract):
        return {"contract": contract}

    module = ModuleType("genlayer.py.get_schema")
    monkeypatch.setattr(module, "get_schema", expected, raising=False)
    monkeypatch.setitem(sys.modules, "genlayer", _package("genlayer"))
    monkeypatch.setitem(sys.modules, "genlayer.py", _package("genlayer.py"))
    monkeypatch.setitem(sys.modules, "genlayer.py.get_schema", module)

    assert sdk_loader._import_get_schema() is expected


def test_broken_new_sdk_is_not_masked_by_legacy_fallback(monkeypatch):
    """A new-layout SDK whose own imports are broken must surface that error.

    Falling back to the legacy path here would hide a genuinely broken SDK
    behind a confusing 'no module named genlayer.py' error.
    """
    _clear_genlayer_modules(monkeypatch)

    genlayer = _package("genlayer")
    internal = _package("genlayer._internal")

    def _explode():
        raise ModuleNotFoundError(
            "No module named 'genlayer._internal.calldata'",
            name="genlayer._internal.calldata",
        )

    monkeypatch.setitem(sys.modules, "genlayer", genlayer)
    monkeypatch.setitem(sys.modules, "genlayer._internal", internal)
    # Importing the module raises a ModuleNotFoundError for a DIFFERENT module.
    monkeypatch.setitem(sys.modules, "genlayer._internal.get_schema", None)

    def _fake_import(name, *args, **kwargs):
        if name == "genlayer._internal.get_schema":
            _explode()
        raise AssertionError(f"legacy fallback must not be reached (tried {name})")

    monkeypatch.setattr("builtins.__import__", _fake_import)

    try:
        sdk_loader._import_get_schema()
    except ModuleNotFoundError as exc:
        assert exc.name == "genlayer._internal.calldata"
    else:
        raise AssertionError("expected the underlying ModuleNotFoundError to propagate")


def test_generate_stubs_unpacks_extract_sdk_paths(monkeypatch, tmp_path):
    """extract_sdk_paths returns (paths, notes).

    stubs.py used to bind the whole tuple, so `sdk_paths[0]` was the list and
    `sdk_path / "src"` raised TypeError -- and the `if not sdk_paths` guard
    above it could never fire, because a 2-tuple is always truthy.
    """
    from genvm_linter import stubs

    sdk_dir = tmp_path / "sdk"
    (sdk_dir / "src" / "genlayer").mkdir(parents=True)

    monkeypatch.setattr(stubs, "get_latest_version", lambda: "v0.6.0-rc1")
    monkeypatch.setattr(stubs, "download_artifacts", lambda *a, **k: tmp_path / "bundle.tar.xz")
    monkeypatch.setattr(sdk_loader, "extract_sdk_paths", lambda *a, **k: ([sdk_dir], ["a note"]))

    # Only assert we get past the unpacking/path arithmetic without a TypeError.
    try:
        stubs.generate_stubs(output_path=tmp_path / "out")
    except TypeError as exc:  # pragma: no cover - this is the regression
        raise AssertionError(f"stub generation still mishandles the tuple: {exc}") from exc
    except Exception:
        pass


# ======== sys.path / sys.modules leak regression tests ========


def test_load_sdk_restores_sys_path(monkeypatch, tmp_path):
    """load_sdk must not leave SDK paths in sys.path.

    Each call inserted SDK src dirs at the front of sys.path and never removed
    them, so a long-running process (VS Code extension, programmatic loops)
    accumulated one set of paths per validation -- unbounded growth, and a prior
    SDK version could shadow the current one. After the fix, sys.path is
    restored to its original length once the import completes.
    """
    _clear_genlayer_modules(monkeypatch)

    sdk_dir = tmp_path / "sdk"
    (sdk_dir / "src" / "genlayer").mkdir(parents=True)
    (sdk_dir / "src" / "genlayer" / "__init__.py").write_text("")

    # parse_contract_header reads the contract file, so it must exist.
    contract = tmp_path / "contract.py"
    contract.write_text('# { "Depends": "py-genlayer:test" }\n')

    monkeypatch.setattr(sdk_loader, "resolve_artifact_source", lambda **k: tmp_path)
    monkeypatch.setattr(
        sdk_loader,
        "extract_sdk_paths",
        lambda *a, **k: ([sdk_dir], []),
    )
    monkeypatch.setattr(sdk_loader, "setup_wasi_mocks", lambda: None)
    # Stub the schema import so the test focuses on path handling, not the
    # real SDK import (which _clear_genlayer_modules would invalidate anyway).
    monkeypatch.setattr(sdk_loader, "_import_get_schema", lambda: (lambda cls: {}))

    path_before = list(sys.path)
    sdk_loader.load_sdk(contract)
    assert sys.path == path_before, "load_sdk leaked SDK paths into sys.path"


def test_load_sdk_clears_stale_genlayer_modules(monkeypatch, tmp_path):
    """load_sdk must evict cached genlayer.* modules before re-importing.

    Python returns a module from sys.modules without consulting sys.path, so a
    second load_sdk call with a different SDK version would silently reuse the
    first call's modules unless they are cleared first.
    """
    stale = ModuleType("genlayer")
    stale.__version__ = "stale"
    monkeypatch.setitem(sys.modules, "genlayer", stale)
    monkeypatch.setitem(sys.modules, "genlayer._internal", ModuleType("genlayer._internal"))

    sdk_dir = tmp_path / "sdk"
    (sdk_dir / "src" / "genlayer").mkdir(parents=True)
    (sdk_dir / "src" / "genlayer" / "__init__.py").write_text("")

    # parse_contract_header reads the contract file, so it must exist.
    contract = tmp_path / "contract.py"
    contract.write_text('# { "Depends": "py-genlayer:test" }\n')

    monkeypatch.setattr(sdk_loader, "resolve_artifact_source", lambda **k: tmp_path)
    monkeypatch.setattr(
        sdk_loader,
        "extract_sdk_paths",
        lambda *a, **k: ([sdk_dir], []),
    )
    monkeypatch.setattr(sdk_loader, "setup_wasi_mocks", lambda: None)
    monkeypatch.setattr(sdk_loader, "_import_get_schema", lambda: (lambda cls: {}))

    sdk_loader.load_sdk(contract)

    # The stale "genlayer" entry must have been removed so a fresh import could
    # take effect; it must not still be the `stale` object.
    assert sys.modules.get("genlayer") is not stale, (
        "load_sdk did not clear the stale genlayer module from sys.modules"
    )


def test_load_contract_module_does_not_leak_sys_modules(monkeypatch, tmp_path):
    """load_contract_module must remove its 'contract' sys.modules entry.

    A leftover entry leaks the previous contract's code into the next
    validate_contract call in the same process and can shadow the new module.
    """
    contract = tmp_path / "contract_a.py"
    contract.write_text("VALUE = 'a'\n")

    module = sdk_loader.load_contract_module(contract)
    assert module.VALUE == "a"
    # The entry must be gone after load returns.
    assert "contract" not in sys.modules, (
        "load_contract_module leaked a 'contract' entry into sys.modules"
    )

