"""Imports and calls that cannot work, or are predictable, in GenVM; and SDK availability."""

import pytest

from genvm_linter.lint import sdk_source
from genvm_linter.lint.safety import check_safety
from genvm_linter.lint.sdk_source import SdkUnavailable
from genvm_linter.lint.structure import check_structure

from .contracts import codes, contract


class TestImports:
    @pytest.mark.parametrize(
        "statement",
        [
            "import random",
            "import time",
            "import os",
            "import sys",
            "import io",
            "import pickle",
            "import json",
            "import urllib.parse",
            "from datetime import datetime",
        ],
    )
    def test_deterministic_modules_are_fine(self, statement):
        source = contract(f"{statement}\nx = 1")
        assert check_safety(source) == []

    @pytest.mark.parametrize(
        "statement",
        [
            "import socket",
            "import subprocess",
            "import threading",
            "import requests",
            "import urllib.request",
            "from http import client",
            "from concurrent.futures import ThreadPoolExecutor",
        ],
    )
    def test_unusable_modules(self, statement):
        source = contract(f"{statement}\nx = 1")
        assert codes(check_safety(source)) == ["W001"]

    def test_time_and_random_calls_are_fine(self):
        source = contract("""
            import random
            import time

            x = time.time() + random.random()
            """)
        assert check_safety(source) == []

    @pytest.mark.parametrize(
        "call",
        ["os.urandom(8)", "uuid.uuid4()", "secrets.token_hex(8)", "token_bytes(8)"],
    )
    def test_predictable_randomness(self, call):
        source = contract(f"""
            import os
            import secrets
            import uuid
            from secrets import token_bytes

            x = {call}
            """)
        warnings = check_safety(source)
        assert codes(warnings) == ["W002"]
        assert "predictable" in warnings[0].msg


class TestBareExceptions:
    def test_builtin_exception_in_contract(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def w(self) -> None:
                    raise ValueError("bad")
            """)
        warnings = check_safety(source)
        assert codes(warnings) == ["W004"]
        assert "gl.vm.UserError" in warnings[0].msg
        assert "consensus" not in warnings[0].msg

    def test_user_error_is_fine(self):
        source = contract("""
            class C(gl.contract.Contract):
                def __init__(self):
                    pass

                @gl.public.write
                def w(self) -> None:
                    raise gl.vm.UserError("bad")
            """)
        assert check_safety(source) == []


class TestSdkUnavailable:
    def test_rules_skipped_with_a_message(self, monkeypatch):
        def unavailable(contract, progress_callback=None):
            raise SdkUnavailable("offline and nothing cached")

        monkeypatch.setattr(sdk_source, "resolve_sdk", unavailable)
        source = contract("""
            import socket

            class C(gl.contract.Contract):
                x: int

                def __init__(self):
                    pass

                @gl.public.write
                def w(self) -> None:
                    gl.nondet.exec_prompt("x")
            """)
        safety = check_safety(source)
        assert codes(safety) == ["W001", "W100"]
        assert "offline and nothing cached" in safety[1].msg
        assert check_structure(source) == []


def _sdk_with(monkeypatch, sdk_roots, tmp_path, files: dict[str, str]) -> None:
    from genvm_linter.lint import sdk_source as source_module
    from genvm_linter.lint.sdk_source import SdkSource

    library = tmp_path / "lib"
    for name, text in files.items():
        (library / name).parent.mkdir(parents=True, exist_ok=True)
        (library / name).write_text(text)
    sdk = SdkSource((*sdk_roots["v0.4"].roots, library))
    monkeypatch.setattr(
        source_module, "resolve_sdk", lambda contract, progress_callback=None: (sdk, [])
    )


def test_modules_the_sdk_imports_are_not_flagged(monkeypatch, sdk_roots, tmp_path):
    _sdk_with(
        monkeypatch,
        sdk_roots,
        tmp_path,
        {"genlayer_extra/pool.py": "import threading\nfrom concurrent import futures\n"},
    )
    source = contract("""
        import threading
        import concurrent.futures
        import socket
        """)
    assert [w.msg.split("'")[1] for w in check_safety(source) if w.code == "W001"] == ["socket"]


def test_modules_only_a_shipped_library_imports_are_flagged(monkeypatch, sdk_roots, tmp_path):
    # cloudpickle and protobuf import threading, which still cannot start a thread in GenVM
    _sdk_with(
        monkeypatch,
        sdk_roots,
        tmp_path,
        {"pickler.py": "import threading\n", "google/protobuf/x.py": "import threading\n"},
    )
    source = contract("""
        import threading
        """)
    assert codes(check_safety(source)) == ["W001"]


def test_modules_of_a_multi_file_contract_are_reported_unfollowed():
    source = contract("""
        from .utils import fetch

        class C(gl.contract.Contract):
            def __init__(self):
                pass
        """)
    (warning,) = [w for w in check_safety(source) if w.code == "W100"]
    assert ".utils" in warning.msg


def test_an_unusable_submodule_of_a_module_the_sdk_imports_is_flagged(
    monkeypatch, sdk_roots, tmp_path
):
    _sdk_with(monkeypatch, sdk_roots, tmp_path, {"genlayer_extra/u.py": "import urllib.parse\n"})
    source = contract("""
        from urllib import request
        from urllib import parse
        """)
    assert [w.msg.split("'")[1] for w in check_safety(source) if w.code == "W001"] == [
        "urllib.request"
    ]
