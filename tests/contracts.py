"""Contract sources for lint tests."""

import textwrap

from genvm_linter.lint.safety import check_safety
from genvm_linter.lint.structure import check_structure

HEADERS = {
    "v0.4": '# v0.4.0\n# { "Depends": "py-genlayer:test" }\nimport genlayer as gl\nfrom genlayer.types import *\n',
    "v0.3": '# v0.3.0\n# { "Depends": "py-genlayer:test" }\nimport genlayer as gl\nfrom genlayer.types import *\n',
    "v0.2": '# v0.2.16\n# { "Depends": "py-genlayer:test" }\nfrom genlayer import *\n',
}


def contract(body: str, line: str = "v0.4") -> str:
    return HEADERS[line] + "\n" + textwrap.dedent(body).strip() + "\n"


def lint(source: str) -> list:
    return check_safety(source) + check_structure(source)


def codes(warnings) -> list[str]:
    return [w.code for w in warnings]


def at(warnings, code: str) -> list[int]:
    """Lines of the source, counted from the contract body's first line, that carry code."""
    return sorted(w.line for w in warnings if w.code == code)


def body_line(source: str, marker: str) -> int:
    """1-based line of the first source line containing marker."""
    for number, text in enumerate(source.splitlines(), start=1):
        if marker in text:
            return number
    raise AssertionError(f"{marker!r} not in source")
