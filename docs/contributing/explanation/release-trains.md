# Release Trains

Why releases move through 2 branches per line, and why only fast-forwards. The steps are in
[release.md](../howto/releasing/release.md)

## Current Train

| Branch | Line |
|---|---|
| `v0.11` | Current stable; tags `v0.11.Z` |
| `v0.11-dev` | Integration for the `v0.11` line; new work targets it, `main` follows it (currently `v0.11-dev`) |

`v0.11` holds the `0.11.0` release commit, which predates this flow and is not in `v0.11-dev`: merge `v0.11` into
`v0.11-dev` before the first final, see [release.md](../howto/releasing/release.md#recovery). No `v0.12-dev` exists
yet; opening it is a maintainer decision, see [new-line.md](../howto/releasing/new-line.md)

`support/ci/ACTIVE_DEV_BRANCH` names the branch `main` is fast-forwarded from and PRs against `main` are retargeted to.
It does not decide where a PR belongs, see [pr.md](../howto/pr.md#target-branch)

## Branches

| Branch | Role | Moves by |
|---|---|---|
| `vX.Y-dev` | Integration: every PR of the line, every release commit | landed PRs, `support/scripts/release.sh` |
| `vX.Y` | Finals only; tags `vX.Y.Z` | `support/scripts/release.sh --promote` |
| `main` | Default branch for GitHub UX and tools that need one; not a target | `Fast-forward main`, along the line its own `ACTIVE_DEV_BRANCH` names |

Older lines stay open for back-ports: a line without a dev branch gets one cut from its stable branch

## Why 2 Dev Branches at Once

On 0.x the minor component is the breaking boundary, so breaking work for the next line cannot land on the current
one. The marker moves to the next line when it is cut, and the previous line keeps shipping patches from its own dev
branch until it is retired, see [new-line.md](../howto/releasing/new-line.md#1-switch-and-branches)

## Why the Bump Happens on Dev

The `vX.Y` ruleset rejects any commit without a green cross-repo `E2E Tests` check. A release commit made on `vX.Y`
after promotion would be a new, untested commit, so the version bump is made on dev, tested there as the head of the
promotion PR, and `vX.Y` is fast-forwarded to that exact commit

## Why Never a Merge Commit

A merge or squash commit is a commit `E2E Tests` did not run on. A squash also breaks ancestry between dev and stable,
so the next promotion conflicts on the version lines. The same holds for PRs into dev: a fast-forward keeps the tested
commit and the landed commit identical. The exception records a stable branch or a previous line's first final in a
dev branch that lacks it, and is itself tested and pushed as is, see
[new-line.md](../howto/releasing/new-line.md#4-before-the-first-final)

## Why the Merge Hold

`--promote` only accepts a dev head that is the release commit. A PR that lands between the release commit and the
promotion means the tested commit is no longer what would ship, and the changelog misses that change, so the release
commit is reverted and cut again

## Why PRs Never Target a Stable Branch

A commit that lands on `vX.Y` first is missing from `vX.Y-dev`, so the next release commit can no longer be
fast-forwarded onto `vX.Y`. A 1-line fix goes through dev and ships with the next release

## Why the Upload Waits for Approval

The PyPI token is a secret of the `Publish` environment, not of the repository, so no other workflow or job can read
it. Only the upload job enters that environment; it waits for a reviewer and runs no repository code, only uploading
what the job before it built. A tag pushed by mistake, or by someone who should not ship, stops there

## Why No Auto-Bump

Versions used to be edited by hand in a release PR. The script derives the version and changelog from conventional
commits, refuses a version history does not produce, and refuses a line change without `--allow-major`, while a human
still decides when to ship
