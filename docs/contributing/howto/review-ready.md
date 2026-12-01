# Review-Ready

What a change must satisfy before review, checked against the diff and shell

## Intent

1. It does what was asked. The PR traces each requirement to evidence; testing the wrong thing does not count
2. Prefer 1 change, reviewable in 1 sitting. Fix defects inside the diff; record those outside it without folding them
   in or dropping them

## Proof

3. Run locally everything that can run locally: `uv lock --check`, `uv run pre-commit run --all-files` (Black, Ruff,
   Pyright and the repository checks, see [setup.md](setup.md#git-hooks)) and the [unit suite](testing.md#unit), plus
   [a real contract](testing.md#a-real-contract) when the change touches artifact resolution, the SDK loader or the
   validator. Use CI only for what cannot run locally
4. Fix Ruff and Pyright findings rather than suppressing them; a suppression names its rule and gives a reason
5. Map the diff to its tests and run all of them. A bug fix has a test that fails without it

Report a suite that did not run as unrun, never as passed

## The Artifact

6. Read the whole diff, including `uv.lock`
7. Leave no known defect, including false prose in comments, docstrings, `README.md` or docs
8. Land documentation in the same PR: `README.md` for user-visible behavior and rules, `docs/contributing/` for
   workflows and architecture
9. CLI flags, `--json` output and the `GenVMLinter` API change additively on a line that already shipped a final;
   anything else waits for the next line, see [committing.md](committing.md)

An open PR with green checks completes the list. `E2E Tests`, approval and landing do not, see [pr.md](pr.md)
