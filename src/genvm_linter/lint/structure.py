"""Structure checks: the contract header, the contract class, public methods and storage types."""

import ast
from dataclasses import dataclass
from pathlib import Path

from ..contract_input import ContractInput, from_source
from .interp import ClsDef, ClsV, ExtV
from .sdk_analysis import (
    Analysis,
    SchemaFacts,
    SdkContext,
    SdkSource,
    analyze,
    context_for,
    schema_facts,
    storage_facts,
)

_SDK_RUNNERS = ("py-genlayer", "py-genlayer-multi")
# what a new contract declares, as the GenVM docs write it
_NEW_CONTRACT_VERSION = "v0.4.0"


@dataclass
class StructureWarning:
    """A structure warning from analysis."""

    code: str
    msg: str
    line: int
    col: int = 0


def _header_warnings(contract: ContractInput) -> list[StructureWarning]:
    where = "runner.json" if contract.multi_file else "header"
    if not contract.has_header:
        return [
            StructureWarning(
                "W010", f'Missing contract dependency {where} ({{ "Depends": ... }})', 1
            )
        ]
    out: list[StructureWarning] = []
    if not any(runner in contract.dependencies for runner in _SDK_RUNNERS):
        out.append(StructureWarning("W011", f"Missing py-genlayer dependency in {where}", 1))
    if contract.version is None:
        line = "a `version` file" if contract.multi_file else "a first comment line"
        out.append(
            StructureWarning(
                "W010",
                "Missing GenVM version line; the contract is checked against the line its pinned runner "
                f"belongs to, else the newest. Add {line} such as `{_NEW_CONTRACT_VERSION}`, "
                "or `v0.2.16` for a v0.2 contract",
                1,
            )
        )
    elif contract.version_parts() is None:
        out.append(
            StructureWarning(
                "E028",
                f"Malformed GenVM version `{contract.version}` in {contract.version_origin}; "
                f"GenVM expects vMAJOR.MINOR.PATCH, such as `{_NEW_CONTRACT_VERSION}`",
                1,
            )
        )
    return out


def _method_warnings(
    analysis: Analysis, cls: ClsDef, schema: SchemaFacts
) -> list[StructureWarning]:
    out: list[StructureWarning] = []
    assert cls.node is not None
    for node in cls.node.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        name = node.name
        public = analysis.is_public(cls, name)

        def warn(code: str, msg: str, at: ast.AST | None = None, method: ast.stmt = node) -> None:
            where = at if at is not None else method
            out.append(
                StructureWarning(
                    code,
                    msg,
                    getattr(where, "lineno", method.lineno),
                    getattr(where, "col_offset", 0),
                )
            )

        sdk_error = schema.public_name_error(name) if public and schema.public_name_error else None
        if name in schema.rejected_methods:
            warn("E019", f"Method '{name}': {schema.rejected_methods[name]}")
        elif sdk_error is not None:
            warn("E012" if name == "__init__" else "E013", f"Method '{name}': {sdk_error}")
        # older lines keep the check inside get_schema, where it cannot be run alone
        elif public and schema.public_name_error is None and name == "__init__":
            warn("E012", "__init__ must be private (remove @gl.public decorator)")
        elif public and schema.public_name_error is None and name.startswith("__"):
            warn("E013", f"Public method '{name}' cannot start with '__'")
        if public and analysis.is_readonly(cls, name) and node.returns is None:
            warn("W020", f"View method '{name}' should have return type annotation")
        if public or name == "__init__":
            if node.args.vararg:
                warn("E021", f"Public method '{name}' cannot use *args", node.args.vararg)
            if node.args.kwarg:
                warn("E021", f"Public method '{name}' cannot use **kwargs", node.args.kwarg)
            params = node.args.posonlyargs + node.args.args
            if not params or params[0].arg != "self":
                warn("E022", f"Method '{name}' must have 'self' as first parameter")
    # the SDK also rejects a special method the contract inherits from its own base classes
    for base in cls.mro()[1:]:
        if not base.is_user or base.node is None:
            continue
        for node in base.node.body:
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in schema.rejected_methods
            ):
                out.append(
                    StructureWarning(
                        "E019",
                        f"Method '{node.name}' inherited by '{cls.name}': "
                        f"{schema.rejected_methods[node.name]}",
                        node.lineno,
                        node.col_offset,
                    )
                )
    return out


class _StorageChecker:
    """Storage field types, checked the way the SDK's storage builder does."""

    def __init__(self, analysis: Analysis, sdk: SdkSource):
        self.analysis = analysis
        self.facts = storage_facts(sdk)
        self.warnings: list[StructureWarning] = []
        self.visited: set[ClsDef] = set()
        # classes already reported for a missing storage decorator
        self.unallowed: set[ClsDef] = set()

    def check_class(self, cls: ClsDef) -> None:
        if cls in self.visited or cls.node is None:
            return
        self.visited.add(cls)
        for stmt in cls.node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                self._check_type(stmt.annotation, stmt.target.id, stmt)

    def _check_type(self, expr: ast.expr, field_name: str, at: ast.stmt) -> None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            try:
                expr = ast.parse(expr.value, mode="eval").body
            except SyntaxError:
                return
        if isinstance(expr, ast.BinOp):
            self._check_type(expr.left, field_name, at)
            self._check_type(expr.right, field_name, at)
            return
        if isinstance(expr, ast.Subscript):
            self._check_type(expr.value, field_name, at)
            elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
            for elt in self._stored_args(expr.value, elts):
                self._check_type(elt, field_name, at)
            return
        if not isinstance(expr, (ast.Name, ast.Attribute)):
            return
        for value in self.analysis.resolve(expr):
            if isinstance(value, ExtV) and value.path.startswith("builtins."):
                builtin = value.path.split(".", 1)[1]
                message = self.facts.forbidden.get(builtin)
                if message is not None:
                    code = "E015" if builtin == "int" else "E016"
                    self.warnings.append(
                        StructureWarning(
                            code,
                            f"Storage field '{field_name}' cannot use '{builtin}': {message}",
                            at.lineno,
                            at.col_offset,
                        )
                    )
            elif isinstance(value, ClsV) and value.cls.is_user:
                cls = value.cls
                if (
                    cls not in self.unallowed
                    and not self.analysis.interp.is_contract_class(cls)
                    and not self.analysis.storage_allowed(cls)
                ):
                    self.unallowed.add(cls)
                    decorator = self.facts.allow_decorator or "storage allow"
                    node = cls.node
                    self.warnings.append(
                        StructureWarning(
                            "E014",
                            f"Class '{cls.name}' used in storage needs the SDK's @{decorator} decorator",
                            node.lineno if node else at.lineno,
                            node.col_offset if node else at.col_offset,
                        )
                    )
                self.check_class(cls)

    def _stored_args(self, base: ast.expr, elts: list[ast.expr]) -> list[ast.expr]:
        """Type arguments the SDK class stores: those its own fields mention."""
        for value in self.analysis.resolve(base):
            if not isinstance(value, ClsV) or value.cls.is_user or value.cls.node is None:
                continue
            cls = value.cls
            if cls.name in self.facts.element_origins:
                return elts
            params = cls.module.type_params.get(value.cls.node.lineno)
            if not params:
                continue
            used = {
                node.id
                for klass in cls.mro()
                for annotation in klass.annotations.values()
                for node in ast.walk(annotation)
                if isinstance(node, ast.Name)
            }
            return [elt for param, elt in zip(params, elts, strict=False) if param in used]
        return elts


def check_structure(
    source: str | Path,
    sdk: SdkSource | SdkContext | None = None,
    contract: ContractInput | None = None,
) -> list[StructureWarning]:
    """
    Check the contract header, class, public methods and storage types.

    Args:
        source: Contract source code or path to contract file
        sdk: The SDK to check against; resolved from the contract when omitted
        contract: The contract as read from disk, whose version and runner pick the SDK of a multi-file contract

    Returns:
        List of structure warnings
    """
    if isinstance(source, Path):
        source = source.read_text()
    contract = contract or from_source(source)

    warnings = _header_warnings(contract)

    try:
        ast.parse(source)
    except SyntaxError:
        return warnings

    ctx = context_for(source, sdk, contract)
    if isinstance(sdk, SdkContext) or sdk is None:
        warnings.extend(StructureWarning(code, msg, 1) for code, msg in ctx.version_diagnostics)
    if ctx.sdk is None:
        return warnings

    analysis = analyze(source, ctx.sdk)
    contracts = analysis.contract_classes()
    # the SDK allows one contract per module
    for cls in contracts[1:]:
        assert cls.node is not None
        warnings.append(
            StructureWarning(
                "E011",
                f"Multiple contracts in module; '{cls.name}' should be in separate file",
                cls.node.lineno,
                cls.node.col_offset,
            )
        )
    storage = _StorageChecker(analysis, ctx.sdk)
    schema = schema_facts(ctx.sdk)
    for cls in contracts:
        warnings.extend(_method_warnings(analysis, cls, schema))
        storage.check_class(cls)
    warnings.extend(storage.warnings)
    return warnings
