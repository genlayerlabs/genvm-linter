# Architecture

Why the linter validates in 2 layers, and how it finds the SDK a contract was written against

## 2 Layers

| Layer | Command | Cost | Needs |
|---|---|---|---|
| AST lint | `genvm-lint lint` | ~50ms | nothing beyond the standard library |
| SDK validation | `genvm-lint validate` | ~200ms once cached | the GenLayer SDK of the contract's GenVM release |

`genvm-lint check` runs both. The lint layer parses the contract with `ast` and never imports it: forbidden imports
such as `random` or `os`, non-deterministic calls, built-in exceptions raised from a contract, work forbidden inside
non-deterministic blocks, the dependency header, the contract class and the GL-S semantic rules. It is fast enough to
run on every keystroke in an editor

The validation layer catches what only the real SDK knows: that the contract class inherits `Contract`, that
`@gl.public.view` and `@gl.public.write` are applied correctly, that storage fields use SDK types, and the ABI schema
itself. For that it imports the SDK the contract names in its header and executes the contract module

## GenVM Artifact Resolution

A contract names its runner in its header:

```python
# {
#   "Seq": [
#     { "Depends": "py-genlayer:0asq35p8mz..." }
#   ]
# }
```

1. `sdk_loader.py` parses the header for dependency hashes
2. `artifacts.py` downloads the runner bundle of the GenVM release, `genvm-runners-all.tar.xz` or, before GenVM 0.3,
   `genvm-universal.tar.xz`, from `genlayerlabs/genvm-manager` or the repository in `GENVM_REPO`. It also downloads
   the runner indexes `executor/<version>/data/*.json` from the smallest platform archive, `genvm-arm64-macos.tar.xz`
   first. A prebuilt GenVM tree, from `GENVM_PREBUILT_DIR` or `GENVMROOT`, carries both and is used without a download
3. `catalog.py` resolves runners per executor line: `latest`, `test` and a missing header take the newest line's
   latest, and upgrade notes compare within the hash's own line. Without indexes the bundle layout is the fallback
4. The runner and every `py-lib-*` it depends on are extracted, following each `runner.json`:

   ```text
   genvm-runners-all.tar.xz
   ├── runners/py-genlayer/<aa>/<rest>.zip
   │   └── runner.json  (Depends: py-lib-genlayer-std, ...)
   ├── runners/py-lib-genlayer-std/<aa>/<rest>.zip
   │   └── genlayer/...
   └── executor/<version>/legacy-runners/.../<aa>/<rest>.tar
   ```

5. The SDK goes on `sys.path` with the WASI module mocked, and `get_schema()` runs the contract to extract its ABI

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
