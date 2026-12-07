# Architecture

Why the linter validates in 2 layers, and how it finds the SDK a contract was written against

## 2 Layers

| Layer | Command | Cost | Needs |
|---|---|---|---|
| Lint | `genvm-lint lint` | ~0.3s once cached | the source of the contract's SDK, from its GenVM release |
| SDK validation | `genvm-lint validate` | ~200ms once cached | the GenLayer SDK of the contract's GenVM release, imported |

`genvm-lint check` runs both. Both use the SDK of the line the contract names, resolved the same way, see
[GenVM Artifact Resolution](#genvm-artifact-resolution)

### Lint: the SDK Source, Interpreted

The lint layer never imports the SDK or the contract; the one SDK code it executes is the import-free
`genlayer._internal.schema_attrs`. `lint/interp.py` runs the contract on abstract values, sets of what a name can
be, and follows every call into the SDK's own source, parsed with `ast` from the release. Facts are not tables in the
linter but behaviour of that source:

| Fact | Comes from |
|---|---|
| A call is non-deterministic, or only deterministic | The `gl_call` message it reaches, a dict literal such as `{'WebRequest': ...}` passed to `_genlayer_wasi.gl_call` |
| A function runs in a non-deterministic block | It is in the payload of a `RunNondet` message, however many SDK wrappers (`strict_eq`, `.lazy`, `run_nondet_default`) lie between |
| A method is public, a view, payable | The marker attributes its decorator sets, whatever the decorator spelling (`.payable`, `.min_gas(...)`, aliases) |
| A class may be stored | The `__gl_allow_storage__` marker its decorator or a base sets |
| A builtin type is rejected in storage, and why | The storage builder's `if cls is int: raise ...` checks and their messages |
| A class is a contract | It derives from the SDK's `Contract` |
| A name such as `gl.Contract` exists | The globals and submodules of the SDK module; a module with `__getattr__` or `globals()` may also define any name it spells as a string |
| A public method name or a special method is rejected, and why | The SDK's own checks in `genlayer._internal.schema_attrs`, a leaf module the linter executes and calls on probe names |
| An import works in GenVM | A `genlayer*` package of the SDK imports the module itself; another library the runners ship does not count |

What remains a table, each with the reason beside it in the source:

1. Which `gl_call` messages need which mode, from the Requirements of each message in the GenVM spec: the SDK has no
   marker for it
2. The marker attribute names, which the SDK's schema and storage builders read
3. `strict_eq` by its API name, for GL-S03: equality comparison is behaviour the SDK does not expose
4. Python container mutators, `append` and the like, which write storage when called on a contract field
5. Imports that cannot work in WASI and calls whose randomness is predictable, from the spec's WASI chapter

A member looked up by a computed name, `getattr(self, "_leader_" + which)` or `type(self).__dict__[key]`, is every
member of the user class whose name fits the constant prefix and suffix of that name; a name with neither, such as
a variable, is none of them, as all would run in the caller's mode. Functions no entry point reaches
still run, for the SDK names they use and their nested non-deterministic blocks, but a non-deterministic call in one
is not `E010`: nothing shows the mode it is called in

Rules the SDK enforces when it loads a contract, such as `Array` sizes or `TreeMap` keys, are left to `validate`,
which runs that check itself. The pre-checks that remain hand-written (`*args`, `self`, and public `__init__` and
dunders on lines whose SDK keeps that check inside `get_schema`) mirror `get_schema` in every line

The SDK uses Python 3.12 syntax; on older interpreters `lint/sdk_source.py` blanks type parameters, `type X = ...`
and starred subscripts before parsing, and replaces a line the parser still rejects with `pass`, or `None,` inside
an expression. When the SDK cannot
be obtained, the SDK-sourced rules are skipped with `W100`; a module that still cannot be parsed is reported the same
way

### Validation: the SDK, Imported

The validation layer imports the SDK the contract names and executes the contract module: the SDK's own checks at
class creation and in `get_schema`, the storage layout, and the ABI schema itself

## GenVM Artifact Resolution

A contract names its GenVM version and its runner in its header:

```python
# v0.4.0
# {
#   "Seq": [
#     { "Depends": "py-genlayer:0asq35p8mz..." }
#   ]
# }
```

A multi-file contract keeps them in `version` and `runner.json`: in its source directory next to `__init__.py`, and
in the deployed `.zip` at the archive root, beside the `contract/` package the directory is packed into. GenVM reads
only the root of the archive, so a `version` under `contract/` is not the contract's version. `validate` unpacks
`contract/` to a temporary directory and imports it as a package, as it does a source directory

1. `contract_input.py` reads the version and the dependency hashes
2. `artifacts.py` downloads the runner bundle of the GenVM release, `genvm-runners-all.tar.xz` or, before GenVM 0.3,
   `genvm-universal.tar.xz`, from `genlayerlabs/genvm-manager` or the repository in `GENVM_REPO`. It also downloads
   the runner indexes `executor/<version>/data/*.json` from the smallest platform archive, `genvm-arm64-macos.tar.xz`
   first. A prebuilt GenVM tree, from `GENVM_PREBUILT_DIR` or `GENVMROOT`, carries both and is used without a download
3. `catalog.py` reads the executor lines and the runners each ships; `sdk_loader.select_line` picks the line a
   contract is checked against: the newest `vX.Y.*` its version names, the newest of the major for an unshipped
   minor, where GenVM runs it, none for a major the release does not ship. Without a version the pinned runners
   decide: the newest line shipping the SDK runner, else a library only 1 line ships, else the newest. Studio selects
   a minor older than every shipped line, such as v0.1, by runner hash, so its pinned runners decide too, among the
   lines of its major, else the oldest of them. `latest`, `test` and a missing header take that line's latest, and
   upgrade notes compare within the hash's own line. The GenVM manager routes by major alone; the linter keeps a
   shipped minor so v0.2 and v0.4 contracts get their own SDK. The lint layer reports a missing version (`W010`), an
   unshipped minor (`W012`), a malformed version or a major the release does not ship (`E028`, SDK rules skipped)
   and hashes from another line (`E029`). Without indexes the bundle layout is the fallback
4. The runner and every `py-lib-*` it depends on are extracted, following each `runner.json`:

   ```text
   genvm-runners-all.tar.xz
   ├── runners/py-genlayer/<aa>/<rest>.zip
   │   └── runner.json  (Depends: py-lib-genlayer-std, ...)
   ├── runners/py-lib-genlayer-std/<aa>/<rest>.zip
   │   └── genlayer/...
   └── executor/<version>/legacy-runners/.../<aa>/<rest>.tar
   ```

5. The SDK goes on `sys.path` with the WASI module mocked, and `get_schema()` runs the contract to extract its ABI.
   Lines share module names such as `genlayer`, so loading an SDK first drops the previous one from `sys.path` and
   `sys.modules`

numpy must be imported before the SDK: the SDK registers its numpy types only when numpy is already in `sys.modules`,
so importing it later silently loses those types

| Variable | Effect |
|---|---|
| `GENVM_VERSION` | Pin the GenVM release instead of resolving the latest |
| `GENVM_ALLOW_PRERELEASE=1` | Let the latest resolution pick a prerelease |
| `GENVM_REPO` | Download releases from another repository |
| `GENVM_PREBUILT_DIR`, `GENVMROOT` | A local GenVM tree with `bin/genvm-modules` and `runners/` |
| `GENVM_SOURCE_MODE` | `prebuilt` requires that tree, `release` ignores it, empty prefers it when usable |

## Caching

Everything lives under `~/.cache/genvm-linter/`, namespaced by repository, since versions are not unique across
repositories:

| Path | Holds |
|---|---|
| `genvm-universal-<repo>-<version>.tar.xz` | The runner bundle, whatever its release asset name |
| `metadata/<repo>-<version>/executor/<version>/data/*.json` | Runner indexes |
| `extracted/<repo>-<version>/<runner>/<hash>/` | Extracted runners |
| `stubs/` | Generated type stubs |

The first validation of a release downloads its bundle; later ones use the cache. `genvm-lint cache clean` prunes it

## Integrations

The [VS Code extension](https://github.com/genlayerlabs/vscode-extension) runs `genvm-lint check <contract> --json`,
and older versions call `genvm-lint <contract>` directly, which `cli.py` detects as legacy mode. Studio imports
`GenVMLinter`, `Severity` and `ValidationResult` from the package root. Both break on an incompatible change
