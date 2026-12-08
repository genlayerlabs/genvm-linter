"""Tests for the GL-S03 semantic lint rule."""

import json

import pytest

from genvm_linter.lint.safety import check_eq_strict_mismatch, check_safety

from .contracts import contract


def flagged(source: str) -> bool:
    return any(w.code == "GL-S03" for w in check_eq_strict_mismatch(source))


_METHODS = """
    def fetch(self) -> str:
        return gl.nondet.exec_prompt("answer this")

    def fetch_flag(self) -> bool:
        return "keyword" in gl.nondet.web.render("https://example.com")
"""


def in_method(body: str, helpers: str = "", line: str = "v0.4") -> str:
    """A contract whose public write method `run` holds body, and module-level helpers.

    The private methods `fetch` and `fetch_flag` are there when body uses them.
    """
    indented = "\n".join("        " + text for text in body.strip().splitlines())
    return contract(
        f"""
{helpers.strip()}

class C(gl.contract.Contract):
    def __init__(self):
        pass
{_METHODS if "self.fetch" in body else ""}
    @gl.public.write
    def run(self) -> None:
{indented}
""",
        line=line,
    )


class TestFlags:
    @pytest.mark.parametrize(
        "call",
        [
            'gl.nondet.exec_prompt("What is the capital of France?")',
            'gl.nondet.web.render("https://example.com")',
            'gl.nondet.web.get("https://example.com")',
            'gl.nondet.web.post("https://example.com", body="x")',
            'gl.nondet.web.request("https://example.com", method="GET")',
        ],
    )
    def test_lambda_returning_raw_output(self, call):
        assert flagged(in_method(f"gl.eq_principle.strict_eq(lambda: {call})"))

    def test_named_module_function(self):
        helpers = """
def get_page():
    return gl.nondet.web.render("https://example.com")
"""
        assert flagged(in_method("gl.eq_principle.strict_eq(get_page)", helpers))

    def test_nested_function_decoding_json(self):
        body = """
def call_api():
    res = gl.nondet.web.get("https://example.com")
    if res.status != 200:
        raise gl.vm.UserError("failed")
    data = res.body.decode("utf-8")
    return json.loads(data)

gl.eq_principle.strict_eq(call_api)
"""
        assert flagged("import json\n" + in_method(body))

    def test_simple_passthrough_variable(self):
        helpers = """
def fn():
    result = gl.nondet.exec_prompt("answer this")
    result = result.strip()
    return result
"""
        assert flagged(in_method("gl.eq_principle.strict_eq(fn)", helpers))

    def test_one_level_transitive(self):
        helpers = """
def inner():
    return gl.nondet.exec_prompt("answer this")

def outer():
    return inner()
"""
        assert flagged(in_method("gl.eq_principle.strict_eq(outer)", helpers))

    def test_self_method(self):
        assert flagged(in_method("gl.eq_principle.strict_eq(self.fetch)"))

    def test_aliased_imports(self):
        source = in_method(
            "strict(lambda: prompt('x'))",
            "from genlayer.eq_principle import strict_eq as strict\nfrom genlayer.nondet import exec_prompt as prompt",
        )
        assert flagged(source)

    def test_lazy_form(self):
        assert flagged(
            in_method('gl.eq_principle.strict_eq.lazy(lambda: gl.nondet.exec_prompt("x")).get()')
        )

    def test_v03_and_v02(self):
        assert flagged(
            in_method('gl.eq_principle.strict_eq(lambda: gl.nondet.exec_prompt("x"))', line="v0.3")
        )
        source = contract(
            """
            class C(gl.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def run(self) -> None:
                    gl.eq_principle.strict_eq(lambda: gl.nondet.web.render("https://a"))
            """,
            line="v0.2",
        )
        assert flagged(source)

    def test_message(self):
        source = in_method('gl.eq_principle.strict_eq(lambda: gl.nondet.exec_prompt("test"))')
        (warning,) = check_eq_strict_mismatch(source)
        assert "gl.nondet.exec_prompt" in warning.msg
        assert "prompt_comparative" in warning.msg
        assert "prompt_non_comparative" in warning.msg


class TestPasses:
    def test_status_code(self):
        assert not flagged(
            in_method('gl.eq_principle.strict_eq(lambda: gl.nondet.web.get("https://a").status)')
        )

    def test_deterministic_lambda(self):
        assert not flagged(in_method("gl.eq_principle.strict_eq(lambda: 1 + 1)"))

    def test_bool_derived_from_page(self):
        assert not flagged(in_method("gl.eq_principle.strict_eq(self.fetch_flag)"))

    def test_comparison(self):
        helpers = """
def classify():
    data = gl.nondet.exec_prompt("answer this")
    return data == "YES"
"""
        assert not flagged(in_method("gl.eq_principle.strict_eq(classify)", helpers))

    def test_field_selection(self):
        helpers = """
def fetch():
    return json.loads(gl.nondet.web.get("https://example.com").body)["data"]["id"]
"""
        assert not flagged("import json\n" + in_method("gl.eq_principle.strict_eq(fetch)", helpers))

    def test_reduction(self):
        helpers = """
def stable_result():
    raw = gl.nondet.web.render("https://example.com")
    return sorted(raw.split())
"""
        assert not flagged(in_method("gl.eq_principle.strict_eq(stable_result)", helpers))

    def test_reassigned_from_other_value(self):
        helpers = """
def fn():
    result = gl.nondet.exec_prompt("summarise this")
    result += " post-processed"
    return result
"""
        assert not flagged(in_method("gl.eq_principle.strict_eq(fn)", helpers))

    def test_nondet_not_in_return_path(self):
        helpers = """
def fn():
    data = gl.nondet.exec_prompt("gather info")
    print(data)
    return 42
"""
        assert not flagged(in_method("gl.eq_principle.strict_eq(fn)", helpers))

    def test_nondet_only_in_nested_function(self):
        helpers = """
def outer():
    def inner():
        return gl.nondet.exec_prompt("answer")
    return 42
"""
        assert not flagged(in_method("gl.eq_principle.strict_eq(outer)", helpers))

    def test_third_party_exec_prompt(self):
        helpers = """
class my_llm:
    @staticmethod
    def exec_prompt(prompt: str) -> str:
        return prompt
"""
        assert not flagged(
            in_method('gl.eq_principle.strict_eq(lambda: my_llm.exec_prompt("x"))', helpers)
        )

    def test_prompt_comparative_is_not_strict(self):
        assert not flagged(
            in_method(
                'gl.eq_principle.prompt_comparative(lambda: gl.nondet.exec_prompt("x"), "same")'
            )
        )

    def test_unknown_function(self):
        assert not flagged(in_method("gl.eq_principle.strict_eq(self.unknown)"))


class TestE010NoDoubleFlag:
    def test_strict_eq_lambda_gets_gl_s03_only(self):
        codes = {
            w.code
            for w in check_safety(
                in_method('gl.eq_principle.strict_eq(lambda: gl.nondet.exec_prompt("x"))')
            )
        }
        assert "GL-S03" in codes
        assert "E010" not in codes


class TestFormatVscodeJsonGLS03:
    def test_gl_s03_serialized_as_error_not_warning(self):
        from genvm_linter.lint import LintResult
        from genvm_linter.output import format_vscode_json

        result = LintResult(
            ok=False,
            warnings=[{"code": "GL-S03", "msg": "test message", "line": 1, "col": 0}],
        )
        output = json.loads(format_vscode_json(result))
        assert (
            output["results"][0]["severity"] == "error"
        ), "GL-S03 must be serialized as 'error' by format_vscode_json"
        assert output["summary"]["by_severity"]["error"] == 1
        assert output["summary"]["by_severity"]["warning"] == 0
