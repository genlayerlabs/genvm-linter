# Committing

PRs land by fast-forward, so every commit on a PR reaches the branch as written and follows this format. Squash fixups
before review; the PR title follows it too

## Format

```text
<type>(<scope>)!: <subject> <gitmoji>

<body>

BREAKING CHANGE: <what breaks and how to migrate>
```

1. **Type** — `feat`, `fix`, `perf`, `build`, `chore`, `ci`, `docs`, `refactor`, `revert`, `style` or `test`,
   lowercase
2. **Scope** — optional; the component, such as `lint`, `validate`, `cli`, `release`
3. **`!`** — marks a breaking change, as does a `BREAKING CHANGE:` footer
4. **Subject** — imperative, lowercase, no trailing period, ≲72 characters; the hook rejects over 120
5. **Gitmoji** — optional, 1 to 3 trailing [gitmoji](https://gitmoji.dev) glyphs for the precise intent, such as `✨` or
   `🐛`
6. **Body** — why, not what; the diff already says what

The `commit-msg` hook, see [setup.md](setup.md#git-hooks), checks the type, scope, gitmoji and subject length, and
rejects AI attribution. CI runs the same check on every commit of a PR and on its title

On 0.x the minor component is the breaking boundary: a `feat!`, `fix!` or `BREAKING CHANGE:` belongs on the next line,
see [BRANCHING.md](../../BRANCHING.md)

## Squash Commits

A commit that squashes several changes lists each as a `* <type>(<scope>): <subject>` bullet in the body; the hook
checks every bullet as its own subject
