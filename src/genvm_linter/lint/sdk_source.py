"""Locate and parse the GenLayer SDK source a contract runs against."""

import ast
import io
import os
import sys
import tokenize
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..contract_input import ContractInput


class SdkUnavailable(Exception):
    """The SDK of the contract's GenVM line could not be obtained."""

    def __init__(self, reason: str, diagnostics: list[tuple[str, str]] | None = None):
        super().__init__(reason)
        self.diagnostics = diagnostics or []


@dataclass(frozen=True)
class SdkSource:
    """Directories holding the SDK packages (`genlayer`, `genlayer_embeddings`, ...)."""

    roots: tuple[Path, ...]


@dataclass
class ParsedModule:
    name: str
    path: Path
    tree: ast.Module
    is_package: bool
    # line -> PEP 695 type parameter names, for classes and functions on that line
    type_params: dict[int, tuple[str, ...]] = field(default_factory=dict)


_artifact_cache: dict[tuple, Path] = {}


def _artifact_source(progress_callback) -> Path:
    from ..validate import artifacts

    key = (
        *(
            os.environ.get(name, "")
            for name in (
                artifacts.GENVM_VERSION_ENV,
                artifacts.GENVM_SOURCE_MODE_ENV,
                artifacts.GENVM_PREBUILT_DIR_ENV,
                artifacts.GENVMROOT_ENV,
            )
        ),
        artifacts.GENVM_REPO,
    )
    if key not in _artifact_cache:
        _artifact_cache[key] = artifacts.resolve_artifact_source(
            progress_callback=progress_callback
        )
    return _artifact_cache[key]


def resolve_sdk(
    contract: ContractInput,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[SdkSource, list[tuple[str, str]]]:
    """The SDK a contract runs against, as `validate` picks it, and diagnostics about its GenVM version."""
    from ..validate.sdk_loader import extract_sdk_paths, version_diagnostics

    try:
        artifact = _artifact_source(progress_callback)
        diagnostics = version_diagnostics(artifact, contract)
    except Exception as exc:
        raise SdkUnavailable(str(exc)) from exc
    unknown_line = next((msg for code, msg in diagnostics if code == "E028"), None)
    if unknown_line is not None:
        # checking against another line's SDK would report its rules, not the contract's
        raise SdkUnavailable(unknown_line, diagnostics)
    try:
        paths, _notes = extract_sdk_paths(artifact, contract.dependencies, contract.version_parts())
    except Exception as exc:
        raise SdkUnavailable(str(exc), diagnostics) from exc
    roots = tuple(path / "src" if (path / "src").is_dir() else path for path in paths)
    if not any((root / "genlayer").is_dir() for root in roots):
        raise SdkUnavailable("the resolved runners carry no `genlayer` package")
    return SdkSource(roots), diagnostics


def _downgrade_pep695(source: str) -> tuple[str, dict[int, tuple[str, ...]]]:
    """Drop 3.11/3.12 typing syntax so older interpreters can parse the SDK.

    Removes PEP 695 type parameters, the `type` of `type X = ...`, and PEP 646 stars in subscripts.
    """
    lines = source.splitlines(keepends=True)
    cuts: list[tuple[tuple[int, int], tuple[int, int]]] = []
    params: dict[int, tuple[str, ...]] = {}
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    line_start = True
    brackets: list[bool] = []  # True for a subscript
    prev: tokenize.TokenInfo | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if (
            tok.type == tokenize.NAME
            and tok.string in ("def", "class")
            and i + 2 < len(tokens)
            and tokens[i + 2].string == "["
        ):
            end, names = _skip_brackets(tokens, i + 2)
            cuts.append((tokens[i + 2].start, tokens[end].end))
            params[tok.start[0]] = names
            prev = tokens[i + 1]
            i = end + 1
            line_start = False
            continue
        if line_start and tok.string == "type" and nxt is not None and nxt.type == tokenize.NAME:
            cuts.append((tok.start, nxt.start))
            if i + 2 < len(tokens) and tokens[i + 2].string == "[":
                end, _ = _skip_brackets(tokens, i + 2)
                cuts.append((tokens[i + 2].start, tokens[end].end))
                prev = tokens[end]
                i = end + 1
                line_start = False
                continue
        if tok.string in ("[", "(", "{"):
            brackets.append(
                tok.string == "["
                and prev is not None
                and (prev.type in (tokenize.NAME, tokenize.STRING) or prev.string in (")", "]"))
                and prev.string not in _KEYWORDS
            )
        elif tok.string in ("]", ")", "}"):
            if brackets:
                brackets.pop()
        elif (
            tok.string == "*"
            and brackets
            and brackets[-1]
            and prev is not None
            and prev.string in ("[", ",")
        ):
            cuts.append((tok.start, tok.end))
        line_start = tok.type in (
            tokenize.NEWLINE,
            tokenize.NL,
            tokenize.INDENT,
            tokenize.DEDENT,
            tokenize.COMMENT,
        )
        if tok.type not in (tokenize.NL, tokenize.COMMENT):
            prev = tok
        i += 1
    for (srow, scol), (erow, ecol) in reversed(cuts):
        if srow != erow:
            continue
        text = lines[srow - 1]
        lines[srow - 1] = text[:scol] + text[ecol:]
    return "".join(lines), params


_KEYWORDS = frozenset(
    {"in", "return", "yield", "else", "and", "or", "not", "is", "if", "lambda", "await"}
)


def _skip_brackets(tokens: list[tokenize.TokenInfo], start: int) -> tuple[int, tuple[str, ...]]:
    depth = 0
    names: list[str] = []
    expect_name = True
    for j in range(start, len(tokens)):
        s = tokens[j].string
        if s == "[":
            depth += 1
            expect_name = depth == 1
            continue
        if s == "]":
            depth -= 1
            if depth == 0:
                return j, tuple(names)
            continue
        if depth == 1 and s == ",":
            expect_name = True
            continue
        if depth == 1 and expect_name and tokens[j].type == tokenize.NAME:
            names.append(s)
            expect_name = False
        elif depth == 1 and s in ("*", "**"):
            continue
    return len(tokens) - 1, tuple(names)


def _type_params_312(tree: ast.Module) -> dict[int, tuple[str, ...]]:
    params: dict[int, tuple[str, ...]] = {}
    for node in ast.walk(tree):
        tp = getattr(node, "type_params", None)
        if tp and isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            params[node.lineno] = tuple(p.name for p in tp)
    return params


def parse_sdk_file(name: str, path: Path, is_package: bool) -> ParsedModule:
    """Parse one SDK module, downgrading 3.12 syntax on older interpreters."""
    source = path.read_text(encoding="utf-8")
    if sys.version_info >= (3, 12):
        tree = ast.parse(source, filename=str(path))
        return ParsedModule(name, path, tree, is_package, _type_params_312(tree))
    downgraded, params = _downgrade_pep695(source)
    return ParsedModule(name, path, _parse_stubbing_lines(downgraded, path), is_package, params)


def _parse_stubbing_lines(source: str, path: Path) -> ast.Module:
    """Parse, turning single lines older parsers reject (3.12 f-strings) into `pass` or `None`."""
    lines = source.splitlines(keepends=True)
    attempts: dict[int, int] = {}
    while True:
        try:
            return ast.parse("".join(lines), filename=str(path))
        except SyntaxError as exc:
            lineno = exc.lineno
            if lineno is None or lineno > len(lines) or len(attempts) > 8:
                raise
            attempt = attempts.get(lineno, 0)
            if attempt >= len(_STUBS):
                raise
            attempts[lineno] = attempt + 1
            text = lines[lineno - 1]
            indent = text[: len(text) - len(text.lstrip())]
            lines[lineno - 1] = f"{indent}{_STUBS[attempt]}\n"


_STUBS = ("pass", "None,")


def _is_sdk_module(name: str) -> bool:
    # helper libraries the runners ship (cloudpickle, protobuf, ...) are opaque to the analysis
    top = name.split(".")[0]
    return top == "genlayer" or top.startswith("genlayer_")


class SdkIndex:
    """Finds and caches parsed SDK modules by dotted name."""

    def __init__(self, sdk: SdkSource):
        self.sdk = sdk
        self._modules: dict[str, ParsedModule | None] = {}
        self.unparsable: dict[str, str] = {}

    def find(self, name: str) -> ParsedModule | None:
        if name in self._modules:
            return self._modules[name]
        if not _is_sdk_module(name):
            return None
        found: ParsedModule | None = None
        rel = Path(*name.split("."))
        for root in self.sdk.roots:
            for candidate, is_package in (
                (root / rel / "__init__.py", True),
                (root / f"{rel}.py", False),
            ):
                if candidate.is_file():
                    try:
                        found = parse_sdk_file(name, candidate, is_package)
                    except SyntaxError as exc:
                        self.unparsable[name] = f"{candidate}: {exc.msg}"
                    break
            if found is not None or name in self.unparsable:
                break
        self._modules[name] = found
        return found
