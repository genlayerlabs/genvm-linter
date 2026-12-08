"""Main linter combining all lint checks."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..contract_input import read_contract
from .safety import check_safety
from .sdk_analysis import sdk_context
from .structure import check_structure

# Codes that are always errors regardless of "E" prefix convention.
_ERROR_CODES = frozenset({"GL-S03"})


@dataclass
class LintResult:
    """Result of linting a contract."""

    ok: bool = True
    checks_passed: int = 0
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON output."""
        result: dict[str, Any] = {
            "ok": self.ok,
            "passed": self.checks_passed,
        }
        if self.warnings:
            result["warnings"] = self.warnings
        return result


def lint_contract(
    contract_path: Path | str,
    progress_callback: Callable[[int, int], None] | None = None,
) -> LintResult:
    """
    Run all lint checks on a contract.

    Args:
        contract_path: A contract file, or a multi-file contract's directory or `.zip`
        progress_callback: Optional callback for the download of the GenVM release

    Returns:
        LintResult with warnings
    """
    contract_path = Path(contract_path)

    if not contract_path.exists():
        return LintResult(
            ok=False,
            warnings=[{"code": "E100", "msg": f"Contract not found: {contract_path}"}],
        )

    try:
        contract = read_contract(contract_path)
    except Exception as e:  # a damaged archive raises from zlib, zipfile or the codec alike
        return LintResult(
            ok=False,
            warnings=[{"code": "E101", "msg": f"Error reading contract: {e}"}],
        )
    source = contract.source
    all_warnings: list[dict[str, Any]] = []
    checks_passed = 0

    ctx = sdk_context(contract, progress_callback)

    # Run safety checks
    safety_warnings = check_safety(source, ctx)
    if safety_warnings:
        for w in safety_warnings:
            all_warnings.append(
                {
                    "code": w.code,
                    "msg": w.msg,
                    "line": w.line,
                    "col": w.col,
                }
            )
    else:
        checks_passed += 1

    # Run structure checks
    structure_warnings = check_structure(source, ctx, contract)
    if structure_warnings:
        for w in structure_warnings:
            all_warnings.append(
                {
                    "code": w.code,
                    "msg": w.msg,
                    "line": w.line,
                    "col": getattr(w, "col", 0),
                }
            )
    else:
        checks_passed += 1

    # Syntax check (via ast.parse)
    try:
        import ast

        ast.parse(source)
        checks_passed += 1
    except SyntaxError as e:
        all_warnings.append(
            {
                "code": "E001",
                "msg": f"Syntax error: {e.msg}",
                "line": e.lineno or 1,
            }
        )

    has_errors = any(
        w.get("code", "").startswith("E") or w.get("code") in _ERROR_CODES for w in all_warnings
    )

    return LintResult(
        ok=not has_errors,
        checks_passed=checks_passed,
        warnings=all_warnings,
    )
