"""Read a contract the way GenVM does: its main module, runner dependencies and version."""

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

_DEPENDS = re.compile(r'"Depends":\s*"([^:"]+):([^"]+)"')
# GenVM's version format: v<major>.<minor>.<patch>, an optional -suffix on the patch
_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-[^.\s]*)?$")

MULTI_FILE_RUNNER = "runner.json"
MULTI_FILE_VERSION = "version"
ZIP_PACKAGE = "contract"
ZIP_MAIN = f"{ZIP_PACKAGE}/__init__.py"


@dataclass(frozen=True)
class ContractInput:
    source: str
    dependencies: dict[str, str] = field(default_factory=dict)
    # the version text as GenVM reads it, None when the contract declares none
    version: str | None = None
    # where the version and dependencies live, for messages
    version_origin: str = "the first comment line"
    multi_file: bool = False
    has_header: bool = False
    path: Path | None = None

    def version_parts(self) -> tuple[int, int, int] | None:
        if self.version is None:
            return None
        match = _VERSION.match(self.version.strip())
        if match is None:
            return None
        parts = int(match[1]), int(match[2]), int(match[3])
        # GenVM reads each part as u16 and rejects v0.0.0
        if parts == (0, 0, 0) or max(parts) > 0xFFFF:
            return None
        return parts


def from_source(source: str, path: Path | None = None) -> ContractInput:
    """A single-file contract: a leading comment block, optionally starting with the version."""
    header: list[str] = []
    for line in source.split("\n"):
        if not line.startswith("#"):
            break
        header.append(line[1:])
    version = None
    if header and header[0].strip().startswith("v"):
        version = header[0].strip()
        header = header[1:]
    text = "\n".join(header)
    return ContractInput(
        source=source,
        dependencies=dict(_DEPENDS.findall(text)),
        version=version,
        has_header=bool(header) and '"Depends"' in text,
        path=path,
    )


def _multi_file(
    source: str, runner: str | None, version: str | None, origin: str, path: Path
) -> ContractInput:
    dependencies: dict[str, str] = dict(_DEPENDS.findall(runner or ""))
    if runner is not None:
        try:
            json.loads(runner)
        except json.JSONDecodeError:
            dependencies = {}
    return ContractInput(
        source=source,
        dependencies=dependencies,
        version=version.strip() if version is not None else None,
        version_origin=origin,
        multi_file=True,
        has_header=runner is not None and bool(dependencies),
        path=path,
    )


def read_contract(path: Path) -> ContractInput:
    """Read a `.py` file, a multi-file contract directory, or its `.zip` archive.

    A multi-file contract keeps its runner in `runner.json` and its version in a `version` file next to the
    main module, `__init__.py`, or at the archive root next to `contract/__init__.py`.
    """
    path = Path(path)
    if (
        path.is_dir()
        and not (path / MULTI_FILE_RUNNER).is_file()
        and (path / "__init__.py").is_file()
    ):
        # without runner.json it is no multi-file contract; its `__init__.py` is a single-file one
        return from_source((path / "__init__.py").read_text(encoding="utf-8"), path / "__init__.py")
    if path.is_dir():
        main = path / "__init__.py"
        return _multi_file(
            main.read_text(encoding="utf-8") if main.is_file() else "",
            _read_optional(path / MULTI_FILE_RUNNER),
            _read_optional(path / MULTI_FILE_VERSION),
            f"{path / MULTI_FILE_VERSION}",
            path,
        )
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())

            def member(name: str) -> str | None:
                return archive.read(name).decode("utf-8") if name in names else None

            return _multi_file(
                member(ZIP_MAIN) or "",
                member(MULTI_FILE_RUNNER),
                member(MULTI_FILE_VERSION),
                f"the `{MULTI_FILE_VERSION}` file of {path.name}",
                path,
            )
    source = path.read_text(encoding="utf-8")
    if path.name == "__init__.py" and (path.parent / MULTI_FILE_RUNNER).is_file():
        return _multi_file(
            source,
            _read_optional(path.parent / MULTI_FILE_RUNNER),
            _read_optional(path.parent / MULTI_FILE_VERSION),
            f"{path.parent / MULTI_FILE_VERSION}",
            path,
        )
    return from_source(source, path)


def _read_optional(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None
