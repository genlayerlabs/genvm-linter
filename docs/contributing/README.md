# Contributing to GenVM Linter

1. [First Contribution](tutorial/first-contribution.md) — end-to-end walkthrough: clone, change, test, commit, open the PR
2. [How-To Guides](howto/README.md) — setup, testing, committing, PRs, lint rules, releasing
3. [Explanation](explanation/architecture.md) — why things are the way they are, starting with the architecture
4. [Text Style](howto/docs/style.md) — how prose is written here

## Requirements

A PR targets the `vX.Y-dev` branch of its line, has a conventional-commit title, and passes `validate-end`.
See [pr.md](howto/pr.md)

## AI Agents

[AGENTS.md](../../AGENTS.md) is the entry point for AI agents; `CLAUDE.md` links to it. Skills live in
[`.agents/skills/`](../../.agents/skills/), see [add-a-skill.md](howto/extending/add-a-skill.md)
