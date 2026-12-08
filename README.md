# genvm-linter

Fast validation and schema extraction for GenLayer intelligent contracts.

## Installation

```bash
pip install genvm-linter
```

## Usage

```bash
# Run both lint and validate (default)
genvm-lint check contract.py

# Lint checks only, against the SDK of the contract's GenVM line
genvm-lint lint contract.py

# Full SDK semantic validation (~200ms cached)
genvm-lint validate contract.py

# Extract ABI schema
genvm-lint schema contract.py
genvm-lint schema contract.py --output abi.json

# Pyright type checking with SDK auto-configured
genvm-lint typecheck contract.py
genvm-lint typecheck contract.py --strict      # Strict mode
genvm-lint typecheck contract.py --all         # Show all errors (disable SDK suppressions)

# IDE setup — download SDK and output extraPaths for Pylance
genvm-lint setup                               # Latest version
genvm-lint setup --contract contract.py        # Auto-detect version from header
genvm-lint setup --version v0.6.0              # Specific GenVM release
genvm-lint setup --json                        # JSON output for IDE integration

# Pre-download GenVM artifacts
genvm-lint download                    # Latest
genvm-lint download --version v0.6.0   # Specific GenVM release
genvm-lint download --list             # Show cached

# JSON output (all commands)
genvm-lint check contract.py --json
```

## Writing a Contract

A contract starts with its GenVM version and its runner, then imports the SDK:

```python
# v0.4.0
# { "Depends": "py-genlayer:<hash>" }

import genlayer as gl
from genlayer.types import *


@gl.storage.allow
class Entry:
    url: str
    status: u16


class Tracker(gl.contract.Contract):
    entries: gl.storage.TreeMap[u64, Entry]
    last: str

    def __init__(self):
        self.last = ""

    @gl.public.write
    def check(self, key: u64, url: str) -> None:
        def status() -> int:
            return gl.nondet.web.get(url).status

        self.entries[key] = Entry(url, gl.eq_principle.strict_eq(status))

    @gl.public.write.payable
    def summarise(self, url: str) -> None:
        self.last = gl.eq_principle.prompt_comparative(
            lambda: gl.nondet.exec_prompt(f"Summarise {url}"),
            "Both summaries state the same facts",
        )

    @gl.public.view
    def get_last(self) -> str:
        return self.last
```

A multi-file contract keeps the runner in `runner.json` and the version in a `version` file next to its
`__init__.py`. Packed into the `.zip` GenVM deploys, that directory becomes `contract/`, while `runner.json` and
`version` move to the archive root, where GenVM reads them. `check`, `lint`, `validate` and `schema` accept the
directory, its `__init__.py` or the `.zip`

### Which GenVM Line a Contract Is Checked Against

The linter checks each contract against the SDK and rules of 1 GenVM line, picked from the lines the GenVM release
ships (`v0.2.17` and `v0.4.0` in GenVM v0.6):

| The contract declares | Checked against |
|---|---|
| `# vX.Y.Z` naming a shipped line | that line, the newest of `vX.Y`: `# v0.2.16` → v0.2, `# v0.4.0` → v0.4 |
| `# v0.0.Z` or `# v0.1.Z` | the line of major 0 its pinned runners select, as for no version line, since Studio selects these contracts by runner hash: a v0.4 `py-genlayer` hash → v0.4; else the oldest line of major 0, v0.2 |
| `# vX.Y.Z` naming a minor the release does not ship, such as `# v0.3.0` | the newest line of its major, v0.4, where GenVM runs it; `W012` |
| `# vX.Y.Z` naming a major the release does not ship, such as `# v1.0.0` | nothing: `E028`, SDK rules skipped |
| no version line | the line its pinned runners select: the one shipping its `py-genlayer` hash, such as `py-genlayer:1jb45aa8…` → v0.2, else one that alone ships a pinned library; else the newest; `W010` |

The GenVM manager itself routes a contract by the major of its version alone, so every line so far, major 0, runs on
the newest executor. The linter is stricter by design: a contract written against the v0.2 SDK is checked with the
v0.2 names (`gl.Contract`, `gl.get_contract_at`, `allow_storage`, `gl.vm.run_nondet_unsafe`), and the same names in a
`# v0.4.0` contract are reported as `E030`. Contracts of both lines can be linted in 1 process; each gets its own SDK

## How It Works

### Layer 1: Lint

The lint layer runs the contract on abstract values together with the source of the SDK it imports, taken from the
GenVM release, the same SDK `validate` loads. What counts as non-deterministic, what may not run inside a
non-deterministic block, which decorators make a method public and which types storage accepts all come from that
SDK, for the line the contract is checked against. The first run downloads the release into `~/.cache/genvm-linter/`;
`GENVM_VERSION`, `GENVM_PREBUILT_DIR` and the cache work as for `validate`. Without the SDK, these rules are skipped
with a `W100` warning. This holds for the `GenVMLinter` Python API too: its first `lint_source` or `lint_file` call
downloads the release, without a progress callback

| Code | Severity | Catches |
|---|---|---|
| `W001` | Warning | An import that cannot work in GenVM: network, processes, threads; modules the SDK imports itself are fine |
| `W002` | Warning | Randomness that looks secret, such as `os.urandom` or `secrets`, which deterministic mode derives from the transaction |
| `W004` | Warning | A built-in exception raised in a contract; uncaught, it ends the call with a VM error without its message |
| `W010` | Warning | No runner header, or no GenVM version line such as `# v0.4.0` |
| `W011` | Warning | The header names no `py-genlayer` or `py-genlayer-multi` runner |
| `W012` | Warning | A GenVM version naming a minor the release does not ship, such as `# v0.3.0`; it runs on, and is checked against, the newest line of its major |
| `W020` | Warning | A view method without a return annotation |
| `W100` | Warning | The SDK could not be obtained or fully analysed, so SDK-sourced rules did not run or are incomplete |
| `E010` | Error | A non-deterministic call, such as `gl.nondet.web.get` or `gl.nondet.exec_prompt`, reachable from deterministic code |
| `E011` | Error | More than 1 contract class in a module |
| `E012` | Error | A public `__init__` |
| `E013` | Error | A public method whose name the SDK rejects, such as one starting with `__`; the message is the SDK's |
| `E014` | Error | A class used in storage without the SDK's storage decorator, `@gl.storage.allow` |
| `E015` | Error | `int` in storage; use `bigint` or a sized integer |
| `E016` | Error | `list` or `dict` in storage; use `DynArray` or `TreeMap` |
| `E019` | Error | A special method the SDK rejects in a contract or its bases: `__receive__`, removed in v0.4 |
| `E021` | Error | `*args` or `**kwargs` in a public method or `__init__` |
| `E022` | Error | A public method or `__init__` without `self` first |
| `E023` | Error | A message, event or deployment inside a non-deterministic block |
| `E024` | Error | A call to another contract, Intelligent or EVM, inside a non-deterministic block |
| `E025` | Error | A non-deterministic block inside another one |
| `E026` | Error | A storage write inside a non-deterministic block; reads are fine |
| `E027` | Error | Runner registration inside a non-deterministic block |
| `E028` | Error | A malformed GenVM version, or one naming a major the release does not ship |
| `E029` | Error | A pinned runner hash of another line than the one the contract is checked against |
| `E030` | Error | A name taken from the SDK, such as `gl.Contract` in a v0.4 contract, that the SDK of its line does not define |
| `GL-S03` | Error | `strict_eq` over a function that returns raw non-deterministic output |

Only the functions handed to a non-deterministic API run non-deterministically: in

```python
r = gl.eq_principle.strict_eq(lambda: compute())
self.value = r
```

the storage write follows the block and is fine

`E017` and `E018` are gone: the SDK itself rejects bad `Array` sizes and `TreeMap` keys without `<`, and `validate`
reports what it says. `E019` now reports what the SDK's own name checks reject, instead of a decorator list

#### GL-S03 — `strict_eq` Over Raw Non-Deterministic Output

`gl.eq_principle.strict_eq` makes validators repeat the function and compare results exactly. A function that
returns an LLM answer or a whole web response, even decoded or parsed, rarely gives the same bytes twice:

```python
# Bad: the whole response, decoded and parsed
def call_api():
    response = gl.nondet.web.get(url)
    return json.loads(response.body.decode("utf-8"))

gl.eq_principle.strict_eq(call_api)

# Bad: an LLM answer
gl.eq_principle.strict_eq(lambda: gl.nondet.exec_prompt("What is 2+2?"))
```

Reduce the output to what validators must agree on, or compare it by meaning:

```python
# Good: 1 field, or a comparison
gl.eq_principle.strict_eq(lambda: json.loads(gl.nondet.web.get(url).body)["data"]["id"])
gl.eq_principle.strict_eq(lambda: gl.nondet.exec_prompt("Answer YES or NO") == "YES")

# Good: compared by meaning
gl.eq_principle.prompt_comparative(
    lambda: gl.nondet.exec_prompt("What is 2+2?"),
    "Both answers are the same number",
)
```

The rule follows functions passed by name, nested functions, `self` methods and helpers called 1 level deep, and
treats `.decode()`, `.strip()`, attribute access, `json.loads`, `str` and `bytes` as keeping the output raw

### Layer 2: SDK Validation (Accurate)
- Downloads GenVM release artifacts (cached at `~/.cache/genvm-linter/`)
- Loads exact SDK version specified in contract header
- Validates types, decorators, storage fields
- Extracts ABI schema

## Exit Codes

- `0` - All checks passed
- `1` - Lint or validation errors
- `2` - Contract file not found
- `3` - SDK download failed

## IDE Integration

### VS Code Extension

This linter is used by the [GenLayer VS Code Extension](https://github.com/genlayerlabs/vscode-extension) for real-time contract validation.

### Manual Pylance Setup

Use `genvm-lint setup` to configure Pylance with the correct SDK paths. This gives you hover docs, go-to-definition, and type checking without the extension.

```bash
genvm-lint setup --contract contract.py
```

Add the output paths to your VS Code `settings.json`:

```json
{
  "python.analysis.extraPaths": ["<output paths>"],
  "python.analysis.reportMissingModuleSource": "none"
}
```

### Type Checking

`genvm-lint typecheck` runs Pyright with the SDK auto-configured. By default it suppresses SDK-internal noise (dynamic attributes, NewType compat). Use `--all` to see everything, `--strict` for strict mode.

## Contributing

Start with the [contributor guide](https://github.com/genlayerlabs/genvm-linter/blob/main/docs/contributing/README.md).

## License

MIT
