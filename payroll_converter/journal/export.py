from __future__ import annotations

from io import BytesIO
import re

import pandas as pd

from payroll_converter.journal.config import JournalConfig
from payroll_converter.journal.engine import JournalLine

FACT_COLUMNS = [
    "Period", "Entity", "Location", "Class", "Employee",
    "Account", "Debit", "Credit", "Description",
]


def _qbo_account(account: str) -> str:
    """The string QBO matches an account by on journal-entry import.

    QBO matches a top-level account as "<Number> <Name>", but a sub-account by its
    numberless name path — "<Parent Name>:<Child Name>". The parent's account number is
    NOT part of the sub-account's fully-qualified name, so an import string like
    "1910 Due From Sudhalle, LLC:Payroll Advances" fails to match. The config carries the
    number on every account (the CoA convention: same number = same concept), so strip the
    leading "<number> " from each segment of a sub-account path here, at the import edge.
    Top-level accounts (no colon) are left alone and keep their number.
    """
    if ":" not in account:
        return account
    return ":".join(re.sub(r"^\d+\s+", "", seg) for seg in account.split(":"))


def _nest_account(account: str, config: JournalConfig | None) -> str:
    """Put a top-level account under the configured parent (Export_NestUnderParent).

    While the numbered payroll expense accounts still live under the legacy
    "Payroll Expenses" parent in QBO, "6010 Wages" must be imported as the sub-account
    path "Payroll Expenses:6010 Wages", which _qbo_account then makes numberless.
    """
    if config is None or ":" in account:
        return account
    parent = config.export_nest_parent
    pattern = config.export_nest_pattern
    if parent and pattern and re.search(pattern, account):
        return f"{parent}:{account}"
    return account


def lines_to_dataframe(
    lines: list[JournalLine], config: JournalConfig | None = None
) -> pd.DataFrame:
    """Journal lines as a DataFrame, with Account in the form QBO imports.

    Pass config to apply export-only nesting (Export_NestUnderParent).
    """
    records = [
        {
            "Period": l.period,
            "Entity": l.entity,
            "Location": l.location,
            "Class": l.cls,
            "Employee": l.employee,
            "Account": _qbo_account(_nest_account(l.account, config)),
            "Debit": round(l.debit, 2) if l.debit else "",
            "Credit": round(l.credit, 2) if l.credit else "",
            "Description": l.description,
        }
        for l in lines
    ]
    return pd.DataFrame(records, columns=FACT_COLUMNS)


def build_entity_journals(
    lines: list[JournalLine], config: JournalConfig, period: str
) -> dict[str, pd.DataFrame]:
    """One QBO-import-ready JE DataFrame per (entity, location) group."""
    df = lines_to_dataframe(lines, config)
    if df.empty:
        return {}

    paying = config.paying_entity
    group_by = config.export_group_by
    columns = config.export_columns
    aggregate = config.export_aggregate

    journals: dict[str, pd.DataFrame] = {}
    for (entity, location), grp in df.groupby(["Entity", "Location"], sort=True):
        journal_no = _journal_name(entity, location, period, config, paying)
        rows = _aggregate(grp, group_by) if aggregate else grp.copy()
        rows["JournalNo"] = journal_no
        rows["Date"] = _qbo_date(period)
        rows["Memo"] = ""
        rows = _sort_debits_first(rows)
        journals[journal_no] = _select_columns(rows, columns)
    return journals


def _aggregate(grp: pd.DataFrame, group_by: list[str]) -> pd.DataFrame:
    work = grp.copy()
    work["Debit"] = work["Debit"].map(_num)
    work["Credit"] = work["Credit"].map(_num)
    keys = [c for c in group_by if c in work.columns]
    agg = (
        work.groupby(keys, as_index=False, dropna=False)
        .agg({"Debit": "sum", "Credit": "sum"})
    )
    agg["Debit"] = agg["Debit"].round(2)
    agg["Credit"] = agg["Credit"].round(2)
    # carry Location if not part of the group keys
    if "Location" not in agg.columns:
        agg["Location"] = grp["Location"].iloc[0]
    return agg


def _sort_debits_first(rows: pd.DataFrame) -> pd.DataFrame:
    rows = rows.copy()
    rows["_is_debit"] = rows["Debit"].map(_num) > 0
    rows = rows.sort_values(
        by=["_is_debit", "Account"], ascending=[False, True]
    ).drop(columns="_is_debit")
    return rows


def _select_columns(rows: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = rows.copy()
    for col in columns:
        if col not in out.columns:
            out[col] = ""
    # display: blank instead of 0 for empty debit/credit
    for money in ("Debit", "Credit"):
        if money in out.columns:
            out[money] = out[money].map(lambda v: round(_num(v), 2) if _num(v) else "")
    return out[columns].reset_index(drop=True)


def build_review_workbook(
    facts_df: pd.DataFrame,
    lines_df: pd.DataFrame,
    journals: dict[str, pd.DataFrame],
    issues_df: pd.DataFrame,
) -> bytes:
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        issues_df.to_excel(writer, index=False, sheet_name="Validation")
        lines_df.to_excel(writer, index=False, sheet_name="Journal_Lines")
        for name, jdf in journals.items():
            jdf.to_excel(writer, index=False, sheet_name=name[:31])
        facts_df.to_excel(writer, index=False, sheet_name="BambooHR Source")
    return buffer.getvalue()


def _journal_name(entity, location, period, config, paying) -> str:
    abbr_period = period[2:]  # yy-mm-dd
    name = f"PR_{abbr_period}_{entity}"
    if str(entity) == str(paying) and location:
        abbr = location
        for loc in config.locations:
            if loc.qb_location == location or loc.code == location:
                abbr = loc.abbr or location
                break
        name += f"_{abbr}"
    return _safe(name)


def _qbo_date(period: str) -> str:
    parts = period.split("-")
    if len(parts) == 3:
        y, m, d = parts
        return f"{int(m)}/{int(d)}/{y}"
    return period


def _safe(s: str) -> str:
    out = str(s)[:99]
    for ch in "\\/:*?[]":
        out = out.replace(ch, " ")
    return out


def journal_totals(jdf: pd.DataFrame) -> tuple[float, float]:
    """Total (debit, credit) of a journal DataFrame; blank cells count as 0."""
    debit = sum(_num(v) for v in jdf["Debit"]) if "Debit" in jdf.columns else 0.0
    credit = sum(_num(v) for v in jdf["Credit"]) if "Credit" in jdf.columns else 0.0
    return round(debit, 2), round(credit, 2)


def _num(value: object) -> float:
    text = str(value or "").strip().replace(",", "")
    if text in ("", "-"):
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0
