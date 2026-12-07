# Testing

| Suite | Path | Needs | Runs in CI |
|---|---|---|---|
| Unit | `tests/` | nothing; downloads and GitHub API calls are stubbed | `Tests`, on every PR and push to a `vX.Y-dev` branch |
| A real contract | any contract file | network, or a cached or prebuilt GenVM | no |
| Cross-repo E2E | [genlayer-e2e](https://github.com/genlayerlabs/genlayer-e2e) | the full GenLayer stack | `E2E Tests`, on `/run-e2e`, see [pr.md](pr.md) |

## Unit

What `Tests` runs, on Python 3.10 and 3.12:

```bash
uv run pytest tests/ -q
```

A single file or test: `uv run pytest tests/test_semantic_rules.py -k name -v`

## A Real Contract

The unit suite never downloads a GenVM release, so a change to artifact resolution, the SDK loader or the validator
also needs a run against a real one:

```bash
uv run genvm-lint check path/to/contract.py
uv run genvm-lint schema path/to/contract.py --json
```

The first run downloads the release into `~/.cache/genvm-linter/`, see
[architecture.md](../explanation/architecture.md#caching). Pin the release with `GENVM_VERSION`, or point
`GENVM_PREBUILT_DIR` at a local GenVM tree to skip the download. The latest-release lookup calls the GitHub API
unauthenticated, so repeated runs from 1 address can hit its rate limit; a pinned version or the cache avoids it

## Writing Tests

1. Put tests in `tests/`, next to those of the module they cover
2. Stub every download and GitHub API call with `monkeypatch`, as `tests/test_artifacts.py` does: the suite must pass
   offline
3. A bug fix lands with the test that fails without it
4. Lint rules run against `tests/fixtures/sdk/<line>.tar.xz`, the `genlayer` package of the `py-lib-genlayer-std`
   runner each line ships; `tests/conftest.py` picks one by the contract's version line as `select_line` would,
   else by a `fixture-v0.X` runner hash, else v0.4. Refresh a fixture from an extracted runner with
   `cd <runner dir> && find genlayer -name '*.py' | sort | tar --owner=0 --group=0 --numeric-owner --mtime=2026-01-01 -cJf <fixture> -T -`
5. `tests/test_validate_real_sdk.py` imports the v0.4 fixture, so it runs on Python 3.12 and later only
