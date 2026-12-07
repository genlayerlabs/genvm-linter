"""Abstract interpreter over a contract and the real SDK source it imports.

It runs the contract's code and every SDK function the contract reaches on abstract values, so that facts like
"this call ends in a `RunNondet` host call whose payload runs this lambda" come from the SDK itself. Values are sets;
an empty set means unknown. Instances are abstracted by allocation site.
"""

from __future__ import annotations

import ast
import builtins
import enum
import typing
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from .sdk_source import ParsedModule, SdkIndex

# The WASI imports through which the SDK reaches the host (spec: wasi_genlayer_sdk functions)
WASI_MODULE = "_genlayer_wasi"
HOST_CALL = f"{WASI_MODULE}.gl_call"
STORAGE_WRITE = f"{WASI_MODULE}.storage_write"

# Python container methods that mutate their receiver; on a contract field they write storage
STORAGE_MUTATORS = frozenset(
    {"append", "clear", "extend", "insert", "pop", "popitem", "remove", "setdefault", "update"}
)
_CONTAINER_FILLERS = frozenset({"update", "setdefault", "append", "extend", "insert", "add"})
# What `function.__get__` returns when called: the function bound to its argument
_BIND = "<bind>"
_TRY_NODES: tuple[type, ...] = (ast.Try, getattr(ast, "TryStar", ast.Try))
_TYPE_ALIAS: type | None = getattr(ast, "TypeAlias", None)

_MAX_DEPTH = 48
_MAX_STEPS = 400_000
_MAX_VARIANTS = 16


class Mode(enum.Enum):
    DET = "deterministic"
    NONDET = "non-deterministic"


class BudgetExceeded(Exception):
    pass


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------


class ModuleDef:
    def __init__(self, name: str, tree: ast.Module, is_user: bool, is_package: bool = False):
        self.name = name
        self.tree = tree
        self.is_user = is_user
        self.is_package = is_package
        self.globals: dict[str, set[Value]] = {}
        self.loaded = False
        # its body ran to the end, so its globals are all there
        self.complete = False
        # a star import from outside the SDK binds names the analysis cannot see
        self.opaque = False
        # SDK modules it star-imports from
        self.star_sources: list[str] = []
        self._bound_names: frozenset[str] | None = None
        self.type_params: dict[int, tuple[str, ...]] = {}
        self._dynamic_names: frozenset[str] | None = None
        self.lazy_annotations = any(
            isinstance(stmt, ast.ImportFrom)
            and stmt.module == "__future__"
            and any(alias.name == "annotations" for alias in stmt.names)
            for stmt in tree.body
        )

    def binds(self, name: str) -> bool:
        """Whether any statement of the module, at any depth, binds name."""
        if self._bound_names is None:
            names: set[str] = set()
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    names.add(node.id)
                elif isinstance(node, ast.arg):
                    names.add(node.arg)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(node.name)
                elif isinstance(node, (ast.MatchAs, ast.MatchStar, ast.ExceptHandler)):
                    if node.name:
                        names.add(node.name)
                elif type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple"):
                    # PEP 695 type parameters, 3.12+ only
                    names.add(getattr(node, "name", ""))
                elif isinstance(node, ast.MatchMapping) and node.rest:
                    names.add(node.rest)
                elif isinstance(node, (ast.Global, ast.Nonlocal)):
                    names.update(node.names)
                elif isinstance(node, ast.alias):
                    names.add(node.asname or node.name.split(".")[0])
            self._bound_names = frozenset(names)
        return name in self._bound_names

    def may_define(self, name: str) -> bool:
        """Whether the module may define name beyond what its body binds.

        A `global` statement in a function may; so may a module `__getattr__` or `globals()`, for every name the
        module spells as a string.
        """
        if self._dynamic_names is None:
            dynamic = any(
                isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__"
                for stmt in self.tree.body
            ) or any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "globals"
                for node in ast.walk(self.tree)
            )
            names = {
                name
                for node in ast.walk(self.tree)
                if isinstance(node, ast.Global)
                for name in node.names
            }
            if dynamic:
                names |= {
                    node.value
                    for node in ast.walk(self.tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)
                }
            self._dynamic_names = frozenset(names)
        return name in self._dynamic_names

    def __repr__(self) -> str:
        return f"<module {self.name}>"


class FnDef:
    def __init__(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
        module: ModuleDef,
        qualname: str,
        cls: ClsDef | None,
    ):
        self.node = node
        self.module = module
        self.qualname = qualname
        self.cls = cls

    @property
    def is_user(self) -> bool:
        return self.module.is_user

    @property
    def name(self) -> str:
        return "<lambda>" if isinstance(self.node, ast.Lambda) else self.node.name

    def __repr__(self) -> str:
        return f"<fn {self.module.name}.{self.qualname}>"


class ClsDef:
    def __init__(self, name: str, module: ModuleDef, qualname: str, node: ast.ClassDef | None):
        self.name = name
        self.module = module
        self.qualname = qualname
        self.node = node
        self.bases: list[ClsDef] = []
        self.ns: dict[str, set[Value]] = {}
        self.annotations: dict[str, ast.expr] = {}
        self.attrs: dict[str, set[Value]] = {}
        # values of any attribute missing from ns, for classes built by `type(name, bases, props)`
        self.wild: set[Value] = set()

    @property
    def is_user(self) -> bool:
        return self.module.is_user

    def mro(self) -> list[ClsDef]:
        out: list[ClsDef] = []
        pending: list[ClsDef] = [self]
        while pending:
            cur = pending.pop(0)
            if cur in out:
                continue
            out.append(cur)
            pending.extend(cur.bases)
        return out

    def __repr__(self) -> str:
        return f"<class {self.module.name}.{self.qualname}>"


class Scope:
    def __init__(self, module: ModuleDef, parent: Scope | None, is_class: bool = False):
        self.module = module
        self.parent = parent
        self.is_class = is_class
        self.vars: dict[str, set[Value]] = {}


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModV:
    name: str


@dataclass(frozen=True)
class ExtV:
    """An object outside the SDK and the contract: builtins, stdlib, the WASI module."""

    path: str


@dataclass(frozen=True)
class FuncV:
    fn: FnDef
    closure: Scope | None = field(compare=False, hash=False, default=None)
    closure_id: int = 0
    bound: Value | None = None


@dataclass(frozen=True)
class ClsV:
    cls: ClsDef


@dataclass(frozen=True)
class InstV:
    cls: ClsDef
    site: object


@dataclass(frozen=True)
class ConstV:
    value: object


@dataclass(frozen=True)
class DictV:
    site: object
    keys: tuple[str, ...]


@dataclass(frozen=True)
class SeqV:
    site: object


@dataclass(frozen=True)
class TupleV:
    items: tuple[frozenset, ...]


@dataclass(frozen=True)
class PartialV:
    funcs: frozenset
    args: tuple[frozenset, ...]
    kwargs: tuple[tuple[str, frozenset], ...] = ()


@dataclass(frozen=True)
class WrapV:
    """`staticmethod`, `classmethod` or `property` around a function."""

    kind: str
    funcs: frozenset


Value = ModV | ExtV | FuncV | ClsV | InstV | ConstV | DictV | SeqV | TupleV | PartialV | WrapV


@dataclass(frozen=True)
class HostEvent:
    """A host call the analysed code reaches, and the mode it runs in."""

    method: str
    mode: Mode
    site: ast.AST | None


@dataclass
class _Frame:
    fn: FnDef | None
    module: ModuleDef
    mode: Mode
    events: dict[HostEvent, None]  # an ordered set: replays repeat events
    # containers are allocated per frame, so a memoized callee never sees another call's payload
    uid: int = 0


# ---------------------------------------------------------------------------
# Interpreter
# ---------------------------------------------------------------------------


class Interpreter:
    def __init__(self, index: SdkIndex):
        self.index = index
        self.modules: dict[str, ModuleDef | None] = {}
        self.fields: dict[tuple, dict[str, set[Value]]] = {}
        self.fn_attrs: dict[tuple, dict[str, set[Value]]] = {}
        self.stores: dict[object, set[Value]] = {}
        # per dict site: constant key -> values; "*" holds values stored under other keys
        self.dict_items: dict[object, dict[str, set[Value]]] = {}
        # `__dict__` sites of user classes, whose keys are the class's own names
        self.class_dicts: dict[object, ClsDef] = {}
        self.dyn_classes: dict[tuple[int, int], ClsDef] = {}
        self.memo: dict[tuple, tuple[frozenset, tuple[HostEvent, ...]]] = {}
        self.variants: dict[tuple, int] = {}
        self.active: set[tuple] = set()
        self.frames: list[_Frame] = []
        self.steps = 0
        self.frame_uid = 0

        # results
        self.executed: dict[ast.AST, set[Mode]] = {}
        self.created: dict[ast.AST, list[FuncV]] = {}
        self.site_events: dict[ast.AST, set[HostEvent]] = {}
        self.site_callees: dict[ast.AST, set[Value]] = {}
        self.site_fn: dict[ast.AST, FnDef | None] = {}
        self.site_args: dict[ast.AST, list[set[Value]]] = {}
        self.storage_writes: list[tuple[ast.AST, str, FnDef | None]] = []
        self.top_events: list[HostEvent] = []
        self.user_classes: dict[ast.ClassDef, ClsDef] = {}
        self.user_fns: dict[ast.AST, FnDef] = {}
        # contract nodes naming what the SDK does not define: node -> (name, module)
        self.missing: dict[ast.AST, tuple[str, str]] = {}

    # -- modules ------------------------------------------------------------

    def load_user_module(self, tree: ast.Module, name: str = "contract") -> ModuleDef:
        module = ModuleDef(name, tree, is_user=True)
        self.modules[name] = module
        module.loaded = True
        frame = _Frame(None, module, Mode.DET, {})
        self.frames.append(frame)
        try:
            self._exec_block(tree.body, Scope(module, None), module_level=True)
        finally:
            self.frames.pop()
        self.top_events.extend(frame.events)
        return module

    def module(self, name: str) -> ModuleDef | None:
        if name in self.modules:
            return self.modules[name]
        parsed: ParsedModule | None = self.index.find(name)
        if parsed is None:
            self.modules[name] = None
            return None
        module = ModuleDef(name, parsed.tree, is_user=False, is_package=parsed.is_package)
        module.type_params = parsed.type_params
        self.modules[name] = module
        return module

    def _ensure_loaded(self, module: ModuleDef) -> None:
        if module.loaded:
            return
        # as Python does, a submodule runs after its parent packages, which decides the order of import cycles
        parts = module.name.split(".")
        for i in range(1, len(parts)):
            parent = self.module(".".join(parts[:i]))
            if parent is not None:
                self._ensure_loaded(parent)
        if module.loaded:
            return
        module.loaded = True
        self.frames.append(_Frame(None, module, Mode.DET, {}))
        try:
            self._exec_block(module.tree.body, Scope(module, None), module_level=True)
        finally:
            self.frames.pop()
        module.complete = True

    def lacks(self, obj: Value, name: str) -> str | None:
        """The SDK module that certainly has no attribute name, when obj is one or an SDK proxy to one."""
        if (
            isinstance(obj, InstV)
            and not obj.cls.is_user
            and self._class_attr(obj.cls, "__getattr__", None)
        ):
            # a lazy proxy such as v0.2's `gl` forwards to the modules it holds
            held = {
                value
                for values in (
                    *self.fields.get((obj.cls, obj.site), {}).values(),
                    *(
                        v
                        for klass in obj.cls.mro()
                        for v in (*klass.ns.values(), *klass.attrs.values())
                    ),
                )
                for value in values
                if isinstance(value, ModV)
            }
            missing = {self.lacks(value, name) for value in held}
            return (
                None if not held or None in missing else ", ".join(sorted(m for m in missing if m))
            )
        if not isinstance(obj, ModV):
            return None
        module = self.modules.get(obj.name)
        if module is None or module.is_user or not module.complete or module.opaque:
            return None
        if name in module.globals or self.module(f"{obj.name}.{name}") is not None:
            return None
        return None if module.may_define(name) else obj.name

    def _check_module_path(self, node: ast.AST, dotted: str) -> None:
        """Note the first part of a dotted module name that its SDK parent package lacks."""
        parts = dotted.split(".")
        for i in range(1, len(parts)):
            parent = ".".join(parts[:i])
            if self.module(parent) is None:
                return
            if self.module(f"{parent}.{parts[i]}") is None:
                self.import_module(parent)
                self._note_missing(node, {ModV(parent)}, parts[i])
                return

    def _check_unbound(self, node: ast.Name, module: ModuleDef, values: set[Value]) -> None:
        """Note a bare name that only an SDK star import could have bound, and did not."""
        name = node.id
        if (
            values != {ExtV(f"builtins.{name}")}
            or not module.is_user
            or not module.star_sources
            or module.opaque
            or hasattr(builtins, name)
            or (name.startswith("__") and name.endswith("__"))
            or module.binds(name)
            or not all(self.modules[source] is not None for source in module.star_sources)
        ):
            return
        sources = ", ".join(f"{source} (star import)" for source in module.star_sources)
        self.missing.setdefault(node, (name, sources))

    def _note_missing(self, node: ast.AST, owners: set[Value], name: str) -> None:
        if not owners or not self._in_user_code():
            return
        modules = {self.lacks(owner, name) for owner in owners}
        if None not in modules:
            self.missing.setdefault(node, (name, ", ".join(sorted(m for m in modules if m))))

    def import_module(self, name: str) -> set[Value]:
        module = self.module(name)
        if module is None:
            return {ExtV(name)}
        self._ensure_loaded(module)
        return {ModV(name)}

    def module_attr(self, name: str, attr: str) -> set[Value]:
        module = self.module(name)
        if module is None:
            return {ExtV(f"{name}.{attr}")}
        self._ensure_loaded(module)
        if attr in module.globals:
            return set(module.globals[attr])
        sub = f"{name}.{attr}"
        if self.module(sub) is not None:
            return self.import_module(sub)
        return set()

    def _resolve_relative(self, module: ModuleDef, level: int, target: str | None) -> str:
        if level == 0:
            return target or ""
        parts = module.name.split(".")
        if not module.is_package:
            parts = parts[:-1]
        if level > 1:
            parts = parts[: len(parts) - (level - 1)]
        base = ".".join(parts)
        if target:
            return f"{base}.{target}" if base else target
        return base

    # -- frames and events ----------------------------------------------------

    @property
    def frame(self) -> _Frame:
        return self.frames[-1]

    def _tick(self) -> None:
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise BudgetExceeded

    def _emit(self, method: str, mode: Mode, site: ast.AST) -> None:
        self.frame.events[HostEvent(method, mode, site if self._in_user_code() else None)] = None

    def run_root(self, func: FuncV, mode: Mode = Mode.DET) -> None:
        """Run a function as an entry point, with unknown arguments."""
        frame = _Frame(None, func.fn.module, mode, {})
        self.frames.append(frame)
        try:
            self.invoke(func, [], {}, mode, unknown_args=True)
        finally:
            self.frames.pop()
        self.top_events.extend(frame.events)

    # -- statements -------------------------------------------------------------

    def _exec_block(
        self, body: Iterable[ast.stmt], scope: Scope, module_level: bool = False
    ) -> None:
        for stmt in body:
            self._exec(stmt, scope, module_level)

    def _bind(self, scope: Scope, name: str, values: set[Value], replace: bool) -> None:
        is_module = scope.parent is None and not scope.is_class
        target = scope.module.globals if is_module else scope.vars
        if replace or name not in target:
            target[name] = set(values)
        else:
            target[name] |= values

    def _exec(self, stmt: ast.stmt, scope: Scope, straight: bool) -> None:
        self._tick()
        replace = straight
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._bind(scope, stmt.name, self._define_function(stmt, scope), replace)
        elif isinstance(stmt, ast.ClassDef):
            self._bind(scope, stmt.name, self._define_class(stmt, scope), replace)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                self._check_module_path(stmt, alias.name)
                if alias.asname:
                    self._bind(scope, alias.asname, self.import_module(alias.name), replace)
                else:
                    self.import_module(alias.name)
                    top = alias.name.split(".")[0]
                    self._bind(scope, top, self.import_module(top), replace)
        elif isinstance(stmt, ast.ImportFrom):
            source = self._resolve_relative(scope.module, stmt.level, stmt.module)
            self._check_module_path(stmt, source)
            for alias in stmt.names:
                if alias.name == "*":
                    if self.module(source) is None:
                        scope.module.opaque = True
                    else:
                        scope.module.star_sources.append(source)
                    for name, values in self._star(source):
                        self._bind(scope, name, values, replace)
                    continue
                values = self.module_attr(source, alias.name)
                if not values and self.module(source) is not None:
                    self._note_missing(stmt, {ModV(source)}, alias.name)
                self._bind(scope, alias.asname or alias.name, values, replace)
        elif isinstance(stmt, ast.Assign):
            values = self.eval(stmt.value, scope)
            for target in stmt.targets:
                self._assign(target, values, scope, replace, stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if scope.is_class and isinstance(stmt.target, ast.Name):
                self._class_annotation(scope, stmt.target.id, stmt.annotation)
            if scope.is_class or (scope.parent is None):
                # Python evaluates class and module annotations, not those of locals
                self._eval_user_annotations([stmt.annotation], scope)
            if stmt.value is not None:
                self._assign(stmt.target, self.eval(stmt.value, scope), scope, replace, stmt)
            elif not isinstance(stmt.target, ast.Name):
                self._check_storage_write(stmt.target, scope, stmt)
        elif isinstance(stmt, ast.AugAssign):
            values = self.eval(stmt.value, scope)
            self._check_storage_write(stmt.target, scope, stmt)
            if isinstance(stmt.target, ast.Name):
                self._bind(scope, stmt.target.id, values, replace=False)
            else:
                self._eval_target_object(stmt.target, scope)
        elif isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                self._check_storage_write(target, scope, stmt)
        elif isinstance(stmt, ast.Expr):
            self.eval(stmt.value, scope)
        elif isinstance(stmt, ast.Return):
            if stmt.value is not None:
                values = self.eval(stmt.value, scope)
                scope.vars.setdefault("<return>", set()).update(values)
        elif isinstance(stmt, ast.If):
            self.eval(stmt.test, scope)
            self._exec_branches([stmt.body, stmt.orelse], scope)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            items = self._iterate(self.eval(stmt.iter, scope))
            self._assign(stmt.target, items, scope, False, stmt)
            self._exec_branches([stmt.body, stmt.orelse], scope)
        elif isinstance(stmt, ast.While):
            self.eval(stmt.test, scope)
            self._exec_branches([stmt.body, stmt.orelse], scope)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                values = self.eval(item.context_expr, scope)
                if item.optional_vars is not None:
                    self._assign(item.optional_vars, values, scope, False, stmt)
            self._exec_block(stmt.body, scope, straight)
        elif isinstance(stmt, _TRY_NODES):
            stmt = typing.cast(ast.Try, stmt)  # ast.TryStar has the same fields
            self._exec_branches([stmt.body], scope)
            for handler in stmt.handlers:
                if handler.type is not None:
                    self.eval(handler.type, scope)
                if handler.name:
                    self._bind(scope, handler.name, set(), replace=False)
                self._exec_branches([handler.body], scope)
            self._exec_branches([stmt.orelse, stmt.finalbody], scope)
        elif isinstance(stmt, ast.Raise):
            if stmt.exc is not None:
                self.eval(stmt.exc, scope)
        elif isinstance(stmt, ast.Assert):
            self.eval(stmt.test, scope)
        elif isinstance(stmt, ast.Match):
            self.eval(stmt.subject, scope)
            self._exec_branches([case.body for case in stmt.cases], scope)
        elif _TYPE_ALIAS is not None and isinstance(stmt, _TYPE_ALIAS):
            # `type X = ...` (3.12+); older interpreters see the `X = ...` it is downgraded to
            name = getattr(stmt, "name", None)
            if isinstance(name, ast.Name):
                self._bind(scope, name.id, set(), replace)

    def _exec_branches(self, bodies: list[list[ast.stmt]], scope: Scope) -> None:
        for body in bodies:
            for stmt in body:
                self._exec(stmt, scope, False)

    def _star(self, module_name: str) -> Iterator[tuple[str, set[Value]]]:
        module = self.module(module_name)
        if module is None:
            return
        self._ensure_loaded(module)
        names: list[str] = []
        for value in module.globals.get("__all__", set()):
            for item in self._iterate({value}):
                if isinstance(item, ConstV) and isinstance(item.value, str):
                    names.append(item.value)
        if not names:
            names = [name for name in module.globals if not name.startswith("_")]
        for name in names:
            yield name, self.module_attr(module_name, name)

    def _class_annotation(self, scope: Scope, name: str, annotation: ast.expr) -> None:
        owner = scope.vars.get("<class>")
        if owner:
            for value in owner:
                if isinstance(value, ClsV):
                    value.cls.annotations[name] = annotation

    # -- assignment -----------------------------------------------------------------

    def _assign(
        self, target: ast.expr, values: set[Value], scope: Scope, replace: bool, stmt: ast.stmt
    ) -> None:
        if isinstance(target, ast.Name):
            self._bind(scope, target.id, values, replace)
        elif isinstance(target, (ast.Tuple, ast.List)):
            items = self._iterate(values)
            for i, elt in enumerate(target.elts):
                if isinstance(elt, ast.Starred):
                    self._assign(elt.value, set(), scope, replace, stmt)
                    continue
                part = set(items)
                for value in values:
                    if isinstance(value, TupleV) and i < len(value.items):
                        part |= value.items[i]
                self._assign(elt, part, scope, replace, stmt)
        elif isinstance(target, ast.Attribute):
            self._check_storage_write(target, scope, stmt)
            for obj in self.eval(target.value, scope):
                self._set_attr(obj, target.attr, values)
        elif isinstance(target, ast.Subscript):
            self._check_storage_write(target, scope, stmt)
            objs = self.eval(target.value, scope)
            self.eval(target.slice, scope)
            key = target.slice.value if isinstance(target.slice, ast.Constant) else None
            for obj in objs:
                if isinstance(obj, (DictV, SeqV)):
                    self.stores.setdefault(obj.site, set()).update(values)
                if isinstance(obj, DictV):
                    items = self.dict_items.setdefault(obj.site, {})
                    items.setdefault(key if isinstance(key, str) else "*", set()).update(values)
        elif isinstance(target, ast.Starred):
            self._assign(target.value, set(), scope, replace, stmt)

    def _eval_target_object(self, target: ast.expr, scope: Scope) -> None:
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            self.eval(target.value, scope)

    def _set_attr(self, obj: Value, name: str, values: set[Value]) -> None:
        if isinstance(obj, InstV):
            self.fields.setdefault((obj.cls, obj.site), {}).setdefault(name, set()).update(values)
        elif isinstance(obj, ClsV):
            obj.cls.attrs.setdefault(name, set()).update(values)
        elif isinstance(obj, FuncV):
            self.fn_attrs.setdefault(self._fn_key(obj), {}).setdefault(name, set()).update(values)
        elif isinstance(obj, ModV):
            module = self.module(obj.name)
            if module is not None:
                module.globals.setdefault(name, set()).update(values)

    @staticmethod
    def _fn_key(fn: FuncV) -> tuple:
        return (fn.fn, fn.closure_id)

    def _check_storage_write(
        self, target: ast.expr, scope: Scope, stmt: ast.AST, mutator: str | None = None
    ) -> None:
        frame = self.frame
        if frame.fn is None or not frame.fn.is_user or frame.mode is not Mode.NONDET:
            return
        desc = self._contract_field_path(target, scope)
        if desc is not None:
            if mutator is not None:
                desc = f"{desc}.{mutator}()"
            self.storage_writes.append((stmt, desc, frame.fn))

    def _contract_field_path(self, target: ast.expr, scope: Scope) -> str | None:
        """`self.f`, `self.f[k]`, `self.f.g` and the like, when the root object is the contract."""
        node = target
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            inner = node.value
            if isinstance(node, ast.Attribute) and any(
                self.is_contract_instance(v) for v in self.eval(inner, scope, quiet=True)
            ):
                return f"{ast.unparse(inner)}.{node.attr}"
            node = inner
        return None

    def is_contract_instance(self, value: Value) -> bool:
        return isinstance(value, InstV) and self.is_contract_class(value.cls)

    @staticmethod
    def is_contract_class(klass: ClsDef) -> bool:
        return klass.is_user and any(
            not base.is_user and base.name == "Contract" for base in klass.mro()
        )

    # -- definitions ----------------------------------------------------------------

    def _qualname(self, scope: Scope, name: str) -> str:
        prefix = scope.vars.get("<qualname>")
        for value in prefix or ():
            if isinstance(value, ConstV):
                return f"{value.value}.{name}"
        return name

    def _owner_class(self, scope: Scope) -> ClsDef | None:
        for value in scope.vars.get("<class>", ()) if scope.is_class else ():
            if isinstance(value, ClsV):
                return value.cls
        return None

    def _make_fn(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, scope: Scope
    ) -> FuncV:
        owner = self._owner_class(scope)
        name = "<lambda>" if isinstance(node, ast.Lambda) else node.name
        fn = self.user_fns.get(node) if scope.module.is_user else None
        if fn is None:
            fn = FnDef(node, scope.module, self._qualname(scope, name), owner)
            if scope.module.is_user:
                self.user_fns[node] = fn
        # methods do not see the class body; module-level functions see only the globals
        closure = scope.parent if scope.is_class else scope
        if closure is not None and closure.parent is None and not closure.is_class:
            closure = None
        value = FuncV(fn, closure, id(closure) if closure is not None else 0)
        if scope.module.is_user:
            self.created.setdefault(node, []).append(value)
        return value

    def _define_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, scope: Scope
    ) -> set[Value]:
        values: set[Value] = {self._make_fn(node, scope)}
        params = node.args
        self._eval_user_annotations(
            [
                arg.annotation
                for arg in (
                    *params.posonlyargs,
                    *params.args,
                    *params.kwonlyargs,
                    *(a for a in (params.vararg, params.kwarg) if a is not None),
                )
                if arg.annotation is not None
            ]
            + ([node.returns] if node.returns is not None else []),
            scope,
        )
        for dec in reversed(node.decorator_list):
            values = self._decorate(dec, values, scope)
        return values

    def _eval_user_annotations(self, annotations: list[ast.expr], scope: Scope) -> None:
        """Evaluate annotations Python evaluates at definition, so their names are checked."""
        if not scope.module.is_user or scope.module.lazy_annotations:
            return
        for annotation in annotations:
            self.eval(annotation, scope)

    def _decorate(self, dec: ast.expr, values: set[Value], scope: Scope) -> set[Value]:
        decorators = self.eval(dec, scope)
        out: set[Value] = set()
        for decorator in decorators:
            if isinstance(decorator, ExtV):
                kind = decorator.path.rsplit(".", 1)[-1]
                if kind in ("staticmethod", "classmethod", "property", "cached_property"):
                    out.add(
                        WrapV("property" if kind == "cached_property" else kind, frozenset(values))
                    )
                elif kind in ("setter", "getter", "deleter"):
                    out.add(WrapV("property", frozenset()))
                else:
                    out |= values
                continue
            if isinstance(decorator, WrapV):
                out |= values
                continue
            result = self.call({decorator}, [values], {}, dec)
            out |= result if result else values
        if not decorators:
            out = values
        return out

    def _define_class(self, node: ast.ClassDef, scope: Scope) -> set[Value]:
        cls = self.user_classes.get(node) if scope.module.is_user else None
        if cls is None:
            cls = ClsDef(node.name, scope.module, self._qualname(scope, node.name), node)
            if scope.module.is_user:
                self.user_classes[node] = cls
        for base in node.bases:
            for value in self.eval(base, scope):
                if isinstance(value, ClsV) and value.cls not in cls.bases and value.cls is not cls:
                    cls.bases.append(value.cls)
        for kw in node.keywords:
            self.eval(kw.value, scope)
        body = Scope(scope.module, scope, is_class=True)
        body.vars["<class>"] = {ClsV(cls)}
        body.vars["<qualname>"] = {ConstV(cls.qualname)}
        for stmt in node.body:
            self._exec(stmt, body, True)
        cls.ns = {k: v for k, v in body.vars.items() if not k.startswith("<")}
        values: set[Value] = {ClsV(cls)}
        for dec in reversed(node.decorator_list):
            values = self._decorate(dec, values, scope)
        return values

    # -- name lookup ----------------------------------------------------------------

    def lookup(self, name: str, scope: Scope) -> set[Value]:
        cur: Scope | None = scope
        first = True
        while cur is not None:
            if cur.parent is None and not cur.is_class:
                break
            if (first or not cur.is_class) and name in cur.vars:
                return set(cur.vars[name])
            first = False
            cur = cur.parent
        module = scope.module
        if name in module.globals:
            return set(module.globals[name])
        return {ExtV(f"builtins.{name}")}

    # -- expressions ------------------------------------------------------------------

    def eval(self, node: ast.expr, scope: Scope, quiet: bool = False) -> set[Value]:
        self._tick()
        if quiet:
            return self._eval_quiet(node, scope)
        if isinstance(node, ast.Name):
            values = self.lookup(node.id, scope)
            self._check_unbound(node, scope.module, values)
            return values
        if isinstance(node, ast.Constant):
            return (
                {ConstV(node.value)}
                if isinstance(node.value, (str, int, bool, type(None)))
                else set()
            )
        if isinstance(node, ast.Attribute):
            out: set[Value] = set()
            owners = self.eval(node.value, scope)
            for obj in owners:
                out |= self.get_attr(obj, node.attr)
            if not out:
                self._note_missing(node, owners, node.attr)
            return out
        if isinstance(node, ast.Call):
            return self._eval_call(node, scope)
        if isinstance(node, ast.Lambda):
            return {self._make_fn(node, scope)}
        if isinstance(node, ast.Dict):
            keys = tuple(
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            )
            site = (node, self.frame.uid)
            store = self.stores.setdefault(site, set())
            items = self.dict_items.setdefault(site, {})
            for key, value in zip(node.keys, node.values, strict=True):
                if key is not None:
                    self.eval(key, scope)
                values = self.eval(value, scope)
                store |= values
                name = key.value if isinstance(key, ast.Constant) else None
                items.setdefault(name if isinstance(name, str) else "*", set()).update(values)
            return {DictV(site, keys)}
        if isinstance(node, (ast.List, ast.Set)):
            site = (node, self.frame.uid)
            store = self.stores.setdefault(site, set())
            for elt in node.elts:
                store |= self.eval(elt.value if isinstance(elt, ast.Starred) else elt, scope)
            return {SeqV(site)}
        if isinstance(node, ast.Tuple):
            items = []
            for elt in node.elts:
                if isinstance(elt, ast.Starred):
                    self.eval(elt.value, scope)
                    items.append(frozenset())
                else:
                    items.append(frozenset(self.eval(elt, scope)))
            return {TupleV(tuple(items))}
        if isinstance(node, ast.Subscript):
            objs = self.eval(node.value, scope)
            self.eval(node.slice, scope)
            out = set()
            for obj in objs:
                if isinstance(obj, (ClsV, ExtV)):
                    out.add(obj)
                elif isinstance(obj, DictV) and obj.site in self.class_dicts:
                    cls = self.class_dicts[obj.site]
                    for name in _matching_names(cls.ns, node.slice):
                        out |= cls.ns[name]
                elif isinstance(obj, (SeqV, DictV)):
                    out |= self.stores.get(obj.site, set())
                elif isinstance(obj, TupleV):
                    for item in obj.items:
                        out |= item
            return out
        if isinstance(node, (ast.BoolOp,)):
            out = set()
            for value in node.values:
                out |= self.eval(value, scope)
            return out
        if isinstance(node, ast.IfExp):
            self.eval(node.test, scope)
            return self.eval(node.body, scope) | self.eval(node.orelse, scope)
        if isinstance(node, ast.NamedExpr):
            values = self.eval(node.value, scope)
            self._bind(scope, node.target.id, values, replace=False)
            return values
        if isinstance(node, (ast.Await,)):
            return self.eval(node.value, scope)
        if isinstance(node, ast.Starred):
            return self.eval(node.value, scope)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self._eval_comprehension(node, scope)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self.eval(child, scope)
        return set()

    def _eval_quiet(self, node: ast.expr, scope: Scope) -> set[Value]:
        """Evaluate names and attributes only, without calling anything."""
        if isinstance(node, ast.Name):
            return self.lookup(node.id, scope)
        if isinstance(node, ast.Attribute):
            out: set[Value] = set()
            for obj in self._eval_quiet(node.value, scope):
                if isinstance(obj, InstV):
                    out |= self.fields.get((obj.cls, obj.site), {}).get(node.attr, set())
                    out |= self._annotated_field(obj.cls, node.attr, obj.site)
                elif isinstance(obj, (ModV, ClsV)):
                    out |= self.get_attr(obj, node.attr)
            return out
        return set()

    def _eval_comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp, scope: Scope
    ) -> set[Value]:
        inner = Scope(scope.module, scope)
        for gen in node.generators:
            items = self._iterate(self.eval(gen.iter, inner))
            self._assign(gen.target, items, inner, False, ast.Pass())
            for cond in gen.ifs:
                self.eval(cond, inner)
        site = (node, self.frame.uid)
        store = self.stores.setdefault(site, set())
        if isinstance(node, ast.DictComp):
            self.eval(node.key, inner)
            store |= self.eval(node.value, inner)
            return {DictV(site, ())}
        store |= self.eval(node.elt, inner)
        return {SeqV(site)}

    def _iterate(self, values: set[Value]) -> set[Value]:
        out: set[Value] = set()
        for value in values:
            if isinstance(value, (SeqV, DictV)):
                out |= self.stores.get(value.site, set())
            elif isinstance(value, TupleV):
                for item in value.items:
                    out |= item
        return out

    # -- attributes -----------------------------------------------------------------

    def get_attr(self, obj: Value, name: str) -> set[Value]:
        if isinstance(obj, ModV):
            return self.module_attr(obj.name, name)
        if isinstance(obj, ExtV):
            return {ExtV(f"{obj.path}.{name}")}
        if isinstance(obj, ClsV):
            if name == "__dict__" and obj.cls.is_user:
                site = ("__dict__", obj.cls)
                self.class_dicts[site] = obj.cls
                return {DictV(site, tuple(obj.cls.ns))}
            return self._class_attr(obj.cls, name, None)
        if isinstance(obj, InstV):
            own = self.fields.get((obj.cls, obj.site), {}).get(name)
            if own:
                return set(own)
            found = self._class_attr(obj.cls, name, obj)
            if found:
                return found
            annotated = self._annotated_field(obj.cls, name, obj.site)
            if annotated:
                return annotated
            for getter in self._class_attr(obj.cls, "__getattr__", obj):
                return self.call({getter}, [{ConstV(name)}], {}, None)
            return set()
        if isinstance(obj, FuncV):
            found = set(self.fn_attrs.get(self._fn_key(obj), {}).get(name, set()))
            if not found and name == "__get__":
                return {PartialV(frozenset({ExtV(_BIND)}), (frozenset({obj}),))}
            return found
        if isinstance(obj, PartialV):
            return set()
        if isinstance(obj, (DictV, SeqV)):
            return {ExtV(f"<container>.{name}")}
        return set()

    def _dynamic_attr(self, obj: Value, key: ast.expr | None) -> set[Value]:
        """`getattr(obj, key)` with a computed key: every member of a user class the key can name."""
        if isinstance(obj, InstV):
            cls, inst = obj.cls, obj
        elif isinstance(obj, ClsV):
            cls, inst = obj.cls, None
        else:
            return set()
        if not cls.is_user:
            return set()
        names: dict[str, None] = {}
        for klass in cls.mro():
            names.update(dict.fromkeys(klass.ns))
            names.update(dict.fromkeys(klass.attrs))
        own = self.fields.get((cls, inst.site), {}) if inst is not None else {}
        names.update(dict.fromkeys(own))
        out: set[Value] = set()
        for name in _matching_names(names, key):
            out |= set(own[name]) if name in own else self._class_attr(cls, name, inst)
        return out

    def _class_attr(self, cls: ClsDef, name: str, inst: InstV | None) -> set[Value]:
        for klass in cls.mro():
            if name in klass.ns:
                return self._bind_member(klass.ns[name], cls, inst)
            if name in klass.attrs:
                return set(klass.attrs[name])
        for klass in cls.mro():
            if klass.wild:
                return self._bind_member(klass.wild, cls, inst)
        return set()

    def _bind_member(self, values: set[Value], cls: ClsDef, inst: InstV | None) -> set[Value]:
        out: set[Value] = set()
        for value in values:
            if isinstance(value, WrapV):
                for fn in value.funcs:
                    if not isinstance(fn, FuncV):
                        continue
                    if value.kind == "staticmethod":
                        out.add(fn)
                    elif value.kind == "classmethod":
                        out.add(FuncV(fn.fn, fn.closure, fn.closure_id, ClsV(cls)))
                    elif value.kind == "property" and inst is not None:
                        out |= self.call(
                            {FuncV(fn.fn, fn.closure, fn.closure_id, inst)}, [], {}, None
                        )
            elif isinstance(value, FuncV) and inst is not None and value.bound is None:
                out.add(FuncV(value.fn, value.closure, value.closure_id, inst))
            else:
                out.add(value)
        return out

    def _annotated_field(self, cls: ClsDef, name: str, site: object) -> set[Value]:
        for klass in cls.mro():
            annotation = klass.annotations.get(name)
            if annotation is None:
                continue
            out: set[Value] = set()
            for value in self.eval_annotation(annotation, klass.module):
                if isinstance(value, ClsV):
                    out.add(InstV(value.cls, (site, klass, name)))
            return out
        return set()

    def eval_annotation(self, annotation: ast.expr, module: ModuleDef) -> set[Value]:
        node = annotation
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return set()
        while isinstance(node, ast.Subscript):
            node = node.value
        if isinstance(node, (ast.Name, ast.Attribute)):
            return self._eval_quiet(node, Scope(module, None))
        return set()

    # -- calls ----------------------------------------------------------------------

    def _in_user_code(self) -> bool:
        frame = self.frame
        return frame.fn.is_user if frame.fn is not None else frame.module.is_user

    def _eval_call(self, node: ast.Call, scope: Scope) -> set[Value]:
        if isinstance(node.func, ast.Attribute) and node.func.attr in STORAGE_MUTATORS:
            self._check_storage_write(node.func.value, scope, node, mutator=node.func.attr)
        funcs = self.eval(node.func, scope)
        frame = self.frame
        user = self._in_user_code()
        if any(isinstance(f, ExtV) and f.path in (HOST_CALL, STORAGE_WRITE) for f in funcs):
            self._host_call(node, funcs, scope)
            return set()
        args: list[set[Value]] = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                for value in self.eval(arg.value, scope):
                    if isinstance(value, TupleV):
                        args.extend(set(item) for item in value.items)
                        break
                else:
                    args.append(set())
            else:
                args.append(self.eval(arg, scope))
        kwargs = {kw.arg: self.eval(kw.value, scope) for kw in node.keywords if kw.arg is not None}
        for kw in node.keywords:
            if kw.arg is None:
                self.eval(kw.value, scope)
        if isinstance(node.func, ast.Attribute) and node.func.attr in _CONTAINER_FILLERS:
            for obj in self.eval(node.func.value, scope, quiet=True):
                self._container_method(obj, node.func.attr, [*args, *kwargs.values()])
        if user:
            self.site_callees.setdefault(node, set()).update(funcs)
            self.site_fn.setdefault(node, frame.fn)
            recorded = self.site_args.setdefault(node, [])
            for i, values in enumerate(args):
                if i < len(recorded):
                    recorded[i] |= values
                else:
                    recorded.append(set(values))
        if user:
            outer_events = frame.events
            frame.events = {}
            try:
                result = self.call(funcs, args, kwargs, node)
            finally:
                inner, frame.events = frame.events, outer_events
            resolved = [HostEvent(e.method, e.mode, node) if e.site is None else e for e in inner]
            for event in resolved:
                if event.site is node:
                    self.site_events.setdefault(node, set()).add(event)
            frame.events.update(dict.fromkeys(resolved))
            return result
        return self.call(funcs, args, kwargs, node)

    def _host_call(self, node: ast.Call, funcs: set[Value], scope: Scope) -> None:
        mode = self.frame.mode
        if any(isinstance(f, ExtV) and f.path == STORAGE_WRITE for f in funcs):
            self._emit("storage_write", mode, node)
        payloads = self._collect(node.args, scope)
        for value in payloads:
            if not isinstance(value, DictV):
                continue
            for method in value.keys:
                self._emit(method, mode, node)
                child_mode = Mode.NONDET if method == "RunNondet" else mode
                for fn in self._callables_in(value):
                    self._invoke_callable(fn, child_mode)

    def _collect(self, nodes: Iterable[ast.expr], scope: Scope) -> set[Value]:
        """Values a host-call argument is built from, without running the encoders around them."""
        out: set[Value] = set()
        for node in nodes:
            if isinstance(node, ast.Call):
                out |= self._collect(node.args, scope)
                out |= self._collect([kw.value for kw in node.keywords], scope)
            elif isinstance(node, ast.Starred):
                out |= self._collect([node.value], scope)
            else:
                out |= self.eval(node, scope)
        return out

    def _callables_in(self, value: Value, seen: set | None = None) -> set[Value]:
        seen = seen if seen is not None else set()
        out: set[Value] = set()
        if isinstance(value, (DictV, SeqV)):
            if value.site in seen:
                return out
            seen.add(value.site)
            for item in self.stores.get(value.site, set()):
                out |= self._callables_in(item, seen)
        elif isinstance(value, TupleV):
            for item in value.items:
                for v in item:
                    out |= self._callables_in(v, seen)
        elif isinstance(value, (FuncV, PartialV)):
            out.add(value)
        return out

    def _invoke_callable(self, fn: Value, mode: Mode) -> None:
        saved = self.frame.mode
        self.frame.mode = mode
        try:
            self.call({fn}, [], {}, None, unknown_args=True)
        finally:
            self.frame.mode = saved

    def call(
        self,
        funcs: set[Value],
        args: list[set[Value]],
        kwargs: dict[str, set[Value]],
        site: ast.AST | None,
        unknown_args: bool = False,
    ) -> set[Value]:
        out: set[Value] = set()
        frame = self.frame
        user = self._in_user_code()
        for func in funcs:
            if isinstance(func, FuncV):
                out |= self.invoke(func, args, kwargs, frame.mode, unknown_args)
            elif isinstance(func, PartialV):
                merged = {k: set(v) for k, v in func.kwargs}
                merged.update(kwargs)
                out |= self.call(
                    set(func.funcs), [set(a) for a in func.args] + args, merged, site, unknown_args
                )
            elif isinstance(func, ClsV):
                out |= self._instantiate(func.cls, args, kwargs, site)
            elif isinstance(func, InstV):
                for method in self._class_attr(func.cls, "__call__", func):
                    out |= self.call({method}, args, kwargs, site, unknown_args)
            elif isinstance(func, ExtV):
                out |= self._call_external(func.path, args, kwargs, site, user)
        return out

    def _instantiate(
        self,
        cls: ClsDef,
        args: list[set[Value]],
        kwargs: dict[str, set[Value]],
        site: ast.AST | None,
    ) -> set[Value]:
        inst = InstV(cls, site if site is not None else ("<anon>", cls))
        for init in self._class_attr(cls, "__init__", inst):
            self.call({init}, args, kwargs, site)
        return {inst}

    def _call_external(
        self,
        path: str,
        args: list[set[Value]],
        kwargs: dict[str, set[Value]],
        site: ast.AST | None,
        user: bool,
    ) -> set[Value]:
        name = path.rsplit(".", 1)[-1]
        if path == "builtins.setattr" and len(args) >= 3:
            for name_value in args[1]:
                if isinstance(name_value, ConstV) and isinstance(name_value.value, str):
                    for obj in args[0]:
                        self._set_attr(obj, name_value.value, args[2])
            return set()
        if path == "builtins.getattr" and len(args) >= 2:
            out: set[Value] = set()
            dynamic = not args[1]
            for name_value in args[1]:
                if isinstance(name_value, ConstV) and isinstance(name_value.value, str):
                    for obj in args[0]:
                        out |= self.get_attr(obj, name_value.value)
                else:
                    dynamic = True
            if dynamic:
                key = site.args[1] if isinstance(site, ast.Call) and len(site.args) >= 2 else None
                for obj in args[0]:
                    out |= self._dynamic_attr(obj, key)
            if len(args) >= 3:
                out |= args[2]
            return out
        if path == _BIND and args:
            return {
                FuncV(fn.fn, fn.closure, fn.closure_id, obj) if fn.bound is None else fn
                for fn in args[0]
                if isinstance(fn, FuncV)
                for obj in (
                    {v for v in args[1] if isinstance(v, InstV)} if len(args) >= 2 else set()
                )
                or {None}
            }
        if path == "builtins.type" and len(args) == 1:
            return {ClsV(obj.cls) for obj in args[0] if isinstance(obj, InstV)}
        if path == "typing.cast" and len(args) >= 2:
            return set(args[1])
        if path in ("functools.partial",) and args:
            return {
                PartialV(
                    frozenset(args[0]),
                    tuple(frozenset(a) for a in args[1:]),
                    tuple(sorted((k, frozenset(v)) for k, v in kwargs.items())),
                )
            }
        if path == "builtins.type" and len(args) == 3:
            return self._dynamic_class(site, args)
        if (
            name in ("staticmethod", "classmethod", "property")
            and path.startswith("builtins.")
            and args
        ):
            return {WrapV(name, frozenset(args[0]))}
        callables = {
            value
            for values in [*args, *kwargs.values()]
            for value in values
            if isinstance(value, (FuncV, PartialV))
        }
        if user:
            # a callable handed to code we cannot see is assumed to run, in the caller's mode
            for value in callables:
                self.call({value}, [], {}, site, unknown_args=True)
            return set()
        # inside the SDK, a callable passed through a serializer such as cloudpickle stays in the result
        return set(callables)

    def _dynamic_class(self, site: ast.AST | None, args: list[set[Value]]) -> set[Value]:
        key = (id(site), self.frame.uid)
        cls = self.dyn_classes.get(key)
        module = self.frame.module
        if cls is None:
            cls = ClsDef("<dynamic>", module, "<dynamic>", None)
            self.dyn_classes[key] = cls
        for props in args[2]:
            if isinstance(props, DictV):
                for name, values in self.dict_items.get(props.site, {}).items():
                    if name == "*":
                        cls.wild |= values
                    else:
                        cls.ns.setdefault(name, set()).update(values)
        return {ClsV(cls)}

    def _container_method(self, obj: Value, method: str, args: list[set[Value]]) -> None:
        if isinstance(obj, (DictV, SeqV)):
            for values in args:
                for value in values:
                    if isinstance(value, (DictV, SeqV)) and method in ("update", "extend"):
                        self.stores.setdefault(obj.site, set()).update(
                            self.stores.get(value.site, set())
                        )
                        if isinstance(obj, DictV) and isinstance(value, DictV):
                            items = self.dict_items.setdefault(obj.site, {})
                            for name, vals in self.dict_items.get(value.site, {}).items():
                                items.setdefault(name, set()).update(vals)
                    else:
                        self.stores.setdefault(obj.site, set()).add(value)

    # -- invocation -----------------------------------------------------------------

    def invoke(
        self,
        func: FuncV,
        args: list[set[Value]],
        kwargs: dict[str, set[Value]],
        mode: Mode,
        unknown_args: bool = False,
    ) -> set[Value]:
        fn = func.fn
        if len(self.frames) > _MAX_DEPTH:
            return set()
        all_args: list[set[Value]] = ([{func.bound}] if func.bound is not None else []) + args
        key = (
            fn,
            func.closure_id,
            mode,
            tuple(frozenset(a) for a in all_args),
            tuple(sorted((k, frozenset(v)) for k, v in kwargs.items())),
        )
        base = (fn, func.closure_id, mode)
        if key not in self.memo and self.variants.get(base, 0) >= _MAX_VARIANTS:
            # too many variants: forget constants, which vary most and matter least
            all_args = [{v for v in a if not isinstance(v, ConstV)} for a in all_args]
            kwargs = {k: {v for v in a if not isinstance(v, ConstV)} for k, a in kwargs.items()}
            key = (
                *base,
                tuple(frozenset(a) for a in all_args),
                tuple(sorted((k, frozenset(v)) for k, v in kwargs.items())),
            )
        if key in self.memo:
            ret, events = self.memo[key]
            self.frame.events.update(dict.fromkeys(events))
            return set(ret)
        if key in self.active:
            return set()
        self.active.add(key)
        self.variants[base] = self.variants.get(base, 0) + 1
        if fn.is_user:
            self.executed.setdefault(fn.node, set()).add(mode)
        self.frame_uid += 1
        frame = _Frame(fn, fn.module, mode, {}, self.frame_uid)
        self.frames.append(frame)
        try:
            ret = self._run_body(func, all_args, kwargs)
        finally:
            self.frames.pop()
            self.active.discard(key)
        events = tuple(frame.events)
        self.memo[key] = (frozenset(ret), events)
        self.frame.events.update(dict.fromkeys(events))
        return ret

    def _run_body(
        self, func: FuncV, args: list[set[Value]], kwargs: dict[str, set[Value]]
    ) -> set[Value]:
        fn = func.fn
        node = fn.node
        defining = func.closure if func.closure is not None else Scope(fn.module, None)
        scope = Scope(fn.module, defining)
        scope.vars["<qualname>"] = {ConstV(f"{fn.qualname}.<locals>")}
        self._bind_params(node.args, scope, defining, args, kwargs)
        if isinstance(node, ast.Lambda):
            return self.eval(node.body, scope)
        self._exec_block(node.body, scope)
        if _is_generator(node):
            return set()
        return set(scope.vars.get("<return>", set()))

    def _bind_params(
        self,
        params: ast.arguments,
        scope: Scope,
        defining: Scope,
        args: list[set[Value]],
        kwargs: dict[str, set[Value]],
    ) -> None:
        positional = [*params.posonlyargs, *params.args]
        defaults: list[ast.expr | None] = [None] * (len(positional) - len(params.defaults)) + list(
            params.defaults
        )
        for i, param in enumerate(positional):
            if i < len(args):
                scope.vars[param.arg] = set(args[i])
            elif param.arg in kwargs:
                scope.vars[param.arg] = set(kwargs[param.arg])
            elif defaults[i] is not None:
                scope.vars[param.arg] = self.eval(defaults[i], defining)  # type: ignore[arg-type]
            else:
                scope.vars[param.arg] = set()
        if params.vararg is not None:
            rest = args[len(positional) :]
            scope.vars[params.vararg.arg] = {TupleV(tuple(frozenset(a) for a in rest))}
        for param, default in zip(params.kwonlyargs, params.kw_defaults, strict=True):
            if param.arg in kwargs:
                scope.vars[param.arg] = set(kwargs[param.arg])
            elif default is not None:
                scope.vars[param.arg] = self.eval(default, defining)
            else:
                scope.vars[param.arg] = set()
        if params.kwarg is not None:
            scope.vars[params.kwarg.arg] = set()


def _is_generator(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if child is not node and isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            continue
        if isinstance(child, (ast.Yield, ast.YieldFrom)):
            return True
    return False


def _matching_names(names: Iterable[str], key: ast.expr | None) -> list[str]:
    """The names a string key can evaluate to, from its constant prefix and suffix; dunders only when spelled out.

    A key with neither, such as a variable, names nothing: every member would run in the caller's mode.
    """
    parts = _str_parts(key) if key is not None else [None]
    if parts == [None]:
        return []
    if all(isinstance(part, str) for part in parts):
        exact = "".join(typing.cast(list[str], parts))
        return [name for name in names if name == exact]
    prefix = parts[0] if isinstance(parts[0], str) else ""
    suffix = parts[-1] if isinstance(parts[-1], str) else ""
    return [
        name
        for name in names
        if len(name) >= len(prefix) + len(suffix)
        and name.startswith(prefix)
        and name.endswith(suffix)
        and (prefix.startswith("__") or not (name.startswith("__") and name.endswith("__")))
    ]


def _str_parts(node: ast.expr) -> list[str | None]:
    """A string expression as its concatenated pieces: constants as text, anything computed as None."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else [None]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _merge(_str_parts(node.left) + _str_parts(node.right))
    if isinstance(node, ast.JoinedStr):
        return _merge([p for value in node.values for p in _str_parts(value)])
    return [None]


def _merge(parts: list[str | None]) -> list[str | None]:
    out: list[str | None] = []
    for part in parts:
        if out and isinstance(part, str) and isinstance(out[-1], str):
            out[-1] += part
        elif not (out and part is None and out[-1] is None):
            out.append(part)
    return out
