# GenVM Linter

Fast validation and ABI schema extraction for GenLayer intelligent contracts, published as `genvm-linter` with the
`genvm-lint` command

Before changing this repository, read the matching page in `docs/contributing/`:
a task has a how-to, a design question has an explanation

## Invariants

1. Every change targets the `vX.Y-dev` branch of its line; `main` and `vX.Y` only move by automation and
   `support/scripts/release.sh --promote`
2. Never edit the version in `pyproject.toml`, `uv.lock` or `CHANGELOG.md` by hand: `support/scripts/release.sh` owns
   them. `__version__` reads the installed package metadata
3. Run `uv lock --check` before any unlocked `uv sync` or `uv run`, which silently rewrites a stale `uv.lock`
4. Tests run offline: stub every download and GitHub API call, as `tests/test_artifacts.py` does
5. Keep `--json` output and the `GenVMLinter` / `ValidationResult` API backwards compatible: the VS Code extension and
   Studio consume them
6. Import numpy before the GenLayer SDK: the SDK registers its numpy types only when numpy is already in `sys.modules`,
   see [architecture.md](docs/contributing/explanation/architecture.md)

## Layout

| Path | Holds |
|---|---|
| `src/genvm_linter/cli.py` | Click CLI: `check`, `lint`, `validate`, `schema`, `typecheck`, `setup`, `stubs`, `download`, `cache`; legacy VS Code mode |
| `src/genvm_linter/lint/` | Layer 1, lint: `interp.py` runs the contract on abstract values with the SDK source, `sdk_analysis.py` turns that into non-determinism and GL-S rules, `safety.py` imports and calls, `structure.py` header, public methods, storage |
| `src/genvm_linter/contract_input.py` | Reads a contract file, multi-file directory or `.zip`: main module, runner, GenVM version |
| `src/genvm_linter/validate/` | Layer 2, SDK validation: `artifacts.py` downloads and caches GenVM releases, `catalog.py` resolves runners from executor indexes, `sdk_loader.py` loads the SDK, `validator.py` validates and extracts the schema |
| `src/genvm_linter/output.py` | Human, JSON and VS Code formatters |
| `src/genvm_linter/stubs.py` | `stubs`: the release's SDK sources written out as `.pyi` |
| `src/genvm_linter/linter.py`, `rules/` | Backwards-compatible `GenVMLinter` API for Studio |
| `tests/` | Offline unit tests; `tests/fixtures/sdk/` holds the standard library of each GenVM line |
| `support/scripts/` | Release tooling and branch policy |
| `support/ci/` | Data read by CI, such as `ACTIVE_DEV_BRANCH` |
| `.agents/skills/` | Agent skills; `genvm-lint` is for linting contracts with the published CLI, not for changing this repository |

## Tutorial
- [first-contribution.md](docs/contributing/tutorial/first-contribution.md) — clone, change, test, commit, open the PR

## How-To
- [setup.md](docs/contributing/howto/setup.md) — uv dev environment, git hooks, editable install into another project
- [testing.md](docs/contributing/howto/testing.md) — the unit suite, a contract against a real GenVM release
- [committing.md](docs/contributing/howto/committing.md) — conventional commits and how each type moves the version
- [pr.md](docs/contributing/howto/pr.md) — target branch, required checks, cross-repo E2E, landing
- [review-ready.md](docs/contributing/howto/review-ready.md) — the checks a change must pass before it is put up for review

## How-To/Releasing
- [release.md](docs/contributing/howto/releasing/release.md) — release candidates, finals, promotion and recovery
- [new-line.md](docs/contributing/howto/releasing/new-line.md) — opening `vX.Y-dev` / `vX.Y` and switching the active line

## How-To/Extending
- [add-a-rule.md](docs/contributing/howto/extending/add-a-rule.md) — a new lint rule: code, severity, suggestion, tests, docs
- [add-a-skill.md](docs/contributing/howto/extending/add-a-skill.md) — agent skills in `.agents/`, the symlink, skill vs how-to

## How-To/Docs
- [style.md](docs/contributing/howto/docs/style.md) — prose conventions for docs, comments and commit bodies

## Explanation
- [architecture.md](docs/contributing/explanation/architecture.md) — the 2 validation layers, GenVM artifact resolution,
  caching
- [docs-layout.md](docs/contributing/explanation/docs-layout.md) — the 4 kinds of page and where each belongs
- [release-trains.md](docs/contributing/explanation/release-trains.md) — the current train, why dev and stable branches,
  fast-forwards only, approved uploads
