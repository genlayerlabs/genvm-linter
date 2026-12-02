# Setup

## Prerequisites

1. Python 3.10 or newer; the hooks need 3.11 or newer, and `.python-version` picks 3.12
2. [uv](https://docs.astral.sh/uv/)

## Dev Environment

```bash
git clone https://github.com/genlayerlabs/genvm-linter.git
cd genvm-linter
uv lock --check
uv sync --group dev
```

`uv sync` creates `.venv/` from `uv.lock`; run tools through `uv run`. Run `uv lock --check` before any unlocked
`uv sync` or `uv run`: they silently rewrite a stale `uv.lock` and hide it. After changing dependencies in
`pyproject.toml`, run `uv lock` and commit `uv.lock`: CI runs `uv lock --check`

## Dependencies

1. A runtime dependency in `[project] dependencies` takes only a lower bound, `click>=8.0`: users install the linter
   next to their own pins, and `==` or `~=` makes it unresolvable for them. Exact versions belong in `uv.lock`
2. Raise the lower bound in the same PR that starts using an API newer than it, then `uv lock`. CI installs what
   `uv.lock` pins, never the bound itself, so nothing catches a bound left too low
3. Tools in the `dev` group are pinned with `==`, so local hooks and CI run the same version

## Git Hooks

```bash
uv run pre-commit install
```

`.pre-commit-config.yaml` fixes trailing whitespace and final newlines, checks JSON, TOML and YAML, checks local
Markdown links and checks commit messages, see [committing.md](committing.md). `uv run pre-commit run --all-files` runs
them on the whole tree, as CI does, with the `pre-commit` version from `uv.lock`

## Building

`uv build` writes the sdist and wheel to `dist/`

## Using a Local Checkout From Another Project

```bash
pip install -e path/to/genvm-linter --config-settings editable_mode=strict
```

An editable install picks up source changes without reinstalling; reinstall only after changing project metadata. In a
uv project use `uv add --editable path/to/genvm-linter` instead
