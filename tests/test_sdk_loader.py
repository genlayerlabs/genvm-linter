"""Unit tests for SDK layout compatibility."""

import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from genvm_linter.contract_input import ContractInput
from genvm_linter.lint.sdk_source import resolve_sdk as _REAL_RESOLVE_SDK
from genvm_linter.validate import artifacts, sdk_loader
from genvm_linter.validate.catalog import ExecutorLine, RunnerCatalog, version_sort_key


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


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ((0, 2, 16), "1cstd"),
        ((0, 2, 0), "1cstd"),
        ((0, 1, 0), "1cstd"),
        ((0, 0, 1), "1cstd"),
        ((0, 4, 0), "0vstd"),
        ((0, 4, 9), "0vstd"),
        ((0, 3, 0), "0vstd"),
        ((0, 5, 0), "0vstd"),
        (None, "0vstd"),
    ],
)
def test_version_line_picks_the_line_of_unpinned_runners(two_line_tree, version, expected):
    sdk_paths, _notes = sdk_loader.extract_sdk_paths(
        two_line_tree, {"py-genlayer": "latest"}, version
    )

    assert [path.name for path in sdk_paths] == [expected]


@pytest.mark.parametrize(
    ("dependencies", "expected"),
    [
        ({"py-genlayer": "1aold"}, "v0.2.17"),
        ({"py-genlayer": "kzcurrent"}, "v0.4.0"),
        ({"py-genlayer": "latest"}, "v0.4.0"),
        ({}, "v0.4.0"),
    ],
)
def test_without_a_version_the_pinned_runner_picks_the_line(two_line_tree, dependencies, expected):
    catalog = sdk_loader.runner_catalog(two_line_tree)
    line = sdk_loader.select_line(catalog, None, dependencies)
    assert line is not None
    assert line.version == expected


@pytest.mark.parametrize(
    ("version", "dependencies", "expected"),
    [
        ((0, 1, 0), {"py-genlayer": "kzcurrent"}, "v0.4.0"),
        ((0, 0, 1), {"py-genlayer-multi": "ysmulti"}, "v0.4.0"),
        ((0, 1, 0), {"py-genlayer": "1aold"}, "v0.2.17"),
        ((0, 1, 0), {"py-genlayer": "latest"}, "v0.2.17"),
        ((0, 1, 0), {}, "v0.2.17"),
        ((0, 1, 0), {"py-genlayer": "1zunknown"}, "v0.2.17"),
        ((0, 2, 0), {"py-genlayer": "kzcurrent"}, "v0.2.17"),
    ],
)
def test_a_pre_v02_version_takes_the_line_of_its_pinned_runner(
    two_line_tree, version, dependencies, expected
):
    catalog = sdk_loader.runner_catalog(two_line_tree)
    line = sdk_loader.select_line(catalog, version, dependencies)
    assert line is not None
    assert line.version == expected


def _catalog(**lines: dict[str, set[str]]) -> RunnerCatalog:
    """Lines named like `v0_4_0`, each mapping runner types to the hashes it ships."""
    built = [
        ExecutorLine(
            version.replace("_", "."),
            {},
            {runner: frozenset(hashes) for runner, hashes in shipped.items()},
        )
        for version, shipped in lines.items()
    ]
    return RunnerCatalog(
        tuple(sorted(built, key=lambda line: version_sort_key(line.version), reverse=True))
    )


@pytest.mark.parametrize(
    ("dependencies", "expected"),
    [
        # the SDK runner decides over a library only another line ships
        ({"py-lib-x": "only2", "py-genlayer": "only4"}, "v0.4.0"),
        # a hash 2 lines ship takes the newest of them, not the oldest line that ships neither
        ({"py-genlayer": "shared"}, "v0.4.0"),
        # a line of another major is not what Studio would select for a v0.1 contract
        ({"py-genlayer": "major1"}, "v0.2.0"),
        ({"py-lib-x": "only2"}, "v0.2.0"),
    ],
)
def test_the_pinned_runners_of_a_pre_v02_version_pick_a_line_of_its_major(dependencies, expected):
    catalog = _catalog(
        v1_0_0={"py-genlayer": {"major1"}},
        v0_4_0={"py-genlayer": {"only4", "shared"}},
        v0_3_0={"py-genlayer": {"shared"}},
        v0_2_0={"py-genlayer": {"only2"}, "py-lib-x": {"only2"}},
    )
    line = sdk_loader.select_line(catalog, (0, 1, 0), dependencies)
    assert line is not None
    assert line.version == expected


def _contract(version: str | None, **dependencies: str) -> ContractInput:
    return ContractInput(source="", dependencies=dependencies, version=version, has_header=True)


@pytest.mark.parametrize(
    ("version", "runner"),
    [
        ("v0.4.0", "kzcurrent"),
        ("v0.2.17", "1aold"),
        ("v0.1.0", "1aold"),
        ("v0.1.0", "kzcurrent"),
        ("v0.1.0", "1zunknown"),
        (None, "1aold"),
    ],
)
def test_version_diagnostics_accepts_runners_of_the_selected_line(two_line_tree, version, runner):
    assert (
        sdk_loader.version_diagnostics(two_line_tree, _contract(version, **{"py-genlayer": runner}))
        == []
    )


def test_version_diagnostics_rejects_a_major_the_release_does_not_ship(two_line_tree):
    ((code, msg),) = sdk_loader.version_diagnostics(two_line_tree, _contract("v1.0.0"))
    assert code == "E028"
    assert "v0.2.17" in msg
    assert "v0.4.0" in msg


@pytest.mark.parametrize("version", ["v0.3.0", "v0.5.0"])
def test_version_diagnostics_warns_of_an_unshipped_minor(two_line_tree, version):
    # GenVM routes by major alone, so the contract runs on the newest line of major 0
    ((code, msg),) = sdk_loader.version_diagnostics(
        two_line_tree, _contract(version, **{"py-genlayer": "kzcurrent"})
    )
    assert code == "W012"
    assert f"`{version}`" in msg
    assert "v0.4.0" in msg


def test_version_diagnostics_leave_a_malformed_version_to_lint(two_line_tree):
    assert sdk_loader.version_diagnostics(two_line_tree, _contract("v0.4")) == []


def test_version_diagnostics_rejects_runners_of_another_line(two_line_tree):
    diagnostics = sdk_loader.version_diagnostics(
        two_line_tree,
        _contract("v0.4.0", **{"py-genlayer": "1aold", "py-lib-genlayer-embeddings": "hqemb"}),
    )
    assert [code for code, _ in diagnostics] == ["E029"]
    assert "py-genlayer:1aold belongs to executor v0.2.17" in diagnostics[0][1].replace("`", "")


def test_version_diagnostics_blame_the_runner_that_selects_a_pre_v02_line(two_line_tree):
    ((code, msg),) = sdk_loader.version_diagnostics(
        two_line_tree,
        _contract("v0.1.0", **{"py-genlayer": "kzcurrent", "py-lib-genlayer-embeddings": "1demb"}),
    )
    assert code == "E029"
    assert msg.endswith("but the other pinned runners select v0.4.0")


def test_an_unshipped_line_skips_sdk_rules(monkeypatch, two_line_tree):
    from genvm_linter.contract_input import from_source
    from genvm_linter.lint import sdk_source
    from genvm_linter.lint.sdk_analysis import sdk_context

    monkeypatch.setattr(sdk_source, "_artifact_source", lambda progress_callback: two_line_tree)
    monkeypatch.setattr(sdk_source, "resolve_sdk", _REAL_RESOLVE_SDK)
    ctx = sdk_context(from_source('# v1.0.0\n# { "Depends": "py-genlayer:latest" }\n'))
    assert ctx.sdk is None
    assert [code for code, _ in ctx.version_diagnostics] == ["E028"]


def test_an_unshipped_minor_is_checked_against_the_newest_line(monkeypatch, two_line_tree):
    from genvm_linter.contract_input import from_source
    from genvm_linter.lint import sdk_source
    from genvm_linter.lint.sdk_analysis import sdk_context

    monkeypatch.setattr(sdk_source, "_artifact_source", lambda progress_callback: two_line_tree)
    monkeypatch.setattr(sdk_source, "resolve_sdk", _REAL_RESOLVE_SDK)
    ctx = sdk_context(from_source('# v0.3.0\n# { "Depends": "py-genlayer:latest" }\n'))
    assert ctx.sdk is not None
    assert [root.name for root in ctx.sdk.roots] == ["0vstd"]
    assert [code for code, _ in ctx.version_diagnostics] == ["W012"]


def _fixture_files(line: str) -> dict[str, bytes]:
    from .conftest import FIXTURES

    with tarfile.open(FIXTURES / f"{line}.tar.xz") as archive:
        return {
            member.name: archive.extractfile(member).read()  # type: ignore[union-attr]
            for member in archive.getmembers()
            if member.isfile()
        }


@pytest.fixture
def fixture_release(monkeypatch, tmp_path) -> Path:
    """A prebuilt GenVM tree of a v0.2.17 and a v0.4.0 line, each runner carrying the fixture SDK of its line."""
    from genvm_linter.lint import sdk_source

    root = _make_usable_prebuilt_root(tmp_path)
    _write_runner_zip(root, "py-genlayer", "kzcurrent", _depends("py-lib-genlayer-std:0vstd"))
    _write_runner_zip(root, "py-lib-genlayer-std", "0vstd", _fixture_files("v0.4"))
    _write_runner_tar(
        root,
        "py-genlayer",
        "1aold",
        _depends("py-lib-genlayer-std:1cstd"),
        legacy_version="v0.2.17",
    )
    _write_runner_tar(
        root, "py-lib-genlayer-std", "1cstd", _fixture_files("v0.2"), legacy_version="v0.2.17"
    )
    legacy = root / "executor" / "v0.2.17" / "data"
    legacy.mkdir(parents=True)
    (legacy / "all.json").write_text(
        json.dumps({"py-genlayer": ["1aold"], "py-lib-genlayer-std": ["1cstd"]})
    )
    (legacy / "latest.json").write_text(
        json.dumps({"py-genlayer": "1aold", "py-lib-genlayer-std": "1cstd"})
    )
    current = root / "executor" / "v0.4.0" / "data"
    current.mkdir(parents=True)
    (current / "all.json").write_text(
        json.dumps(
            {
                name: {"latest": runner_hash, "versions": {runner_hash: {}}}
                for name, runner_hash in (
                    ("py-genlayer", "kzcurrent"),
                    ("py-lib-genlayer-std", "0vstd"),
                )
            }
        )
    )

    def no_download(*args, **kwargs):
        raise AssertionError("the prebuilt tree must be used without a download")

    _clear_source_environment(monkeypatch)
    monkeypatch.setenv(artifacts.GENVM_PREBUILT_DIR_ENV, str(root))
    monkeypatch.setattr(artifacts, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(artifacts, "download_artifacts", no_download)
    monkeypatch.setattr(sdk_source, "_artifact_cache", {})
    monkeypatch.setattr(sdk_source, "resolve_sdk", _REAL_RESOLVE_SDK)
    return root


@pytest.mark.parametrize(
    ("header", "body", "expected"),
    [
        ("v0.4", "class C(gl.contract.Contract):", []),
        ("v0.3", "class C(gl.contract.Contract):", ["W012"]),
        ("v0.2", "class C(gl.Contract):", []),
        ("v0.4", "class C(gl.Contract):", ["E030"]),
        ("v0.3", "class C(gl.Contract):", ["E030", "W012"]),
        ("v0.2", "class C(gl.contract.Contract):", ["E030"]),
    ],
)
def test_lint_resolves_and_extracts_the_sdk_of_the_contract_line(
    fixture_release, tmp_path, header, body, expected
):
    from genvm_linter.lint.linter import lint_contract

    from .contracts import HEADERS

    path = tmp_path / "contract.py"
    path.write_text(
        HEADERS[header].replace(":test", ":latest")
        + f"\n{body}\n    def __init__(self):\n        pass\n"
    )
    result = lint_contract(path)
    assert [w["code"] for w in result.warnings] == expected
    assert result.ok is ("E030" not in expected)


@pytest.mark.parametrize(
    ("runner", "body", "expected"),
    [
        ("kzcurrent", "import genlayer as gl\n\nclass C(gl.contract.Contract):", []),
        ("1aold", "from genlayer import *\n\nclass C(gl.Contract):", []),
        ("latest", "from genlayer import *\n\nclass C(gl.Contract):", []),
        ("latest", "import genlayer as gl\n\nclass C(gl.contract.Contract):", ["E030"]),
        ("1zunknown", "from genlayer import *\n\nclass C(gl.Contract):", ["W100"]),
    ],
)
def test_lint_checks_a_pre_v02_version_against_the_line_of_its_pinned_runner(
    fixture_release, tmp_path, runner, body, expected
):
    # Studio selects a v0.0/v0.1 contract by its runner hash; without a shipped one it is v0.2
    from genvm_linter.lint.linter import lint_contract

    path = tmp_path / "contract.py"
    path.write_text(
        f'# v0.1.0\n# {{ "Depends": "py-genlayer:{runner}" }}\n{body}\n'
        "    def __init__(self):\n        pass\n"
    )
    result = lint_contract(path)
    assert [w["code"] for w in result.warnings] == expected
