# Pull Requests

## Target Branch

| Change | Base |
|---|---|
| Fix or feature for the current line | `vX.Y-dev` named in `support/ci/ACTIVE_DEV_BRANCH` on `main` |
| Breaking change, or work for the next line | the next `vX.Y-dev`, if it exists |
| Fix for an older line | that line's `vX.Y-dev`; port it forward in a separate PR |

1. A PR opened against `main` is retargeted to the active dev branch by `Retarget main PRs`
2. Only the promotion PR targets a stable branch, see [release.md](releasing/release.md). `Branch Policy` enforces it
   for every line: it fails a PR into `vX.Y` whose head is not `vX.Y-dev`

## Checks

| Check | Gate | Trigger |
|---|---|---|
| `validate-end` | must pass | every push to the PR, and a title or base edit |
| `E2E Tests` | advisory on a dev branch, required to promote | a `/run-e2e` comment by a member or collaborator |

`validate-end` closes the `Tests` workflow and passes only when all of its jobs pass: unit tests, pre-commit, branch
policy, and commit messages, which checks every commit message, the PR title, the subject of a squash merge, and the
body against `.github/pr-lint.toml`

`E2E Tests` runs the PR against the full stack from [genlayer-e2e](https://github.com/genlayerlabs/genlayer-e2e). Only
branches listed in its `release-trains.yaml` are enrolled; a PR into another branch gets *Request needs attention*.
Comment a plain `/run-e2e`; `/run-e2e all` is not needed and costs the shared runner budget

### Changes in Other Repositories

A PR that needs an unmerged change in another GenLayer repository names it in its body, 1 line per PR, and E2E tests
them together:

```text
Depends-On: genlayerlabs/genlayer-testing-suite#123
```

## Description

1. Title is a conventional commit, see [committing.md](committing.md)
2. Body says why, what changed for contract authors or the VS Code extension, and how it was tested
3. Link the issue, if any
4. A `## Delivery Context` section, when present, holds 1 `Depends-On: <ref>` or `Closes <TEAM>-<n>` per line, and
   every `##` heading is in Title Case

## Landing

A maintainer lands a PR once it is [review-ready](review-ready.md), approved and green. The base is fast-forwarded to
the PR head, which GitHub marks as merged:

```bash
git push origin <head-sha>:refs/heads/vX.Y-dev
```

Never land with a merge commit: neither the merge button, GitHub auto-merge, nor the E2E App's `/merge` or
`/merge-train`. A merge commit is a commit no check ran on. Rebase the PR on its base first if it is behind
