"""Type stubs made from the real GenLayer SDK of a GenVM release."""

import shutil
from pathlib import Path

from .validate.artifacts import download_artifacts, get_latest_version

CACHE_DIR = Path.home() / ".cache" / "genvm-linter" / "stubs"
_MARKER = "FROM_SDK"


def get_stubs_path(version: str) -> Path:
    """Get path to cached stubs for a version."""
    return CACHE_DIR / version


def _copy_as_stubs(src_root: Path, dest: Path) -> None:
    """Copy SDK packages and root stubs, every `.py` becoming a `.pyi` with the same content."""
    for entry in sorted(src_root.iterdir()):
        if entry.is_dir() and (entry / "__init__.py").is_file():
            for path in sorted(entry.rglob("*")):
                if "__pycache__" in path.parts or not path.is_file():
                    continue
                rel = path.relative_to(src_root)
                if path.suffix == ".py":
                    rel = rel.with_suffix(".pyi")
                elif path.suffix not in (".pyi", ".typed"):
                    continue
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        elif entry.is_file() and entry.suffix == ".pyi":
            shutil.copyfile(entry, dest / entry.name)


def generate_stubs(
    version: str | None = None,
    output_path: Path | None = None,
    progress_callback=None,
) -> Path:
    """
    Write type stubs for the SDK of the release's newest executor line.

    The stubs are the SDK's own sources, so they match it exactly.

    Args:
        version: GenVM release (e.g., "v0.6.0"). If None, uses latest.
        output_path: Where to write stubs. If None, uses cache.
        progress_callback: Optional callback for download progress.

    Returns:
        Path to generated stubs directory.
    """
    if version is None:
        version = get_latest_version()

    stubs_path = output_path or get_stubs_path(version)
    if not output_path and stubs_path.exists():
        if (stubs_path / _MARKER).is_file():
            return stubs_path
        # written by an older linter from hand-made definitions
        shutil.rmtree(stubs_path)

    tarball_path = download_artifacts(version, progress_callback=progress_callback)

    from .validate.sdk_loader import extract_sdk_paths

    sdk_paths, _upgrade_notes = extract_sdk_paths(tarball_path, {})
    if not sdk_paths:
        raise RuntimeError("Could not extract SDK paths")

    stubs_path.mkdir(parents=True, exist_ok=True)
    for sdk_path in sdk_paths:
        _copy_as_stubs(sdk_path / "src" if (sdk_path / "src").is_dir() else sdk_path, stubs_path)
    if not (stubs_path / "genlayer").is_dir():
        raise RuntimeError("The release's runners carry no genlayer package")

    (stubs_path / "VERSION").write_text(version)
    (stubs_path / _MARKER).write_text("")
    return stubs_path


def list_cached_stubs() -> list[str]:
    """List all cached stub versions."""
    if not CACHE_DIR.exists():
        return []

    versions = []
    for d in CACHE_DIR.iterdir():
        if d.is_dir() and (d / "VERSION").exists():
            versions.append((d / "VERSION").read_text().strip())
    return sorted(versions)
