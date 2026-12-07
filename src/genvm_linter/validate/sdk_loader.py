"""Load GenLayer SDK for contract validation."""

import importlib.util
import os
import sys
import zipfile
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from ..contract_input import ZIP_MAIN, ZIP_PACKAGE, ContractInput, read_contract
from .artifacts import (
    GITHUB_RELEASES_URL,
    extract_runner,
    parse_runner_manifest,
    resolve_artifact_source,
    runner_catalog,
)
from .catalog import ExecutorLine, RunnerCatalog, version_sort_key


def parse_contract_header(contract_path: Path) -> dict[str, str]:
    """Runner dependencies of a contract, from its comment header or a multi-file contract's runner.json."""
    return read_contract(contract_path).dependencies


def setup_wasi_mocks():
    """Mock the _genlayer_wasi module."""
    wasi_mock = MagicMock()
    wasi_mock.storage_read = MagicMock(return_value=None)
    wasi_mock.storage_write = MagicMock(return_value=None)
    wasi_mock.get_balance = MagicMock(return_value=0)
    wasi_mock.get_self_balance = MagicMock(return_value=0)
    wasi_mock.gl_call = MagicMock(return_value=0)
    sys.modules["_genlayer_wasi"] = wasi_mock
    os.environ["GENERATING_DOCS"] = "true"


_SDK_RUNNERS = ("py-genlayer", "py-genlayer-multi")
_LIBRARY_PREFIX = "py-lib-"
_SPECIAL_HASHES = {"test", "latest"}


def line_for_version(catalog: RunnerCatalog, version: tuple[int, int, int]) -> ExecutorLine | None:
    """The executor line a `# vX.Y.Z` version line selects: the newest of that major.minor.

    GenVM routes by major alone, so a minor no line ships, such as v0.3, selects the newest line of its major, where
    it runs; a minor older than every shipped line, such as v0.1, the oldest. None for a major the release does not
    ship, or when the release does not name its lines.
    """
    if catalog.approximate:
        return None
    same_major = [line for line in catalog.lines if version_sort_key(line.version)[0] == version[0]]
    exact = next(
        (line for line in same_major if version_sort_key(line.version)[:2] == version[:2]), None
    )
    if exact is not None or not same_major:
        return exact
    oldest = same_major[-1]
    return oldest if version[:2] < version_sort_key(oldest.version)[:2] else same_major[0]


def _predates_major(catalog: RunnerCatalog, version: tuple[int, int, int]) -> bool:
    """Whether version names a minor older than every shipped line of its major, such as v0.1."""
    same_major = [
        version_sort_key(line.version)
        for line in catalog.lines
        if version_sort_key(line.version)[0] == version[0]
    ]
    return bool(same_major) and all(version[:2] < key[:2] for key in same_major)


def _line_of_pinned_runners(
    lines: list[ExecutorLine], dependencies: dict[str, str]
) -> ExecutorLine | None:
    """The line of lines that pinned runners select.

    A pinned SDK runner decides, else a library only 1 line ships, else the first library some line ships; each picks
    the newest line shipping it.
    """
    owners = {pin: [line for line in lines if line.ships(*pin)] for pin in dependencies.items()}
    owners = {pin: found for pin, found in owners.items() if found}
    sdk = next((found for (name, _), found in owners.items() if name in _SDK_RUNNERS), None)
    if sdk is not None:
        return sdk[0]
    sole = next((found[0] for found in owners.values() if len(found) == 1), None)
    return sole or next((found[0] for found in owners.values()), None)


def _select_line(
    catalog: RunnerCatalog,
    version: tuple[int, int, int] | None,
    dependencies: dict[str, str],
) -> tuple[ExecutorLine | None, bool]:
    """`select_line`, and whether the pinned runners decided."""
    if catalog.approximate or not catalog.lines:
        return None, False
    if version is not None and not _predates_major(catalog, version):
        return line_for_version(catalog, version), False
    lines = [
        line
        for line in catalog.lines
        if version is None or version_sort_key(line.version)[0] == version[0]
    ]
    pinned = _line_of_pinned_runners(lines, dependencies)
    if pinned is not None:
        return pinned, True
    return (catalog.lines[0] if version is None else line_for_version(catalog, version)), False


def select_line(
    catalog: RunnerCatalog,
    version: tuple[int, int, int] | None,
    dependencies: dict[str, str],
) -> ExecutorLine | None:
    """The line whose SDK and rules a contract is checked against.

    Its version line decides. Without one, or with a minor older than every shipped line of its major, such as v0.1,
    which Studio selects by runner hash, the pinned runners decide, see `_line_of_pinned_runners`, among the lines of
    that major; else the newest line, or for that older minor the oldest line of its major.
    """
    return _select_line(catalog, version, dependencies)[0]


def version_diagnostics(tarball_path: Path, contract: ContractInput) -> list[tuple[str, str]]:
    """Check the contract's GenVM version and pinned runners against the lines the release ships.

    Returns (code, message) pairs: E028 a major the release does not ship, W012 a minor it does not ship, which runs
    on the newest line of its major, E029 a pinned runner the selected line does not ship. A missing or malformed
    version needs no release and is checked by the lint layer.
    """
    catalog = runner_catalog(tarball_path)
    if catalog.approximate or not catalog.lines:
        return []
    parts = contract.version_parts()
    if contract.version is not None and parts is None:
        return []
    line, by_runners = _select_line(catalog, parts, contract.dependencies)
    if line is None:
        assert parts is not None  # without a version some line is always selected
        shipped = ", ".join(shipped_line.version for shipped_line in catalog.lines)
        return [
            (
                "E028",
                f"GenVM version `{contract.version}` names major {parts[0]}, which no line of this release "
                f"has (it ships {shipped})",
            )
        ]
    out: list[tuple[str, str]] = []
    predates = parts is not None and _predates_major(catalog, parts)
    # an older minor than every shipped line is selected by runner hash or the oldest line by design, see `select_line`
    if parts is not None and not predates and version_sort_key(line.version)[:2] != parts[:2]:
        out.append(
            (
                "W012",
                f"GenVM version `{contract.version}` names line v{parts[0]}.{parts[1]}, which this release does "
                f"not ship; GenVM routes by major alone and runs it on {line.version}, so it is checked against "
                "that line",
            )
        )
    # without a version, E029 means some line ships a pinned runner, so they decided
    selected_by = (
        "the other pinned runners select"
        if by_runners
        else f"the GenVM version `{contract.version}` selects"
    )
    for runner_type, hash_val in contract.dependencies.items():
        if hash_val in _SPECIAL_HASHES or line.ships(runner_type, hash_val):
            continue
        own = catalog.line_of(runner_type, hash_val)
        if own is not None:
            out.append(
                (
                    "E029",
                    f"`{runner_type}:{hash_val}` belongs to executor {own.version}, but {selected_by} "
                    f"{line.version}",
                )
            )
    return out


def extract_sdk_paths(
    tarball_path: Path,
    dependencies: dict[str, str],
    version: tuple[int, int, int] | None = None,
) -> tuple[list[Path], list[str]]:
    """
    Extract the Python libraries the contract's runner maps into the VM.

    The SDK runner (py-genlayer or py-genlayer-multi) is taken from the header;
    `latest`, `test` or an absent one come from the line the contract selects,
    see `select_line`. Every `py-lib-*` library that the runner or the header
    depends on is followed transitively through runner.json.

    Returns:
        Tuple of (sdk_paths, upgrade_notes).
    """
    catalog = runner_catalog(tarball_path)
    notes: list[str] = []

    version_line = select_line(catalog, version, dependencies)
    sdk_runner = next((name for name in _SDK_RUNNERS if name in dependencies), _SDK_RUNNERS[0])
    sdk_hash = _pin_runner(catalog, sdk_runner, dependencies.get(sdk_runner), version_line, notes)
    sdk_line = catalog.line_of(sdk_runner, sdk_hash)

    # Header libraries are queued before the runner's own dependencies, so they win.
    pending = deque([(sdk_runner, sdk_hash)])
    for name, hash_val in dependencies.items():
        if name.startswith(_LIBRARY_PREFIX):
            pending.append((name, _pin_runner(catalog, name, hash_val, sdk_line, notes)))

    paths: list[Path] = []
    resolved: dict[str, str] = {}
    while pending:
        runner_type, hash_val = pending.popleft()
        if runner_type in resolved:
            if resolved[runner_type] != hash_val:
                notes.append(
                    f"{runner_type}: using {resolved[runner_type]}, "
                    f"ignoring {hash_val} that a dependency asks for"
                )
            continue
        resolved[runner_type] = hash_val
        runner_path = extract_runner(tarball_path, runner_type, hash_val)
        if runner_type.startswith(_LIBRARY_PREFIX):
            paths.append(runner_path)
        pending.extend(
            (name, dep_hash)
            for name, dep_hash in parse_runner_manifest(runner_path).items()
            if name.startswith(_LIBRARY_PREFIX)
        )

    if "py-lib-genlayer-std" not in resolved:
        raise RuntimeError(f"{sdk_runner}:{sdk_hash} doesn't depend on py-lib-genlayer-std")
    return paths, notes


def _pin_runner(
    catalog: RunnerCatalog,
    runner_type: str,
    requested: str | None,
    line: ExecutorLine | None,
    notes: list[str],
) -> str:
    """Resolve a header hash, taking `latest`/`test` from line or the newest one."""
    if requested is None or requested in _SPECIAL_HASHES:
        source = line if line is not None and runner_type in line.latest else None
        source = source or catalog.newest(runner_type)
        if source is None:
            raise RuntimeError(f"Could not find {runner_type} in release")
        return source.latest[runner_type]

    own_line = catalog.line_of(runner_type, requested)
    if own_line is None or catalog.approximate:
        return requested
    latest = own_line.latest.get(runner_type)
    if latest is not None and latest != requested:
        notes.append(
            f"{runner_type}: a newer runner is available in executor {own_line.version} "
            f"({latest}). See {GITHUB_RELEASES_URL} for changes."
        )
    newest = catalog.newest(runner_type)
    if newest is not None and newest is not own_line:
        notes.append(
            f"{runner_type}: {requested} belongs to executor {own_line.version}; "
            f"executor {newest.version} ships {newest.latest[runner_type]}. "
            f"See {GITHUB_RELEASES_URL} for changes."
        )
    return requested


def _import_get_schema() -> Callable[[type], dict[str, Any]]:
    """Import get_schema from the current SDK or its legacy location."""
    # The SDK is downloaded at runtime, so it is not installed for pyright
    try:
        from genlayer._internal.get_schema import (  # pyright: ignore[reportMissingImports]
            get_schema,
        )
    except ModuleNotFoundError as exc:
        if exc.name not in {"genlayer._internal", "genlayer._internal.get_schema"}:
            raise
        from genlayer.py.get_schema import get_schema  # pyright: ignore[reportMissingImports]
    return get_schema


_loaded_sdk_paths: list[str] = []


def unload_sdk() -> None:
    """Drop the SDK an earlier `load_sdk` put on `sys.path`, with every module imported from it."""
    roots = [Path(path) for path in _loaded_sdk_paths]
    _loaded_sdk_paths.clear()
    if not roots:
        return
    sys.path[:] = [entry for entry in sys.path if Path(entry) not in roots]

    def from_sdk(module: object) -> bool:
        # a namespace package has no __file__, only __path__
        files = [getattr(module, "__file__", None), *(getattr(module, "__path__", None) or [])]
        return any(
            isinstance(file, str) and Path(file).is_relative_to(root)
            for file in files
            for root in roots
        )

    for name, module in list(sys.modules.items()):
        if name == "contract" or name.startswith("contract.") or from_sdk(module):
            del sys.modules[name]


def load_sdk(
    contract_path: Path,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[Callable[[type], dict[str, Any]], list[str]]:
    """
    Load GenLayer SDK for contract validation.

    Args:
        contract_path: Path to the contract file
        progress_callback: Optional callback for download progress

    Returns:
        Tuple of (get_schema function, upgrade_notes list)

    Note:
        GENVM_SOURCE_MODE controls whether artifacts come from a prebuilt
        GenVM tree or a downloaded release bundle.
    """
    # 1. CRITICAL: Import numpy BEFORE SDK
    # SDK's _internal/numpy.py only registers numpy types if numpy is already imported
    import numpy as np  # noqa: F401

    # 2. Mock WASI
    setup_wasi_mocks()

    # 3. Read the runner hashes and GenVM version, from the header or a multi-file contract's files
    contract = read_contract(contract_path)

    # 4. Resolve a prebuilt tree or download a release bundle
    artifact_path = resolve_artifact_source(progress_callback=progress_callback)

    # 5. Extract SDK paths from the selected source
    sdk_paths, upgrade_notes = extract_sdk_paths(
        artifact_path, contract.dependencies, contract.version_parts()
    )

    # 6. Swap the SDK on the path: lines share module names such as `genlayer`
    unload_sdk()
    for path in reversed(sdk_paths):
        src_path = path / "src" if (path / "src").exists() else path
        sys.path.insert(0, str(src_path))
        _loaded_sdk_paths.append(str(src_path))

    # 7. Import get_schema from the current SDK, falling back to the legacy layout.
    get_schema = _import_get_schema()

    return get_schema, upgrade_notes


def unpack_contract_zip(archive_path: Path, destination: Path) -> Path:
    """Extract the `contract/` package of a multi-file contract's `.zip`; returns its `__init__.py`."""
    root = destination.resolve()
    with zipfile.ZipFile(archive_path) as archive:
        members = [m for m in archive.infolist() if m.filename.startswith(f"{ZIP_PACKAGE}/")]
        for member in archive.infolist():
            path = (destination / member.filename).resolve()
            if path != root and root not in path.parents:
                raise ValueError(f"unsafe zip member: {member.filename}")
        archive.extractall(destination, members)
    main = destination / ZIP_MAIN
    if not main.is_file():
        raise ValueError(f"{archive_path.name} has no {ZIP_MAIN}")
    return main


def load_contract_module(contract_path: Path):
    """Load contract as a Python module."""
    package = [str(contract_path.parent)] if contract_path.name == "__init__.py" else None
    spec = importlib.util.spec_from_file_location(
        "contract", contract_path, submodule_search_locations=package
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load contract: {contract_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules["contract"] = module
    spec.loader.exec_module(module)
    return module


def find_contract_class(module) -> type | None:
    """Find the contract class in a module."""
    for name, obj in vars(module).items():
        if not isinstance(obj, type) or name == "Contract":
            continue

        # Check for @gl.public decorated methods
        for method_name in dir(obj):
            method = getattr(obj, method_name, None)
            if callable(method) and hasattr(method, "__gl_public__"):
                return obj

        # Check for Contract base class
        bases = [b.__name__ for b in obj.__mro__ if b.__name__ != "object"]
        if "Contract" in bases:
            return obj

    return None
