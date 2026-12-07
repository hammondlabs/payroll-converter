# QBO account matching on journal-entry import

How QuickBooks Online matches the `Account` column of an imported journal entry to an
account in the chart of accounts. Get this wrong and the import fails the row with an
"account not found" error even though the account exists.

## The rule

QBO identifies accounts differently depending on whether the target is a top-level
account or a sub-account:

| Account kind | String QBO matches on | Example |
| --- | --- | --- |
| **Top-level** (no parent) | `"<Number> <Name>"` — number prefix **kept** | `6010 Wages` |
| **Sub-account** (has a parent) | **numberless** full name path `"<Parent Name>:<Child Name>"` — number **dropped from every segment** | `Due From Sudhalle, LLC:Payroll Advances` |

Key points:

- A **top-level** account must carry its number prefix to match.
- A **sub-account** must be given as the colon-delimited path to it, with the account
  number stripped from **each** segment — the parent's number is **not** part of the
  sub-account's fully-qualified name.
- Nesting deeper than one level drops the number from every segment:
  `Grandparent:Parent:Child` (all numberless).

## Why this bites us

Our chart of accounts follows the convention **same number = same concept across every
entity**, so the config in `config/journal/` carries an account number on *every*
account, parents and children alike. That is correct for our records, but it is **not**
the string QBO wants for a sub-account on import. So a config value like:

```
1910 Due From Sudhalle, LLC:Payroll Advances
```

must be emitted to the import CSV as:

```
Due From Sudhalle, LLC:Payroll Advances
```

## Where this is handled

The translation happens at the **export edge only** — `_qbo_account()` in
`payroll_converter/journal/export.py`, applied in `lines_to_dataframe()`:

```python
def _qbo_account(account: str) -> str:
    if ":" not in account:          # top-level: keep the number
        return account
    # sub-account path: strip "<number> " from each segment
    return ":".join(re.sub(r"^\d+\s+", "", seg) for seg in account.split(":"))
```

Design choice: the number is stripped **only here, at the import boundary**, not in the
config and not on the `JournalLine` objects. That keeps the "every account is numbered"
convention intact everywhere internally (config, engine, tests) and confines the QBO
quirk to the one place that produces import files.

## If you are building the journal-creation tool

- Store/compute accounts with their numbers (consistent with the CoA convention).
- Convert to the QBO match string **only** when writing the import file, using the rule
  above: leave top-level accounts numbered, strip numbers from every segment of a
  colon-delimited sub-account path.
- Test both shapes: a numbered top-level account survives unchanged, and a sub-account
  path comes out with no segment beginning with a digit. See
  `tests/test_journal.py::test_sub_account_export_strings_drop_parent_number`.
