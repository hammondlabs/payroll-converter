from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import re
from typing import Iterable

import pandas as pd


HOURS_TEMPLATE_COLUMNS = [
    "Employee #",
    "Hours Worked Date",
    "Pay Rate",
    "Rate Type (REG, OT, or DT)",
    "Hours Worked",
    "Project Name",
    "Task Name",
    "Shift Differential Name",
    "Holiday Name",
    "Qualified OT Hours",
]

EXTRA_PAY_TEMPLATE_COLUMNS = [
    "Employee Number",
    "Amount",
    "Pay Type",
]

PAY_TYPE_CARD_TIPS = "Tips Payable Taxable (OBBB Box 7,12 TP)"
PAY_TYPE_DECLARED_CASH_TIPS = "Tips Non Payable Taxable (OBBB Box 7, 12 TP)"


@dataclass(frozen=True)
class ValidationIssue:
    severity: str
    source: str
    row: str
    message: str


@dataclass
class ConversionResult:
    bamboo_hours: pd.DataFrame
    bamboo_extra_pay: pd.DataFrame
    validation_report: pd.DataFrame
    review_workbook: bytes

    @property
    def has_errors(self) -> bool:
        if self.validation_report.empty:
            return False
        return bool((self.validation_report["severity"] == "ERROR").any())


def read_csv_upload(uploaded_file) -> pd.DataFrame:
    return pd.read_csv(uploaded_file, dtype=str, keep_default_na=False)


def convert_square_to_bamboo(
    hours_df: pd.DataFrame,
    tips_df: pd.DataFrame,
    *,
    hours_template_df: pd.DataFrame | None = None,
    extra_pay_template_df: pd.DataFrame | None = None,
    overtime_multiplier: float = 1.5,
    aggregate_declared_cash_tips: bool = True,
) -> ConversionResult:
    issues: list[ValidationIssue] = []

    hours_df = _normalize_columns(hours_df)
    tips_df = _normalize_columns(tips_df)

    _require_columns(
        hours_df,
        [
            "Employee number",
            "First name",
            "Last name",
            "Job title",
            "Clockout date",
            "Regular hours",
            "Overtime hours",
            "Hourly wage",
            "Declared cash tips",
        ],
        "Square hours export",
    )
    _require_columns(tips_df, ["Name", "Tips"], "Square tips export")

    hours_df = _drop_square_total_rows(hours_df, "Square hours export", issues)
    tips_df = _handle_tips_total_and_untracked_rows(tips_df, issues)

    employee_lookup = _build_employee_lookup(hours_df, issues)
    bamboo_hours = _build_bamboo_hours(hours_df, overtime_multiplier, issues)
    card_tips = _build_card_tip_extra_pay(tips_df, employee_lookup, issues)
    cash_tips = _build_declared_cash_tip_extra_pay(
        hours_df, aggregate_declared_cash_tips, issues
    )

    extra_pay_parts = [df for df in [card_tips, cash_tips] if not df.empty]
    if extra_pay_parts:
        bamboo_extra_pay = pd.concat(extra_pay_parts, ignore_index=True)
    else:
        bamboo_extra_pay = pd.DataFrame(columns=EXTRA_PAY_TEMPLATE_COLUMNS)
    bamboo_hours = _apply_template_columns(
        bamboo_hours, _template_columns(hours_template_df, HOURS_TEMPLATE_COLUMNS)
    )
    bamboo_extra_pay = _apply_template_columns(
        bamboo_extra_pay,
        _template_columns(extra_pay_template_df, EXTRA_PAY_TEMPLATE_COLUMNS),
    )

    validation_report = pd.DataFrame([issue.__dict__ for issue in issues])
    if validation_report.empty:
        validation_report = pd.DataFrame(
            columns=["severity", "source", "row", "message"]
        )

    review_workbook = _build_review_workbook(
        hours_df, tips_df, bamboo_hours, bamboo_extra_pay, validation_report
    )

    return ConversionResult(
        bamboo_hours=bamboo_hours,
        bamboo_extra_pay=bamboo_extra_pay,
        validation_report=validation_report,
        review_workbook=review_workbook,
    )


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    normalized = df.copy()
    normalized.columns = [re.sub(r"\s+", " ", str(col)).strip() for col in df.columns]
    return normalized


def _require_columns(df: pd.DataFrame, required: Iterable[str], source: str) -> None:
    missing = [col for col in required if col not in df.columns]
    if missing:
        raise ValueError(f"{source} is missing required columns: {', '.join(missing)}")


def _drop_square_total_rows(
    df: pd.DataFrame, source: str, issues: list[ValidationIssue]
) -> pd.DataFrame:
    if df.empty:
        return df

    text = df.astype(str).agg(" ".join, axis=1).map(_normalize_name)
    total_mask = text.str.fullmatch(r".*\btotal\b.*", na=False)
    count = int(total_mask.sum())
    if count:
        issues.append(
            ValidationIssue("INFO", source, "multiple", f"Removed {count} total row(s).")
        )
    return df.loc[~total_mask].copy()


def _handle_tips_total_and_untracked_rows(
    tips_df: pd.DataFrame, issues: list[ValidationIssue]
) -> pd.DataFrame:
    clean = tips_df.copy()
    names = clean["Name"].astype(str).map(_normalize_name)

    total_mask = names.eq("total")
    if total_mask.any():
        issues.append(
            ValidationIssue(
                "INFO",
                "Square tips export",
                "multiple",
                f"Removed {int(total_mask.sum())} total row(s).",
            )
        )
        clean = clean.loc[~total_mask].copy()
        names = clean["Name"].astype(str).map(_normalize_name)

    untracked_mask = names.eq("untracked employees")
    if untracked_mask.any():
        for index, row in clean.loc[untracked_mask].iterrows():
            tips_amount = _money(row.get("Tips", "0"))
            severity = "ERROR" if tips_amount != 0 else "INFO"
            message = (
                "Untracked Employees has a non-zero tips value. Investigate Square before importing."
                if tips_amount != 0
                else "Removed zero-value Untracked Employees row."
            )
            issues.append(
                ValidationIssue(severity, "Square tips export", str(index + 2), message)
            )
        clean = clean.loc[~untracked_mask].copy()

    return clean


def _build_employee_lookup(
    hours_df: pd.DataFrame, issues: list[ValidationIssue]
) -> dict[str, str]:
    lookup: dict[str, str] = {}
    conflicts: dict[str, set[str]] = {}

    for _, row in hours_df.iterrows():
        employee_number = str(row.get("Employee number", "")).strip()
        name = _normalize_name(
            f"{row.get('First name', '')} {row.get('Last name', '')}"
        )
        if not name or not employee_number:
            continue
        if name in lookup and lookup[name] != employee_number:
            conflicts.setdefault(name, {lookup[name]}).add(employee_number)
        lookup[name] = employee_number

    for name, employee_numbers in conflicts.items():
        issues.append(
            ValidationIssue(
                "ERROR",
                "Square hours export",
                "multiple",
                f"Employee name '{name}' maps to multiple employee numbers: {', '.join(sorted(employee_numbers))}.",
            )
        )

    return lookup


def _build_bamboo_hours(
    hours_df: pd.DataFrame,
    overtime_multiplier: float,
    issues: list[ValidationIssue],
) -> pd.DataFrame:
    records: list[dict[str, object]] = []

    for index, row in hours_df.iterrows():
        employee_number = str(row.get("Employee number", "")).strip()
        clockout_date = str(row.get("Clockout date", "")).strip()
        job_title = str(row.get("Job title", "")).strip()
        hourly_wage = _money(row.get("Hourly wage", "0"))
        regular_hours = _number(row.get("Regular hours", "0"))
        overtime_hours = _number(row.get("Overtime hours", "0"))

        if not employee_number:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    "Square hours export",
                    str(index + 2),
                    "Missing employee number.",
                )
            )
        if (regular_hours or overtime_hours) and not clockout_date:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    "Square hours export",
                    str(index + 2),
                    "Missing clockout date.",
                )
            )
        if overtime_hours and not hourly_wage:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    "Square hours export",
                    str(index + 2),
                    "Overtime hours exist but hourly wage is blank or zero.",
                )
            )

        base = {
            "Employee #": employee_number,
            "Hours Worked Date": clockout_date,
            "Project Name": job_title,
            "Task Name": "",
            "Shift Differential Name": "",
            "Holiday Name": "",
            "Qualified OT Hours": "",
        }

        if regular_hours:
            records.append(
                {
                    **base,
                    "Pay Rate": _round_money(hourly_wage),
                    "Rate Type (REG, OT, or DT)": "REG",
                    "Hours Worked": _round_hours(regular_hours),
                }
            )

        if overtime_hours:
            records.append(
                {
                    **base,
                    "Pay Rate": _round_money(hourly_wage * overtime_multiplier),
                    "Rate Type (REG, OT, or DT)": "OT",
                    "Hours Worked": _round_hours(overtime_hours),
                    "Qualified OT Hours": _round_hours(overtime_hours),
                }
            )

    return pd.DataFrame(records, columns=HOURS_TEMPLATE_COLUMNS)


def _build_card_tip_extra_pay(
    tips_df: pd.DataFrame,
    employee_lookup: dict[str, str],
    issues: list[ValidationIssue],
) -> pd.DataFrame:
    records: list[dict[str, object]] = []

    for index, row in tips_df.iterrows():
        name = str(row.get("Name", "")).strip()
        normalized_name = _normalize_name(name)
        tips_amount = _money(row.get("Tips", "0"))

        if tips_amount == 0:
            continue

        employee_number = employee_lookup.get(normalized_name, "")
        if not employee_number:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    "Square tips export",
                    str(index + 2),
                    f"Could not match employee name '{name}' to an employee number from the hours export.",
                )
            )

        records.append(
            {
                "Employee Number": employee_number,
                "Amount": _round_money(tips_amount),
                "Pay Type": PAY_TYPE_CARD_TIPS,
            }
        )

    return pd.DataFrame(records, columns=EXTRA_PAY_TEMPLATE_COLUMNS)


def _build_declared_cash_tip_extra_pay(
    hours_df: pd.DataFrame,
    aggregate_declared_cash_tips: bool,
    issues: list[ValidationIssue],
) -> pd.DataFrame:
    rows = []

    for index, row in hours_df.iterrows():
        amount = _money(row.get("Declared cash tips", "0"))
        if amount == 0:
            continue
        employee_number = str(row.get("Employee number", "")).strip()
        if not employee_number:
            issues.append(
                ValidationIssue(
                    "ERROR",
                    "Square hours export",
                    str(index + 2),
                    "Declared cash tips exist but employee number is missing.",
                )
            )
        rows.append({"Employee Number": employee_number, "Amount": amount})

    if not rows:
        return pd.DataFrame(columns=EXTRA_PAY_TEMPLATE_COLUMNS)

    cash_df = pd.DataFrame(rows)
    if aggregate_declared_cash_tips:
        cash_df = (
            cash_df.groupby("Employee Number", as_index=False, dropna=False)["Amount"]
            .sum()
            .copy()
        )

    cash_df["Amount"] = cash_df["Amount"].map(_round_money)
    cash_df["Pay Type"] = PAY_TYPE_DECLARED_CASH_TIPS
    return cash_df[EXTRA_PAY_TEMPLATE_COLUMNS]


def _template_columns(
    template_df: pd.DataFrame | None, default_columns: list[str]
) -> list[str]:
    if template_df is None:
        return default_columns
    columns = [str(col).strip() for col in template_df.columns]
    return columns or default_columns


def _apply_template_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    output = df.copy()
    for col in columns:
        if col not in output.columns:
            output[col] = ""
    return output[columns]


def _build_review_workbook(
    hours_df: pd.DataFrame,
    tips_df: pd.DataFrame,
    bamboo_hours: pd.DataFrame,
    bamboo_extra_pay: pd.DataFrame,
    validation_report: pd.DataFrame,
) -> bytes:
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        validation_report.to_excel(writer, index=False, sheet_name="Validation")
        bamboo_hours.to_excel(writer, index=False, sheet_name="Bamboo Hours")
        bamboo_extra_pay.to_excel(writer, index=False, sheet_name="Bamboo Extra Pay")
        hours_df.to_excel(writer, index=False, sheet_name="Square Hours")
        tips_df.to_excel(writer, index=False, sheet_name="Square Tips")
    return buffer.getvalue()


def _normalize_name(value: object) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9\s]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _number(value: object) -> float:
    text = str(value or "").strip()
    if text == "":
        return 0.0
    text = text.replace(",", "")
    try:
        return float(text)
    except ValueError:
        return 0.0


def _money(value: object) -> float:
    text = str(value or "").strip()
    if text == "":
        return 0.0
    is_negative = text.startswith("(") and text.endswith(")")
    text = text.replace("$", "").replace(",", "").replace("(", "").replace(")", "")
    try:
        amount = float(text)
    except ValueError:
        return 0.0
    return -amount if is_negative else amount


def _round_money(value: float) -> float:
    return round(float(value), 2)


def _round_hours(value: float) -> float:
    return round(float(value), 4)
