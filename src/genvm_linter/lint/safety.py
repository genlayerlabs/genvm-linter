"""Safety checks: imports and calls that cannot work in GenVM, and what runs in non-deterministic blocks."""

import ast
import builtins
from dataclasses import dataclass
from pathlib import Path

from ..contract_input import ContractInput
from .sdk_analysis import (
    SdkContext,
    SdkSource,
    analyze,
    context_for,
    sdk_imports,
    unavailable_message,
)

# Modules that cannot work in GenVM: WASI sockets always fail and there are no processes or threads
# (spec/02-execution-environment/02-wasip1.rst). Everything else, `random`, `time`, `os` included, is deterministic.
# The spec names no modules, so this list stays hand-written; one the SDK imports itself is never flagged.
UNUSABLE_MODULES: dict[str, str] = {
    "socket": "there is no network; use gl.nondet.web",
    "ssl": "there is no network; use gl.nondet.web",
    "http.client": "there is no network; use gl.nondet.web",
    "http.server": "there is no network",
    "urllib.request": "there is no network; use gl.nondet.web",
    "requests": "there is no network; use gl.nondet.web",
    "httpx": "there is no network; use gl.nondet.web",
    "aiohttp": "there is no network; use gl.nondet.web",
    "asyncio": "there is no event loop I/O",
    "selectors": "there is no event loop I/O",
    "subprocess": "there are no processes",
    "multiprocessing": "there are no processes",
    "threading": "there are no threads",
    "concurrent": "there are no threads or processes",
}

# Randomness that implies secrecy; GenVM seeds it from the transaction input in deterministic mode
# (spec/02-execution-environment/02-wasip1.rst, random_get)
PREDICTABLE_CALLS = frozenset(
    {
        "os.urandom",
        "os.getrandom",
        "uuid.uuid4",
        "random.SystemRandom",
        "secrets.token_bytes",
        "secrets.token_hex",
        "secrets.token_urlsafe",
        "secrets.randbelow",
        "secrets.randbits",
        "secrets.choice",
        "secrets.SystemRandom",
    }
)

# Built-in exceptions; raised uncaught from a contract they end the call with a VM error that carries no message
BUILTIN_EXCEPTIONS = frozenset(
    name
    for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, BaseException)
)


@dataclass
class SafetyWarning:
    """A safety warning."""

    code: str
    msg: str
    line: int
    col: int = 0


class SafetyChecker(ast.NodeVisitor):
    """Imports and calls that cannot work, or are predictable, in GenVM."""

    def __init__(self, sdk_imports: frozenset[str] = frozenset()):
        self.warnings: list[SafetyWarning] = []
        self.aliases: dict[str, str] = {}
        # modules the SDK imports itself, so importing them works in GenVM
        self.sdk_imports = sdk_imports

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            self.aliases[alias.asname or alias.name.split(".")[0]] = (
                alias.name if alias.asname else alias.name.split(".")[0]
            )
            self._check_module(alias.name, node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if node.module and node.level == 0:
            if not self._check_module(node.module, node):
                for alias in node.names:
                    self._check_module(f"{node.module}.{alias.name}", node)
            for alias in node.names:
                self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        self.generic_visit(node)

    def _check_module(self, name: str, node: ast.stmt) -> bool:
        """Warn when name cannot work; True when it was flagged."""
        parts = name.split(".")
        for i in range(len(parts), 0, -1):
            prefix = ".".join(parts[:i])
            if prefix in self.sdk_imports:
                return False
            if prefix in UNUSABLE_MODULES:
                self.warnings.append(
                    SafetyWarning(
                        code="W001",
                        msg=f"'{name}' cannot work in GenVM: {UNUSABLE_MODULES[prefix]}",
                        line=node.lineno,
                        col=node.col_offset,
                    )
                )
                return True
        return False

    def visit_Call(self, node: ast.Call):
        name = _dotted(node.func)
        if name is not None:
            head, _, rest = name.partition(".")
            resolved = self.aliases.get(head, head) + (f".{rest}" if rest else "")
            if resolved in PREDICTABLE_CALLS:
                self.warnings.append(
                    SafetyWarning(
                        code="W002",
                        msg=f"'{name}()' is predictable: in deterministic mode GenVM derives randomness from "
                        "the transaction input",
                        line=node.lineno,
                        col=node.col_offset,
                    )
                )
        self.generic_visit(node)


def _dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _bare_exceptions(tree: ast.Module, contract_nodes: list[ast.ClassDef]) -> list[SafetyWarning]:
    out: list[SafetyWarning] = []
    for cls in contract_nodes:
        for node in ast.walk(cls):
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(exc, ast.Name) and exc.id in BUILTIN_EXCEPTIONS:
                out.append(
                    SafetyWarning(
                        code="W004",
                        msg=f"Bare Python exception '{exc.id}' in contract: uncaught, it ends the call with a "
                        'VM error that carries no message; raise gl.vm.UserError("message") instead',
                        line=node.lineno,
                        col=node.col_offset,
                    )
                )
    return out


def check_safety(
    source: str | Path,
    sdk: SdkSource | SdkContext | None = None,
    *,
    contract: ContractInput | None = None,
) -> list[SafetyWarning]:
    """
    Check a contract for safety issues.

    Args:
        source: Contract source code or path to contract file
        sdk: The SDK to check against; resolved from the contract when omitted
        contract: The contract as read from disk, whose version and runner pick the SDK of a multi-file contract

    Returns:
        List of safety warnings
    """
    if isinstance(source, Path):
        source = source.read_text()

    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Syntax errors are handled by the validate step
        return []

    ctx = context_for(source, sdk, contract)
    checker = SafetyChecker(sdk_imports(ctx.sdk) if ctx.sdk is not None else frozenset())
    checker.visit(tree)
    warnings = checker.warnings

    if ctx.sdk is None:
        warnings.append(SafetyWarning("W100", unavailable_message(ctx.unavailable or "unknown"), 1))
        return warnings

    analysis = analyze(source, ctx.sdk)
    if analysis.incomplete:
        warnings.append(SafetyWarning("W100", analysis.incomplete, 1))
    contract_nodes = [cls.node for cls in analysis.contract_classes() if cls.node is not None]
    warnings.extend(_bare_exceptions(tree, contract_nodes))
    warnings.extend(
        SafetyWarning(f.code, f.msg, f.line, f.col) for f in analysis.missing_name_findings()
    )
    warnings.extend(SafetyWarning(f.code, f.msg, f.line, f.col) for f in analysis.nondet_findings())
    return warnings


def check_forbidden_in_nondet(
    source: str, sdk: SdkSource | SdkContext | None = None
) -> list[SafetyWarning]:
    """Operations reachable from a non-deterministic block that only deterministic code may do."""
    return [
        w for w in check_safety(source, sdk) if w.code in ("E023", "E024", "E025", "E026", "E027")
    ]


def check_nondet_outside_eq_principle(
    source: str, sdk: SdkSource | SdkContext | None = None
) -> list[SafetyWarning]:
    """Non-deterministic operations reachable from deterministic code."""
    return [w for w in check_safety(source, sdk) if w.code == "E010"]


def check_eq_strict_mismatch(
    source: str, sdk: SdkSource | SdkContext | None = None
) -> list[SafetyWarning]:
    """GL-S03: strict_eq over a function that returns raw non-deterministic output."""
    return [w for w in check_safety(source, sdk) if w.code == "GL-S03"]
