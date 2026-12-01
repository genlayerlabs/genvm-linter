"""Which runner versions each GenVM executor line ships, and which is latest."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

LAYOUT_LINE = "current"


def version_sort_key(version: str) -> tuple[int, ...]:
    """Numeric-component sort key so v0.2.16 ranks above v0.2.9."""
    return tuple(int(n) for n in re.findall(r"\d+", version))


def runner_hash_from_archive_path(archive_path: str) -> str:
    """Recover a runner hash from a `<type>/<aa>/<rest>.<ext>` archive path."""
    parts = archive_path.split("/")
    return parts[-2] + Path(parts[-1]).stem


@dataclass(frozen=True)
class ExecutorLine:
    version: str
    latest: dict[str, str]
    shipped: dict[str, frozenset[str]]

    def ships(self, runner_type: str, hash_val: str) -> bool:
        return hash_val in self.shipped.get(runner_type, frozenset())


@dataclass(frozen=True)
class RunnerCatalog:
    lines: tuple[ExecutorLine, ...]
    """Newest executor line first."""
    approximate: bool = False
    """Inferred from the archive layout, so `latest` is a guess."""

    def line_of(self, runner_type: str, hash_val: str) -> ExecutorLine | None:
        return next((line for line in self.lines if line.ships(runner_type, hash_val)), None)

    def newest(self, runner_type: str) -> ExecutorLine | None:
        return next((line for line in self.lines if runner_type in line.latest), None)


def _read_line(version: str, data_dir: Path) -> ExecutorLine:
    """Parse one line's index: v0.4+ all.json, or legacy all.json + latest.json."""
    entries = json.loads((data_dir / "all.json").read_text())
    legacy_latest_path = data_dir / "latest.json"
    legacy_latest = (
        json.loads(legacy_latest_path.read_text()) if legacy_latest_path.is_file() else {}
    )

    latest: dict[str, str] = {}
    shipped: dict[str, frozenset[str]] = {}
    if not isinstance(entries, dict) or not isinstance(legacy_latest, dict):
        raise ValueError(f"malformed runner index in {data_dir}")
    for runner_type, entry in entries.items():
        if isinstance(entry, dict):
            shipped[runner_type] = _hashes(runner_type, entry.get("versions", {}))
            runner_latest = entry.get("latest")
        else:
            shipped[runner_type] = _hashes(runner_type, entry)
            runner_latest = legacy_latest.get(runner_type)
        if runner_latest is not None:
            if not isinstance(runner_latest, str):
                raise ValueError(f"malformed latest {runner_type} in {data_dir}")
            latest[runner_type] = runner_latest
    return ExecutorLine(version, latest, shipped)


def load_catalog(root: Path) -> RunnerCatalog | None:
    """Read `executor/<version>/data/all.json` indexes under root, if any."""
    data_dirs = [
        path.parent for path in (root / "executor").glob("*/data/all.json") if path.is_file()
    ]
    if not data_dirs:
        return None
    lines = [_read_line(data_dir.parent.name, data_dir) for data_dir in data_dirs]
    lines.sort(key=lambda line: version_sort_key(line.version), reverse=True)
    return RunnerCatalog(tuple(lines))


def _hashes(runner_type: str, value: object) -> frozenset[str]:
    if not isinstance(value, (list, dict)) or not all(isinstance(h, str) for h in value):
        raise ValueError(f"malformed runner index entry for {runner_type}")
    return frozenset(value)


def catalog_from_layout(index: dict[str, list[str]]) -> RunnerCatalog:
    """Approximate a catalog from archive paths, for sources without indexes.

    `runners/` is taken as the newest line, `executor/<version>/legacy-runners/`
    as older ones, and the last archive member of a type as its latest.
    """
    by_line: dict[str, dict[str, list[str]]] = {}
    for runner_type, paths in index.items():
        for path in paths:
            if path.startswith("runners/"):
                line = LAYOUT_LINE
            else:
                line = path.split("/")[1]
            by_line.setdefault(line, {}).setdefault(runner_type, []).append(
                runner_hash_from_archive_path(path)
            )

    def rank(version: str) -> tuple[bool, tuple[int, ...]]:
        return (version == LAYOUT_LINE, version_sort_key(version))

    lines = [
        ExecutorLine(
            version,
            latest={runner_type: hashes[-1] for runner_type, hashes in runners.items()},
            shipped={runner_type: frozenset(hashes) for runner_type, hashes in runners.items()},
        )
        for version, runners in sorted(by_line.items(), key=lambda kv: rank(kv[0]), reverse=True)
    ]
    return RunnerCatalog(tuple(lines), approximate=True)
