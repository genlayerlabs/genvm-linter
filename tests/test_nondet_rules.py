"""What may run inside non-deterministic blocks, with facts taken from the SDK source."""

import textwrap

import pytest

from .contracts import HEADERS, at, body_line, codes, contract, lint

NONDET_CODES = {"E010", "E023", "E024", "E025", "E026", "E027"}


def nondet(source: str) -> list:
    return [w for w in lint(source) if w.code in NONDET_CODES]


class TestValidCode:
    """Valid v0.4 contracts are clean."""

    def test_strict_eq_lambda_then_storage_write(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def update(self) -> None:
                    r = gl.eq_principle.strict_eq(lambda: self.s + "x")
                    self.s = r
            """)
        assert nondet(source) == []

    def test_run_nondet_default(self):
        source = contract("""
            class C(gl.contract.Contract):
                answer: str

                def __init__(self):
                    self.answer = ""

                @gl.public.write
                def ask(self) -> None:
                    def leader() -> str:
                        return gl.nondet.exec_prompt("q")

                    def validator(result) -> bool:
                        return isinstance(result, gl.vm.Return) and len(result.calldata) > 0

                    self.answer = gl.vm.run_nondet_default(leader, validator)
            """)
        assert nondet(source) == []

    def test_lazy_forms(self):
        source = contract("""
            class C(gl.contract.Contract):
                answer: str

                def __init__(self):
                    self.answer = ""

                @gl.public.write
                def ask(self) -> None:
                    first = gl.vm.run_nondet_default.lazy(
                        lambda: gl.nondet.web.get("https://a").status, lambda r: True
                    )
                    second = gl.eq_principle.strict_eq.lazy(lambda: gl.nondet.web.get("https://b").status)
                    self.answer = str(first.get()) + str(second.get())
            """)
        assert nondet(source) == []

    def test_storage_read_inside_nondet(self):
        source = contract("""
            class C(gl.contract.Contract):
                urls: gl.storage.TreeMap[str, str]
                last: str

                def __init__(self):
                    self.last = ""

                @gl.public.write
                def fetch(self, key: str) -> None:
                    def leader() -> int:
                        return gl.nondet.web.get(self.urls[key]).status

                    self.last = str(gl.eq_principle.strict_eq(leader))
            """)
        assert nondet(source) == []

    def test_prompt_comparative_with_method(self):
        source = contract("""
            class C(gl.contract.Contract):
                summary: str

                def __init__(self):
                    self.summary = ""

                def _summarise(self) -> str:
                    return gl.nondet.exec_prompt("summarise")

                @gl.public.write
                def run(self) -> None:
                    self.summary = gl.eq_principle.prompt_comparative(self._summarise, "same meaning")
            """)
        assert nondet(source) == []


class TestLambdaScope:
    """Only the function given to a non-deterministic API runs non-deterministically, not its caller."""

    def test_storage_write_after_strict_eq_is_not_e026(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def update(self) -> None:
                    r = gl.eq_principle.strict_eq(lambda: 1)
                    self.s = str(r)
                    gl.chain.Account(gl.message.sender_address).emit_transfer(1)
                    other = gl.vm.run_nondet_default(lambda: 2, lambda r: True)
            """)
        assert nondet(source) == []

    def test_storage_write_inside_lambda_body_is_e026(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def update(self) -> None:
                    def leader() -> int:
                        self.s = "x"
                        self.s += "y"
                        return 1

                    gl.eq_principle.strict_eq(leader)
            """)
        warnings = nondet(source)
        assert codes(warnings) == ["E026", "E026"]
        assert at(warnings, "E026") == [
            body_line(source, 'self.s = "x"'),
            body_line(source, 'self.s += "y"'),
        ]


class TestE010:
    def test_nondet_call_in_public_method(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def bad(self) -> None:
                    gl.nondet.web.render("https://example.com")
            """)
        warnings = nondet(source)
        assert codes(warnings) == ["E010"]
        assert "WebRender" in warnings[0].msg

    @pytest.mark.parametrize(
        "call",
        [
            'gl.nondet.web.get("https://a")',
            'gl.nondet.web.post("https://a", body="x")',
            'gl.nondet.web.request("https://a", method="PUT")',
            'gl.nondet.exec_prompt("q")',
        ],
    )
    def test_every_web_and_llm_api(self, call):
        source = contract(f"""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.view
                def bad(self) -> int:
                    {call}
                    return 1
            """)
        assert codes(nondet(source)) == ["E010"]

    def test_helper_called_from_both_modes(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                def _fetch(self) -> int:
                    return gl.nondet.web.get("https://a").status

                @gl.public.write
                def good(self) -> None:
                    gl.eq_principle.strict_eq(self._fetch)

                @gl.public.write
                def bad(self) -> None:
                    self._fetch()
            """)
        warnings = nondet(source)
        assert codes(warnings) == ["E010"]
        assert "'C._fetch'" in warnings[0].msg

    def test_validator_of_run_nondet_default_runs_nondet(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def ask(self) -> None:
                    def leader() -> str:
                        return "x"

                    def validator(result) -> bool:
                        return gl.nondet.exec_prompt("check") == "yes"

                    gl.vm.run_nondet_default(leader, validator)
            """)
        assert nondet(source) == []

    def test_module_level_nondet(self):
        source = contract('X = gl.nondet.exec_prompt("q")')
        warnings = nondet(source)
        assert codes(warnings) == ["E010"]
        assert "module level" in warnings[0].msg


class TestForbiddenInNondet:
    @pytest.mark.parametrize(
        ("statement", "code"),
        [
            ('Ev("a").emit()', "E023"),
            ("gl.chain.Event.emit_raw([], {})", "E023"),
            ("gl.chain.Account(a).emit_transfer(1)", "E023"),
            ('gl.contract.deploy(code=b"")', "E023"),
            ("gl.contract.get_at(a).emit().put(1)", "E023"),
            ("Other(a).emit().put(1)", "E023"),
            ("Tok(a).emit().transfer(a, 1)", "E023"),
            ("gl.contract.get_at(a).view().get()", "E024"),
            ("Other(a).view().get()", "E024"),
            ("Tok(a).view().balance_of(a)", "E024"),
            ("gl.vm.run_nondet_default(lambda: 1, lambda r: True)", "E025"),
            ("gl.vm.run_nondet(lambda: 1, lambda r: True)", "E025"),
            ("gl.eq_principle.strict_eq.lazy(lambda: 2)", "E025"),
            ('gl.eq_principle.prompt_non_comparative(lambda: "x", task="t", criteria="c")', "E025"),
            ("self.items.append(Item())", "E026"),
            ('self.m["k"] = 1', "E026"),
            ('del self.m["k"]', "E026"),
            ("self.item.n = 2", "E026"),
            ('gl.vm.register_runner(b"")', "E027"),
        ],
    )
    def test_flagged_inside_leader(self, statement, code):
        source = contract(f"""
            class Ev(gl.chain.Event):
                def __init__(self, a: str, /): ...

            @gl.contract.interface
            class Other:
                class View:
                    def get(self) -> int: ...

                class Write:
                    def put(self, x: int) -> None: ...

            @gl.evm.contract_interface
            class Tok:
                class View:
                    def balance_of(self, a: Address, /) -> u256: ...

                class Write:
                    def transfer(self, a: Address, v: u256, /) -> None: ...

            @gl.storage.allow
            class Item:
                n: u64

            class C(gl.contract.Contract):
                items: gl.storage.DynArray[Item]
                m: gl.storage.TreeMap[str, u64]
                item: Item

                def __init__(self):
                    pass

                @gl.public.write
                def w(self, a: Address) -> None:
                    def leader() -> int:
                        {statement}
                        return 0

                    gl.eq_principle.strict_eq(leader)
            """)
        warnings = nondet(source)
        assert codes(warnings) == [code]
        assert at(warnings, code) == [body_line(source, statement)]

    def test_same_calls_are_fine_in_deterministic_code(self):
        source = contract("""
            class Ev(gl.chain.Event):
                def __init__(self, a: str, /): ...

            class C(gl.contract.Contract):
                m: gl.storage.TreeMap[str, u64]

                def __init__(self):
                    pass

                @gl.public.write
                def w(self, a: Address) -> None:
                    Ev("a").emit()
                    gl.chain.Account(a).emit_transfer(1)
                    gl.contract.get_at(a).view().get()
                    gl.contract.get_at(a).emit().put(1)
                    self.m["k"] = 1
            """)
        assert nondet(source) == []

    def test_non_contract_object_writes_are_not_storage(self):
        source = contract("""
            class Acc:
                def __init__(self):
                    self.total = 0

                def add(self, x: int) -> None:
                    self.total += x

            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def w(self) -> None:
                    def leader() -> int:
                        acc = Acc()
                        acc.add(1)
                        return acc.total

                    gl.eq_principle.strict_eq(leader)
            """)
        assert nondet(source) == []


class TestOlderLines:
    def test_v03(self):
        source = contract(
            """
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def w(self, a: Address) -> None:
                    def leader() -> int:
                        self.s = "x"
                        gl.contract.get_at(a).view().get()
                        return gl.nondet.web.get("https://a").status

                    self.s = str(gl.eq_principle.strict_eq(leader))
                    gl.nondet.exec_prompt("q")
            """,
            line="v0.3",
        )
        assert codes(nondet(source)) == ["E026", "E024", "E010"]

    def test_v02(self):
        source = contract(
            """
            class C(gl.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def w(self, a: Address) -> None:
                    def leader() -> str:
                        self.s = "x"
                        gl.get_contract_at(a).view().get()
                        return "y"

                    self.s = gl.eq_principle.strict_eq(leader)
                    gl.nondet.exec_prompt("q")
            """,
            line="v0.2",
        )
        assert codes(nondet(source)) == ["E026", "E024", "E010"]


def test_many_call_paths_to_one_host_call_stay_cheap():
    # each helper calls the next 4 times: 4**15 paths, which replaying memoized events once enumerated
    helpers = "".join(
        f"def f{i}() -> int:\n    return {' + '.join([f'f{i + 1}()'] * 4)}\n\n" for i in range(15)
    )
    source = HEADERS["v0.4"] + helpers + textwrap.dedent("""
        def f15() -> int:
            return gl.nondet.web.get("https://a").status

        def g() -> int:
            return f0()

        class C(gl.contract.Contract):
            def __init__(self):
                pass

            @gl.public.write
            def w(self) -> None:
                gl.eq_principle.strict_eq(f0)
                g()
        """)
    warnings = nondet(source)
    assert codes(warnings) == ["E010"]
    assert "reachable from deterministic code" in warnings[0].msg


class TestDynamicDispatch:
    """A leader picked by a computed name runs in the block it is passed to."""

    def test_getattr_with_computed_name(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def f(self, which: str) -> None:
                    fn = getattr(self, "_leader_" + which)
                    self.s = gl.eq_principle.prompt_comparative(fn, "same")

                def _leader_a(self) -> str:
                    return gl.nondet.exec_prompt("a")

                def _other(self) -> None:
                    self.s = "x"
            """)
        assert nondet(source) == []

    def test_class_dict_lookup(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def g(self) -> None:
                    fn = type(self).__dict__["_leader_b"].__get__(self)
                    self.s = gl.eq_principle.prompt_comparative(fn, "same")

                def _leader_b(self) -> str:
                    return gl.nondet.exec_prompt("b")
            """)
        assert nondet(source) == []

    def test_dispatched_leader_is_checked_in_nondet_mode(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def f(self, which: str) -> None:
                    gl.eq_principle.strict_eq(getattr(self, f"_leader_{which}"))

                def _leader_a(self) -> str:
                    self.s = "x"
                    return "a"
            """)
        assert codes(nondet(source)) == ["E026"]

    def test_unreached_function_is_not_called_deterministic(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                def _never_called(self) -> str:
                    return gl.nondet.exec_prompt("a")
            """)
        assert nondet(source) == []

    def test_class_dict_leader_is_checked_in_nondet_mode(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def g(self) -> None:
                    gl.eq_principle.strict_eq(type(self).__dict__["_leader_b"].__get__(self))

                def _leader_b(self) -> str:
                    self.s = "x"
                    return "b"
            """)
        warnings = nondet(source)
        assert codes(warnings) == ["E026"]
        assert "'C._leader_b'" in warnings[0].msg

    def test_name_without_constant_part_resolves_to_nothing(self):
        source = contract("""
            class C(gl.contract.Contract):
                s: str

                def __init__(self):
                    self.s = ""

                @gl.public.write
                def f(self, name: str) -> None:
                    getattr(self, name)()

                @gl.public.write
                def g(self, which: str) -> None:
                    name = "_leader_" + which
                    self.s = gl.eq_principle.prompt_comparative(getattr(self, name), "same")

                def _leader_a(self) -> str:
                    return gl.nondet.exec_prompt("a")

                def _h_a(self) -> None:
                    self.s = "x"
            """)
        assert nondet(source) == []
