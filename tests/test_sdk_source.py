"""Parsing the SDK on every supported Python, whatever syntax it uses."""

import ast

from genvm_linter.lint.sdk_source import _downgrade_pep695, parse_sdk_file

SDK_STYLE = """
type ON = typing.Literal['a', 'b']
type Result[T: int] = Return[T] | VMError


class TreeMap[K: Comparable, V](collections.abc.MutableMapping[K, V]):
    _root: u32


def signature_of[*T](name: str, params: typing.Type[tuple[*T]], /) -> str:
    return typing.Annotated[base, *args[1:]]


def private[T](f: T, /) -> T:
    x = [*a, *b]
    type(x)
    return f
"""


def test_downgrade_parses_on_older_pythons():
    source, params = _downgrade_pep695(SDK_STYLE)
    tree = ast.parse(source)
    names = [node.name for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))]
    assert names == ["TreeMap", "signature_of", "private"]
    assert params[6] == ("K", "V")
    assert params[10] == ("T",)
    assert "[*a, *b]" in source
    assert "ON = typing.Literal" in source


def test_parse_reports_type_params(tmp_path):
    path = tmp_path / "m.py"
    path.write_text(SDK_STYLE)
    parsed = parse_sdk_file("m", path, False)
    assert parsed.type_params[6] == ("K", "V")
