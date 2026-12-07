"""
Backwards-compatible linter API for studio integration.

Wraps the new lint/validate modules with the old GenVMLinter interface.
"""

from pathlib import Path

from .contract_input import ContractInput, from_source, read_contract
from .lint.safety import check_safety
from .lint.sdk_analysis import sdk_context
from .lint.structure import check_structure
from .rules import Severity, ValidationResult


class GenVMLinter:
    """Main linter class for GenVM intelligent contracts.

    Provides backwards-compatible API for studio integration.
    Runs the lint layer, which checks the contract against the SDK source of its GenVM line.
    """

    def __init__(self):
        """Initialize the linter."""

    def lint_file(self, filepath: str | Path) -> list[ValidationResult]:
        """Lint a contract file, or a multi-file contract's directory, `__init__.py` or `.zip`.

        Args:
            filepath: Path to the contract

        Returns:
            List of validation results
        """
        filepath = Path(filepath)

        if not filepath.exists():
            return [
                ValidationResult(
                    rule_id="E100",
                    message=f"File not found: {filepath}",
                    severity=Severity.ERROR,
                    line=1,
                    column=0,
                    filename=str(filepath),
                )
            ]

        try:
            contract = read_contract(filepath)
        except Exception as e:
            return [
                ValidationResult(
                    rule_id="E101",
                    message=f"Error reading file: {e}",
                    severity=Severity.ERROR,
                    line=1,
                    column=0,
                    filename=str(filepath),
                )
            ]

        return self.lint_source(contract.source, str(filepath), contract=contract)

    def lint_source(
        self,
        source_code: str,
        filename: str | None = None,
        *,
        contract: ContractInput | None = None,
    ) -> list[ValidationResult]:
        """Lint Python source code.

        Args:
            source_code: Python source code to lint
            filename: Optional filename for error reporting
            contract: The contract as read from disk, for the version and runner of a multi-file one

        Returns:
            List of validation results
        """
        results: list[ValidationResult] = []

        # Syntax check first
        try:
            import ast

            ast.parse(source_code)
        except SyntaxError as e:
            results.append(
                ValidationResult(
                    rule_id="E001",
                    message=f"Syntax error: {e.msg}",
                    severity=Severity.ERROR,
                    line=e.lineno or 1,
                    column=e.offset or 0,
                    filename=filename,
                    suggestion="Fix the syntax error before other checks can run.",
                )
            )
            return results  # Can't continue with syntax errors

        contract = contract or from_source(source_code)
        ctx = sdk_context(contract)

        # Safety checks (unusable imports, non-determinism)
        safety_warnings = check_safety(source_code, ctx)
        for w in safety_warnings:
            severity = (
                Severity.ERROR
                if (w.code.startswith("E") or w.code == "GL-S03")
                else Severity.WARNING
            )
            results.append(
                ValidationResult(
                    rule_id=w.code,
                    message=w.msg,
                    severity=severity,
                    line=w.line,
                    column=w.col,
                    filename=filename,
                    suggestion=_get_suggestion(w.code),
                )
            )

        # Structure checks (contract class, decorators)
        structure_warnings = check_structure(source_code, ctx, contract)
        for w in structure_warnings:
            severity = (
                Severity.ERROR
                if (w.code.startswith("E") or w.code == "GL-S03")
                else Severity.WARNING
            )
            results.append(
                ValidationResult(
                    rule_id=w.code,
                    message=w.msg,
                    severity=severity,
                    line=w.line,
                    column=w.col,
                    filename=filename,
                    suggestion=_get_suggestion(w.code),
                )
            )

        return results


def _get_suggestion(code: str) -> str | None:
    """Get suggestion text for a warning code."""
    suggestions = {
        "W001": "Remove the import: GenVM has no network, processes or threads. Use gl.nondet.web for HTTP.",
        "W002": "Do not rely on this randomness being secret: deterministic mode seeds it from the transaction.",
        "W004": 'Raise gl.vm.UserError("message") so the caller sees the reason.',
        "W010": (
            "Start the contract with the GenVM version line and the runner header, e.g. "
            '# v0.4.0 then # { "Depends": "py-genlayer:<hash>" }; '
            "a multi-file contract keeps them in `version` and `runner.json`."
        ),
        "W011": "Add the py-genlayer (or py-genlayer-multi) runner to the contract header.",
        "W012": "Declare the line the contract is written for and the release ships, e.g. # v0.4.0.",
        "W100": "Make the GenVM release reachable (network, cache, GENVM_VERSION or GENVM_PREBUILT_DIR).",
        "E010": (
            "Run non-deterministic calls inside gl.eq_principle.* or gl.vm.run_nondet_default "
            "(gl.vm.run_nondet on v0.2), and return only the result validators must agree on."
        ),
        "E011": "Move each contract class to its own file.",
        "E012": "Remove @gl.public decorator from __init__ method.",
        "E013": "Rename method to not start with '__' or make it private.",
        "E014": "Decorate the class with the SDK's storage decorator (gl.storage.allow since v0.3).",
        "E015": "Use bigint or one of the sized integers (u64, u256, i64, ...) for storage fields.",
        "E016": "Use DynArray instead of list, TreeMap instead of dict.",
        "E019": "Remove the special method; GenVM v0.4 contracts have no receive hook.",
        "W020": "Add return type annotation to view method for schema generation.",
        "E021": "Remove *args/**kwargs from public method signature.",
        "E022": "Add 'self' as first parameter.",
        "E023": "Emit messages, events and deployments outside the non-deterministic block.",
        "E024": "Call other contracts outside the non-deterministic block and pass the result in.",
        "E025": "Cannot nest run_nondet/eq_principle inside a non-deterministic block.",
        "E026": "Return the value from the non-deterministic block and write storage after it.",
        "E027": "Register runners outside the non-deterministic block.",
        "E028": "Name a GenVM major the release ships as vMAJOR.MINOR.PATCH, e.g. # v0.4.0 or # v0.2.16.",
        "E029": "Pin runner hashes of the line the GenVM version selects, or fix the version line.",
        "E030": (
            "Use the name the SDK of the contract's line defines, or fix the version line; "
            "the v0.4 migration guide maps v0.2 names to v0.4 ones."
        ),
        "GL-S03": (
            "Return only the fields validators must agree on from a strict_eq block, "
            "or use gl.eq_principle.prompt_comparative / prompt_non_comparative for LLM and web outputs."
        ),
    }
    return suggestions.get(code)


__all__ = ["GenVMLinter"]
