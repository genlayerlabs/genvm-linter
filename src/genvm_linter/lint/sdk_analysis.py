"""Rules whose facts come from running the contract against the real SDK source."""

from __future__ import annotations

import ast
import types
from collections.abc import Callable
from dataclasses import dataclass, field

from ..contract_input import ContractInput, from_source
from .interp import (
    BudgetExceeded,
    ClsDef,
    ClsV,
    ConstV,
    ExtV,
    FnDef,
    FuncV,
    HostEvent,
    InstV,
    Interpreter,
    Mode,
    ModuleDef,
    Value,
    WrapV,
)
from .sdk_source import SdkIndex, SdkSource, parse_sdk_file

# gl_call methods by the mode they need, from the Requirements of each message in the GenVM spec
# (spec/02-execution-environment/03-wasi_genlayer_sdk/02-gl_call.rst); the SDK carries no marker for them.
# Names from older lines are kept so their SDKs are checked too.
DET_ONLY_CODES: dict[str, str] = {
    "EmitExternalMessage": "E023",
    "EmitInternalMessage": "E023",
    "EmitInternalDeployMessage": "E023",
    "EmitEvent": "E023",
    "PostMessage": "E023",
    "DeployContract": "E023",
    "EthSend": "E023",
    "CallContract": "E024",
    "ExternalCall": "E024",
    "EthCall": "E024",
    "RunNondet": "E025",
    "RegisterRunner": "E027",
    "storage_write": "E026",
}
NONDET_ONLY = frozenset({"WebRender", "WebRequest", "ExecPrompt", "ExecPromptTemplate"})

# The SDK compares strict_eq results by equality but exposes no marker for it, so it is found by its API name
_STRICT_EQ_APIS = (
    ("genlayer.eq_principle", "strict_eq"),
    ("genlayer.gl.eq_principle", "strict_eq"),
)
# Markers the SDK's decorators set and its schema and storage builders read
PUBLIC_ATTR = "__gl_public__"
READONLY_ATTR = "__gl_readonly__"
ALLOW_STORAGE_ATTR = "__gl_allow_storage__"

NONDET_MESSAGES = {
    "E023": "message emission is forbidden in non-deterministic contexts",
    "E024": "inter-contract calls are forbidden in non-deterministic contexts",
    "E025": "nested non-deterministic blocks are forbidden",
    "E026": "storage writes are forbidden in non-deterministic contexts",
    "E027": "runner registration is forbidden in non-deterministic contexts",
}


@dataclass
class Finding:
    code: str
    msg: str
    line: int
    col: int = 0


@dataclass
class Analysis:
    interp: Interpreter
    module: ModuleDef
    tree: ast.Module
    incomplete: str | None = None
    # events of functions no entry point reaches, run as deterministic code to check what they contain
    unreached_events: list[HostEvent] = field(default_factory=list)
    _scalars: set[str] | None = None

    # -- facts for structure rules ---------------------------------------------

    def contract_classes(self) -> list[ClsDef]:
        return [
            cls
            for node, cls in self.interp.user_classes.items()
            if self.interp.is_contract_class(cls) and node in self.tree.body
        ]

    def method_attrs(self, cls: ClsDef, name: str) -> dict[str, set[Value]]:
        out: dict[str, set[Value]] = {}
        for value in cls.ns.get(name, set()):
            funcs = value.funcs if isinstance(value, WrapV) else {value}
            for fn in funcs:
                if isinstance(fn, FuncV):
                    for key, values in self.interp.fn_attrs.get((fn.fn, fn.closure_id), {}).items():
                        out.setdefault(key, set()).update(values)
        return out

    def is_public(self, cls: ClsDef, name: str) -> bool:
        return ConstV(True) in self.method_attrs(cls, name).get(PUBLIC_ATTR, set())

    def is_readonly(self, cls: ClsDef, name: str) -> bool:
        return ConstV(True) in self.method_attrs(cls, name).get(READONLY_ATTR, set())

    def storage_allowed(self, cls: ClsDef) -> bool:
        return any(
            ConstV(True) in klass.attrs.get(ALLOW_STORAGE_ATTR, set()) for klass in cls.mro()
        )

    def resolve(self, node: ast.expr) -> set[Value]:
        """Values a module-level name or dotted name refers to in the contract."""
        from .interp import Scope

        return self.interp.eval(node, Scope(self.module, None), quiet=True)

    def missing_name_findings(self) -> list[Finding]:
        """Names the contract takes from the SDK that the SDK of its line does not define."""
        return sorted(
            (
                Finding(
                    "E030",
                    f"`{name}` is not defined by `{module}` in the SDK of this contract's GenVM line",
                    getattr(node, "lineno", 1),
                    getattr(node, "col_offset", 0),
                )
                for node, (name, module) in self.interp.missing.items()
            ),
            key=lambda f: (f.line, f.col),
        )

    # -- non-determinism rules ----------------------------------------------------

    def nondet_findings(self) -> list[Finding]:
        interp = self.interp
        findings: dict[tuple[str, int, int], Finding] = {}

        def add(code: str, msg: str, node: ast.AST) -> None:
            key = (code, getattr(node, "lineno", 1), getattr(node, "col_offset", 0))
            findings.setdefault(key, Finding(code, msg, key[1], key[2]))

        for event in interp.top_events:
            self._classify(event, add)
        for event in self.unreached_events:
            # the mode an unreached function runs in is unknown; that of its nested non-deterministic blocks is not
            if event.mode is Mode.NONDET:
                self._classify(event, add)
        for stmt, desc, fn in interp.storage_writes:
            add(
                "E026",
                f"{desc} in '{_fn_name(fn)}' reachable from non-deterministic block; "
                f"{NONDET_MESSAGES['E026']}",
                stmt,
            )
        for finding in self._strict_eq_findings():
            findings.setdefault((finding.code, finding.line, finding.col), finding)
        return sorted(findings.values(), key=lambda f: (f.line, f.col, f.code))

    def _classify(self, event: HostEvent, add) -> None:
        site = event.site
        if site is None:
            return
        fn = self.interp.site_fn.get(site)
        call = _call_text(site)
        if event.method in NONDET_ONLY and event.mode is Mode.DET:
            where = "at module level" if fn is None else f"in '{_fn_name(fn)}'"
            add(
                "E010",
                f"{call} {where} is non-deterministic ({event.method}) but is reachable from "
                "deterministic code, outside any non-deterministic block",
                site,
            )
        elif event.mode is Mode.NONDET and event.method in DET_ONLY_CODES:
            code = DET_ONLY_CODES[event.method]
            add(
                code,
                f"{call} in '{_fn_name(fn)}' reachable from non-deterministic block; "
                f"{NONDET_MESSAGES[code]}",
                site,
            )

    # -- GL-S03 -----------------------------------------------------------------------

    def _strict_eq_values(self) -> set[Value]:
        out: set[Value] = set()
        for module, name in _STRICT_EQ_APIS:
            if self.interp.module(module) is None:
                continue
            for value in self.interp.module_attr(module, name):
                out.add(value)
                if isinstance(value, FuncV):
                    out |= self.interp.get_attr(value, "lazy")
        return out

    def _strict_eq_findings(self) -> list[Finding]:
        strict = self._strict_eq_values()
        if not strict:
            return []
        out: list[Finding] = []
        for site, callees in self.interp.site_callees.items():
            if not isinstance(site, ast.Call) or not site.args or not (callees & strict):
                continue
            for target in self._user_fns(site):
                raw = self._raw_return(target, depth=0)
                if raw is not None:
                    call_name, nondet_line = raw
                    out.append(
                        Finding(
                            "GL-S03",
                            f"GL-S03: strict_eq on line {site.lineno} wraps a function that returns raw "
                            f"non-deterministic output ({call_name} on line {nondet_line}). Strict "
                            "equality will fail across validators. Reduce the output to the fields that "
                            "matter, or use gl.eq_principle.prompt_comparative / "
                            "prompt_non_comparative.",
                            site.lineno,
                            site.col_offset,
                        )
                    )
                    break
        return out

    def _user_fns(self, site: ast.Call) -> list[FnDef]:
        args = self.interp.site_args.get(site)
        if not args:
            return []
        return [v.fn for v in args[0] if isinstance(v, FuncV) and v.fn.is_user]

    def _scalar_result_fields(self) -> set[str]:
        """Fields the SDK annotates as numbers on what its non-deterministic calls return, e.g. a status code."""
        if self._scalars is not None:
            return self._scalars
        scalars: set[str] = set()
        for site, events in self.interp.site_events.items():
            if not {e.method for e in events} & NONDET_ONLY:
                continue
            for callee in self.interp.site_callees.get(site, set()):
                if not isinstance(callee, FuncV) or callee.fn.is_user:
                    continue
                for fn in {callee, *self.interp.get_attr(callee, "lazy")}:
                    if (
                        isinstance(fn, FuncV)
                        and not isinstance(fn.fn.node, ast.Lambda)
                        and fn.fn.node.returns
                    ):
                        scalars |= self._scalar_fields(fn.fn.node.returns, fn.fn.module)
        self._scalars = scalars
        return scalars

    def _scalar_fields(self, annotation: ast.expr, module: ModuleDef) -> set[str]:
        out: set[str] = set()
        names = [
            node for node in ast.walk(annotation) if isinstance(node, (ast.Name, ast.Attribute))
        ]
        for node in names:
            for value in self.interp.eval_annotation(node, module):
                if not isinstance(value, ClsV):
                    continue
                for klass in value.cls.mro():
                    for field_name, field_type in klass.annotations.items():
                        if isinstance(field_type, ast.Name) and field_type.id in (
                            "int",
                            "bool",
                            "float",
                        ):
                            out.add(field_name)
        return out

    def _raw_return(self, fn: FnDef, depth: int) -> tuple[str, int] | None:
        node = fn.node
        if isinstance(node, ast.Lambda):
            return self._raw_expr(node.body, {}, depth)
        assigns = _collect_assigns(node.body)
        # greatest fixpoint: a variable is raw when every assignment to it is raw, itself included
        raw_vars: dict[str, tuple[str, int]] = dict.fromkeys(assigns, _ASSUMED)
        changed = True
        while changed:
            changed = False
            for var, exprs in assigns.items():
                if var not in raw_vars:
                    continue
                hits = [self._raw_expr(e, raw_vars, depth) for e in exprs]
                if any(h is None for h in hits):
                    del raw_vars[var]
                    changed = True
                    continue
                real = next((h for h in hits if h is not None and h is not _ASSUMED), None)
                if real is None:
                    continue
                if raw_vars[var] is _ASSUMED:
                    raw_vars[var] = real
                    changed = True
        raw_vars = {var: hit for var, hit in raw_vars.items() if hit is not _ASSUMED}
        for ret in _iter_returns(node.body):
            if ret.value is not None:
                hit = self._raw_expr(ret.value, raw_vars, depth)
                if hit is not None:
                    return hit
        return None

    def _raw_expr(
        self, expr: ast.expr, raw_vars: dict[str, tuple[str, int]], depth: int
    ) -> tuple[str, int] | None:
        """Whether expr is the whole non-deterministic output, possibly decoded or parsed."""
        if isinstance(expr, ast.Await):
            return self._raw_expr(expr.value, raw_vars, depth)
        if isinstance(expr, ast.Name):
            return raw_vars.get(expr.id)
        if isinstance(expr, ast.Attribute):
            if expr.attr in self._scalar_result_fields():
                return None
            return self._raw_expr(expr.value, raw_vars, depth)
        if not isinstance(expr, ast.Call):
            return None
        methods = {e.method for e in self.interp.site_events.get(expr, set())}
        callees = self.interp.site_callees.get(expr, set())
        if methods & NONDET_ONLY and not any(
            isinstance(c, FuncV) and c.fn.is_user for c in callees
        ):
            return _call_text(expr, bare=True), expr.lineno
        if isinstance(expr.func, ast.Attribute) and expr.func.attr in _PASS_THROUGH_METHODS:
            return self._raw_expr(expr.func.value, raw_vars, depth)
        if (
            any(isinstance(c, ExtV) and c.path in _PASS_THROUGH_FUNCS for c in callees)
            and expr.args
        ):
            return self._raw_expr(expr.args[0], raw_vars, depth)
        if depth == 0:
            for callee in callees:
                if isinstance(callee, FuncV) and callee.fn.is_user:
                    hit = self._raw_return(callee.fn, depth + 1)
                    if hit is not None:
                        return hit
        return None


_ASSUMED = ("", 0)

# Conversions that keep the whole payload, so their result is as raw as their input
_PASS_THROUGH_METHODS = frozenset({"decode", "strip", "json"})
_PASS_THROUGH_FUNCS = frozenset({"json.loads", "builtins.str", "builtins.bytes"})


def _collect_assigns(body: list[ast.stmt]) -> dict[str, list[ast.expr]]:
    out: dict[str, list[ast.expr]] = {}
    for node in _walk_own(body):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).append(node.value)
                else:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            out.setdefault(name.id, []).append(ast.Constant(None))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            out.setdefault(node.target.id, []).append(node.value)
        elif isinstance(node, (ast.AugAssign,)) and isinstance(node.target, ast.Name):
            out.setdefault(node.target.id, []).append(ast.Constant(None))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.With)):
            targets = (
                [node.target]
                if isinstance(node, (ast.For, ast.AsyncFor))
                else [i.optional_vars for i in node.items if i.optional_vars is not None]
            )
            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        out.setdefault(name.id, []).append(ast.Constant(None))
    return out


def _iter_returns(body: list[ast.stmt]):
    for node in _walk_own(body):
        if isinstance(node, ast.Return):
            yield node


def _walk_own(body: list[ast.stmt]):
    """Nodes of a function body, not descending into nested functions or classes."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _fn_name(fn: FnDef | None) -> str:
    return "<module>" if fn is None else fn.qualname


def _call_text(site: ast.AST, bare: bool = False) -> str:
    if isinstance(site, ast.Call):
        text = ast.unparse(site.func)
        if len(text) > 60:
            text = "..." + text[-57:]
        return text if bare else f"{text}()"
    return type(site).__name__


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

_indexes: dict[SdkSource, SdkIndex] = {}
_analyses: dict[tuple[str, SdkSource], Analysis] = {}


def analyze(source: str, sdk: SdkSource) -> Analysis:
    """Run the contract against the SDK; cached per source and SDK."""
    key = (source, sdk)
    if key in _analyses:
        return _analyses[key]
    index = _indexes.setdefault(sdk, SdkIndex(sdk))
    tree = ast.parse(source)
    interp = Interpreter(index)
    from .interp import ModuleDef

    analysis = Analysis(interp, ModuleDef("contract", tree, is_user=True), tree)
    notes: list[str] = []
    try:
        analysis.module = interp.load_user_module(tree)
        _run_entry_points(analysis)
    except (BudgetExceeded, RecursionError):
        notes.append("the analysis ran out of budget; non-determinism rules are incomplete")
    except Exception as exc:
        # a construct the interpreter does not model must not take the whole lint down
        notes.append(
            f"the analysis stopped on {type(exc).__name__}: {exc}; SDK-sourced rules are incomplete"
        )
    if index.unparsable:
        names = ", ".join(sorted(index.unparsable))
        notes.append(f"SDK modules could not be parsed ({names}); results may be incomplete")
    siblings = sorted(
        "." * node.level + (node.module or "")
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level > 0
    )
    if siblings:
        notes.append(
            f"the contract's own modules ({', '.join(dict.fromkeys(siblings))}) are not followed; "
            "what runs in them is unchecked"
        )
    analysis.incomplete = "; ".join(notes) or None
    if len(_analyses) > 16:
        _analyses.clear()
    _analyses[key] = analysis
    return analysis


def _run_entry_points(analysis: Analysis) -> None:
    interp = analysis.interp
    # what the VM calls: public methods and special methods of the contract
    for cls in analysis.contract_classes():
        inst = InstV(cls, "root")
        for name, values in cls.ns.items():
            if not (name.startswith("__") or analysis.is_public(cls, name)):
                continue
            for value in values:
                for func in _methods(value, cls, inst):
                    interp.run_root(func)
    # then everything never reached, to check its nested non-deterministic blocks and the SDK names it uses
    live = len(interp.top_events)
    done: set[ast.AST] = set()
    while True:
        pending = [
            node
            for node in interp.user_fns
            if node not in interp.executed and node not in done and interp.created.get(node)
        ]
        if not pending:
            break
        for node in pending:
            done.add(node)
            func = interp.created[node][0]
            fn = func.fn
            if fn.cls is not None and func.bound is None and not isinstance(fn.node, ast.Lambda):
                params = fn.node.args.posonlyargs + fn.node.args.args
                if params and params[0].arg == "self":
                    func = FuncV(fn, func.closure, func.closure_id, InstV(fn.cls, "root"))
                elif params and params[0].arg == "cls":
                    func = FuncV(fn, func.closure, func.closure_id, ClsV(fn.cls))
            interp.run_root(func)
    analysis.unreached_events = interp.top_events[live:]
    del interp.top_events[live:]


def _methods(value: Value, cls: ClsDef, inst: InstV) -> list[FuncV]:
    if isinstance(value, FuncV):
        return [FuncV(value.fn, value.closure, value.closure_id, inst)]
    if isinstance(value, WrapV):
        out = []
        for fn in value.funcs:
            if isinstance(fn, FuncV):
                bound = (
                    None
                    if value.kind == "staticmethod"
                    else (ClsV(cls) if value.kind == "classmethod" else inst)
                )
                out.append(FuncV(fn.fn, fn.closure, fn.closure_id, bound))
        return out
    return []


# ---------------------------------------------------------------------------
# Facts read from the SDK's storage builder
# ---------------------------------------------------------------------------


@dataclass
class StorageFacts:
    # builtin type name -> the SDK's error for it in storage
    forbidden: dict[str, str]
    # the decorator that marks a class for storage
    allow_decorator: str | None
    # generic classes the builder special-cases (`origin is DynArray`), building every type argument
    element_origins: set[str] = field(default_factory=set)


_storage_facts: dict[SdkSource, StorageFacts] = {}


def storage_facts(sdk: SdkSource) -> StorageFacts:
    """Scan the SDK's storage modules for `if cls is <builtin>: raise ...('msg')` and the marker setter."""
    if sdk in _storage_facts:
        return _storage_facts[sdk]
    index = _indexes.setdefault(sdk, SdkIndex(sdk))
    forbidden: dict[str, str] = {}
    allow: str | None = None
    origins: set[str] = set()
    for root in sdk.roots:
        for path in sorted(root.glob("genlayer/**/storage/**/*.py")):
            rel = path.relative_to(root).with_suffix("")
            name = ".".join(rel.parts[:-1] if rel.name == "__init__" else rel.parts)
            parsed = index.find(name)
            if parsed is None:
                continue
            for node in ast.walk(parsed.tree):
                if isinstance(node, ast.If):
                    hit = _forbidden_builtin(node)
                    if hit is not None:
                        forbidden.setdefault(*hit)
                    origins |= _special_origin(node.test)
                elif isinstance(node, ast.FunctionDef) and _sets_allow_marker(node, parsed.tree):
                    allow = allow or node.name
    facts = StorageFacts(forbidden, allow, origins)
    _storage_facts[sdk] = facts
    return facts


def _forbidden_builtin(node: ast.If) -> tuple[str, str] | None:
    test = node.test
    if not (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Is)
        and isinstance(test.comparators[0], ast.Name)
        and test.comparators[0].id in ("int", "list", "dict", "float", "set", "tuple")
    ):
        return None
    for stmt in node.body:
        if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call):
            for arg in stmt.exc.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    return test.comparators[0].id, arg.value
    return None


def _special_origin(test: ast.expr) -> set[str]:
    """`origin is X` / `cls.origin is X` where X is a class the module names."""
    if not (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Is)
        and isinstance(test.comparators[0], ast.Name)
    ):
        return set()
    left = test.left
    name = (
        left.attr
        if isinstance(left, ast.Attribute)
        else left.id if isinstance(left, ast.Name) else ""
    )
    if name != "origin":
        return set()
    return {test.comparators[0].id}


def _sets_allow_marker(node: ast.FunctionDef, module: ast.Module) -> bool:
    constants = {
        target.id
        for stmt in module.body
        if isinstance(stmt, ast.Assign)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value == ALLOW_STORAGE_ATTR
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    for call in ast.walk(node):
        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == "setattr"
            and len(call.args) == 3
        ):
            name = call.args[1]
            if (isinstance(name, ast.Name) and name.id in constants) or (
                isinstance(name, ast.Constant) and name.value == ALLOW_STORAGE_ATTR
            ):
                return not node.name.startswith("_") and node.name != "generate_storage"
    return False


# ---------------------------------------------------------------------------
# Modules the SDK imports
# ---------------------------------------------------------------------------

_sdk_imports: dict[SdkSource, frozenset[str]] = {}


def sdk_imports(sdk: SdkSource) -> frozenset[str]:
    """Absolute module names the `genlayer*` packages import, with their parent packages.

    Other libraries the runners ship, such as cloudpickle, are left out: a module they import, such as `threading`,
    is no more usable for being importable.
    """
    if sdk in _sdk_imports:
        return _sdk_imports[sdk]
    names: set[str] = set()
    for root in sdk.roots:
        for path in root.glob("genlayer*/**/*.py"):
            try:
                tree = parse_sdk_file(path.stem, path, False).tree
            except (OSError, UnicodeDecodeError, SyntaxError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    parts = module.split(".")
                    names.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    _sdk_imports[sdk] = frozenset(names)
    return _sdk_imports[sdk]


# ---------------------------------------------------------------------------
# Facts read by running the SDK's schema checks
# ---------------------------------------------------------------------------

# The leaf module where the SDK keeps the name checks its decorators and get_schema run
_SCHEMA_ATTRS = "genlayer._internal.schema_attrs"


@dataclass
class SchemaFacts:
    # the SDK's error for a public method name, None for an allowed one; None when the SDK has no such check
    public_name_error: Callable[[str], str | None] | None = None
    # special method name -> the SDK's error for a contract that defines it
    rejected_methods: dict[str, str] = field(default_factory=dict)


_schema_facts: dict[SdkSource, SchemaFacts] = {}


def schema_facts(sdk: SdkSource) -> SchemaFacts:
    """Run the SDK's own name checks, from a leaf module that imports nothing, on probe names."""
    if sdk in _schema_facts:
        return _schema_facts[sdk]
    facts = SchemaFacts()
    _schema_facts[sdk] = facts
    parsed = _indexes.setdefault(sdk, SdkIndex(sdk)).find(_SCHEMA_ATTRS)
    if parsed is None or any(
        isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(parsed.tree)
    ):
        return facts
    namespace: dict[str, object] = {"__name__": _SCHEMA_ATTRS}
    try:
        exec(compile(parsed.tree, str(parsed.path), "exec"), namespace)
    except Exception:
        return facts
    checks = {
        name: value
        for name, value in namespace.items()
        if isinstance(value, types.FunctionType) and value.__module__ == _SCHEMA_ATTRS
    }
    public_name_error = checks.pop("public_name_error", None)
    if public_name_error is not None:
        facts.public_name_error = _guarded(public_name_error)
    dunders = {
        node.value
        for node in ast.walk(parsed.tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("__")
        and node.value.endswith("__")
        and node.value.strip("_").isidentifier()
    }
    for check in checks.values():
        if check.__code__.co_argcount != 1:
            continue
        for name in sorted(dunders):
            try:
                check(type("Probe", (), {name: None}))
            except TypeError as exc:
                facts.rejected_methods.setdefault(name, str(exc))
            except Exception:
                continue
    return facts


def _guarded(check: Callable[[str], object]) -> Callable[[str], str | None]:
    def run(name: str) -> str | None:
        try:
            result = check(name)
        except Exception:
            return None
        return result if isinstance(result, str) else None

    return run


# ---------------------------------------------------------------------------
# What the lint rules see
# ---------------------------------------------------------------------------


@dataclass
class SdkContext:
    """The SDK resolved for one contract, or why it could not be."""

    sdk: SdkSource | None = None
    unavailable: str | None = None
    version_diagnostics: list[tuple[str, str]] = field(default_factory=list)


def sdk_context(contract: ContractInput, progress_callback=None) -> SdkContext:
    from .sdk_source import SdkUnavailable, resolve_sdk

    try:
        sdk, diagnostics = resolve_sdk(contract, progress_callback)
    except SdkUnavailable as exc:
        return SdkContext(unavailable=str(exc), version_diagnostics=exc.diagnostics)
    return SdkContext(sdk=sdk, version_diagnostics=diagnostics)


def context_for(
    source: str, sdk: SdkSource | SdkContext | None, contract: ContractInput | None = None
) -> SdkContext:
    if isinstance(sdk, SdkContext):
        return sdk
    if isinstance(sdk, SdkSource):
        return SdkContext(sdk=sdk)
    return sdk_context(contract or from_source(source))


def unavailable_message(reason: str) -> str:
    return (
        "SDK-sourced rules skipped: the SDK of this contract's GenVM line is unavailable "
        f"({reason}). Rules about non-determinism, public methods and storage did not run"
    )
