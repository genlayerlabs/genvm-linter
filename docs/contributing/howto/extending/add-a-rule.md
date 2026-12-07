# Adding a Lint Rule

1. Add the check to the lint layer, see [architecture.md](../../explanation/architecture.md#lint-the-sdk-source-interpreted):

   | File | Rules about |
   |---|---|
   | `src/genvm_linter/lint/sdk_analysis.py` | What runs in non-deterministic blocks, GL-S semantic rules |
   | `src/genvm_linter/lint/safety.py` | Imports and calls |
   | `src/genvm_linter/lint/structure.py` | The header, contract classes, storage types, method signatures |

   It returns a `SafetyWarning` or `StructureWarning` with a code, a message, a line and a column. Take facts about the
   SDK from the interpreter's results, not a list of names: a list goes stale with the next SDK and differs between
   lines. A fact the SDK source cannot give gets a table with a one-line comment saying why. A check the SDK performs
   itself when it loads a contract belongs to `validate`

2. Pick an unused code; its prefix sets the severity:

   | Code | Severity |
   |---|---|
   | `W0xx` | Warning |
   | `E0xx` | Error |
   | `E1xx` | Error; taken by file and SDK validation errors |
   | `GL-Sxx` | Warning, or an error when listed in `_ERROR_CODES` in `lint/linter.py` and in the severity checks of `linter.py` |

3. Add the fix hint to `_get_suggestion()` in `src/genvm_linter/linter.py`, which Studio shows
4. Test it in `tests/`: a contract the rule flags, and a near miss it must not flag, for each GenVM line the fixtures
   carry. `tests/test_nondet_rules.py` is the worked example
5. Describe what the rule catches in `README.md`, under *How It Works*, where users look for what the linter checks
