from __future__ import annotations

from datetime import datetime

import pandas as pd

from payroll_converter.journal.engine import EmployeeFact, ValidationIssue

# --- BambooHR export column names ---
COL_PAY_DATE = "Pay Date"
COL_EMP_ID = "BHR Employee Id"
COL_FIRST_NAME = "First Name"
COL_LAST_NAME = "Last Name"
COL_LOCATION = "Location Name"
COL_DEPARTMENT = "Department Name"
COL_GROSS = "Total Gross Wage"
COL_TAXABLE = "Total Taxable Wages"
COL_NONTAXABLE = "Total Non-Taxable Wages"
COL_REIMBURSEMENT = "Wages-Reimbursement - Non Taxable"
COL_DD_NET = "Total Direct Deposit Net"
COL_CHECK_NET = "Total Check Net"
COL_TIPS_PAYABLE = "Wages-Tips Payable Taxable (OBBB Box 7,12 TP)"
COL_TIPS_NONPAYABLE = "Wages-Tips Non Payable Taxable (OBBB Box 7, 12 TP)"
COL_EE_TAX_TOTAL = "Total Employee Tax"
COL_ER_TAX_TOTAL = "Total Employer Tax"
COL_DED_COLLECTED = "Total Collected Deductions"
COL_DED_UNCOLLECTED = "Total Uncollected Deductions"

# ER tax component columns -> canonical keys
ER_TAX_COLUMNS = {
    "Tax-Social Security-ER": "ER Social Security",
    "Tax-Medicare-ER": "ER Medicare",
    "Tax-FUTA-ER": "ER FUTA",
    "Tax-AZ-UI-ER": "ER AZ SUTA",
    "Tax-OR-UI-ER": "ER OR UI",
    "Tax-OR-Trans - Trimet-ER": "ER OR Transit",
    "Tax-OR-PL-ER-ER": "ER OR PL",
    "Tax-OR-WBF-ER-ER": "ER OR WBF",
}

# Benefit groups: canonical name -> substrings that identify the deduction type.
# Each group produces "<Name> EE", "<Name> ER", and "<Name> EE+ER" canonical keys.
BENEFIT_GROUPS = {
    # "EMI Health" covers the EMI Health 2000/5000 HSA/7500 plans in both the bare and
    # parenthesised spellings BambooHR has used. The 5000 plan is HSA-*qualified*, but the
    # deduction is a premium, so it belongs here and not in the HSA group — that group is
    # the Health Equity HSA *contribution*, which is a different liability (2260).
    # "Missed deductions for health insurance" is the catch-up type payroll admin creates
    # when a prior period under-withheld a premium; it clears the same 2240 payable.
    "Health": [
        "Medical",
        "Dental",
        "Vision",
        "EMI Health",
        "Missed deductions for health insurance",
    ],
    "Colonial": ["Colonial"],
    "HSA": ["Health Equity"],
    "401k": ["Accrue 401(k)", "Accrue Roth 401(k)"],
}
# Deductions handled on their own (not rolled into a benefit group)
LOAN_TOKENS = ["Guideline 401(k) Loan", "Guideline 401k Loan"]
# Personal spend on a company Ramp card, recovered by withholding from pay. Not a benefit:
# the original charge still has to be coded to whatever expense it actually was, so the
# credit parks in Ask My Accountant for follow-up rather than in a payroll liability.
RAMP_TOKENS = ["Personal spend on ramp card"]

# EE-only deductions posted under their own canonical key: key -> identifying substrings.
STANDALONE_EE_DEDUCTIONS = {
    "401k Loan EE": LOAN_TOKENS,
    "Ramp Personal Spend EE": RAMP_TOKENS,
}

# Each benefit is emitted in EE / ER / EE+ER variants because different entities post
# different variants (the paying entity posts the EE deduction; the subs post ER expense +
# the EE+ER intercompany credit). "Net Pay + Total Taxes" is an intercompany-only calc key.
# It is normal and expected for the non-applicable variants to match no rule on a given
# entity, so the engine should NOT warn about them. Omissions that actually matter are still
# caught by the per-entity balance check and the net-pay-identity (Unreconciled Net) guard.
OPTIONAL_KEYS: frozenset[str] = frozenset(
    {f"{name} {flavor}" for name in BENEFIT_GROUPS for flavor in ("EE", "ER", "EE+ER")}
    | {"Net Pay + Total Taxes"}
)


def read_bamboo_export(uploaded_file) -> pd.DataFrame:
    return pd.read_csv(uploaded_file, dtype=str, keep_default_na=False)


def build_employee_facts(
    df: pd.DataFrame,
    issues: list[ValidationIssue] | None = None,
) -> tuple[list[EmployeeFact], str]:
    """Aggregate the BambooHR rows to one EmployeeFact per employee and derive the period."""
    issues = issues if issues is not None else []
    df = _normalize_columns(df)
    _require_columns(df, [COL_PAY_DATE, COL_EMP_ID, COL_LOCATION, COL_GROSS])

    period = _derive_period(df)
    ded_cols = [c for c in df.columns if c.startswith("Ded-")]
    unmapped_ded_cols = _unmapped_ded_columns(ded_cols)

    facts: list[EmployeeFact] = []
    for emp_id, group in df.groupby(COL_EMP_ID, sort=True):
        emp_id = str(emp_id).strip()
        location = _first_nonempty(group[COL_LOCATION])
        department = _first_nonempty(group.get(COL_DEPARTMENT, pd.Series(dtype=str)))
        first = _first_nonempty(group.get(COL_FIRST_NAME, pd.Series(dtype=str)))
        last = _first_nonempty(group.get(COL_LAST_NAME, pd.Series(dtype=str)))
        name = f"{first} {last}".strip()

        def col_sum(name: str) -> float:
            if name not in group.columns:
                return 0.0
            return round(group[name].map(_num).sum(), 2)

        gross = col_sum(COL_GROSS)
        taxable = col_sum(COL_TAXABLE)
        nontaxable = col_sum(COL_NONTAXABLE)
        tips_payable = col_sum(COL_TIPS_PAYABLE)
        tips_nonpayable = col_sum(COL_TIPS_NONPAYABLE)

        # Non-taxable wages split into reimbursements (own column) and contractor pay
        # (no dedicated column -> whatever non-taxable remains after reimbursements).
        reimbursement = col_sum(COL_REIMBURSEMENT)
        contractor = round(nontaxable - reimbursement, 2)
        if contractor < -0.01:
            issues.append(
                ValidationIssue(
                    "WARNING",
                    f"employee {emp_id}",
                    "non-taxable wages",
                    f"Reimbursement ({reimbursement:.2f}) exceeds Total Non-Taxable Wages "
                    f"({nontaxable:.2f}); contractor-pay derivation may be wrong.",
                )
            )
            contractor = 0.0

        # A deduction column matching no benefit group never becomes a canonical key, so the
        # engine never sees it and cannot warn about it. Name it here instead of leaving the
        # bare balance error (EE side) or a silently understated benefit (ER side).
        for col in unmapped_ded_cols:
            amount = round(group[col].map(_num).sum(), 2)
            if abs(amount) <= 0.01:
                continue
            if "-EE-" in col:
                effect = (
                    "it is withheld from net pay but has no offsetting credit, so the "
                    "journal is out of balance by this amount"
                )
            else:
                effect = (
                    "employer benefit expense and the matching liability are both "
                    "understated by this amount (the journal still balances)"
                )
            issues.append(
                ValidationIssue(
                    "WARNING",
                    f"employee {emp_id}",
                    col,
                    f"Deduction column '{col}' (${amount:.2f}) matches no benefit group "
                    f"and was not posted — {effect}. Add a token for it to BENEFIT_GROUPS "
                    f"in bamboo_adapter.py (plus an account rule in accounts.json if it "
                    f"needs an account of its own).",
                )
            )

        values: dict[str, float] = {}
        # Wages / tips / net. Base wages come from TAXABLE wages (net of tips); the
        # non-taxable contractor pay and reimbursements are posted to their own accounts.
        values["Total Wages"] = round(taxable - tips_payable - tips_nonpayable, 2)
        values["Paycheck Tips"] = tips_payable
        values["Contractor Pay"] = contractor
        values["Reimbursement"] = reimbursement
        net_pay = col_sum(COL_DD_NET) + col_sum(COL_CHECK_NET)
        values["Net Pay"] = round(net_pay, 2)

        # Taxes
        ee_tax = col_sum(COL_EE_TAX_TOTAL)
        er_tax = col_sum(COL_ER_TAX_TOTAL)
        values["Total EE+ER Taxes"] = round(ee_tax + er_tax, 2)
        values["Net Pay + Total Taxes"] = round(net_pay + ee_tax + er_tax, 2)
        for src, key in ER_TAX_COLUMNS.items():
            values[key] = col_sum(src)

        # Benefits grouped by vendor concept, split EE / ER
        for benefit, tokens in BENEFIT_GROUPS.items():
            ee = _sum_matching(group, ded_cols, tokens, "EE")
            er = _sum_matching(group, ded_cols, tokens, "ER")
            values[f"{benefit} EE"] = ee
            values[f"{benefit} ER"] = er
            values[f"{benefit} EE+ER"] = round(ee + er, 2)

        # Standalone EE-only deductions (401k loan, Ramp personal spend)
        for key, tokens in STANDALONE_EE_DEDUCTIONS.items():
            values[key] = _sum_matching(group, ded_cols, tokens, "EE")

        # Net-pay identity: Gross - EE tax - EE deductions - non-payable tips should equal Net.
        # Any residual is an unidentified withholding (e.g. a deduction type missing from the
        # export, or a tax-only off-cycle adjustment). Route it to 2215 Payroll Suspense so the
        # JE balances, and flag it for review. 2215 is a manual-corrections account: a clean run
        # leaves this at zero, and the engine skips zero values, so 2215 never hits the JE.
        ee_ded_total = sum(
            group[c].map(_num).sum() for c in ded_cols if c.endswith("-EE-Uncollected")
        )
        residual = round(gross - ee_tax - ee_ded_total - tips_nonpayable - net_pay, 2)
        values["Unreconciled Net"] = residual
        if abs(residual) > 0.01:
            issues.append(
                ValidationIssue(
                    "WARNING",
                    f"employee {emp_id}",
                    "unreconciled net",
                    f"${residual:.2f} of net pay is unexplained by gross/taxes/deductions "
                    f"and was routed to 2215 Payroll Suspense — investigate (likely a deduction "
                    f"type missing from the export or an off-cycle adjustment). 2215 should be "
                    f"empty on a clean run; clear it with a manual correction.",
                )
            )

        facts.append(
            EmployeeFact(
                employee_id=emp_id,
                location_name=location,
                department=department,
                values={k: round(v, 2) for k, v in values.items()},
                name=name,
            )
        )

    return facts, period


def _unmapped_ded_columns(ded_cols: list[str]) -> list[str]:
    """Deduction columns that match no benefit group and no loan token.

    These are dropped silently by the aggregation below, so a new BambooHR deduction type
    shows up only as an unexplained balance error. Returned so the caller can name them.
    """
    tokens = [tok for toks in BENEFIT_GROUPS.values() for tok in toks] + [
        tok for toks in STANDALONE_EE_DEDUCTIONS.values() for tok in toks
    ]
    return [
        col
        for col in ded_cols
        if ("-EE-" in col or "-ER-" in col)
        and not any(tok.lower() in col.lower() for tok in tokens)
    ]


def _sum_matching(group: pd.DataFrame, ded_cols: list[str], tokens: list[str], side: str) -> float:
    total = 0.0
    for col in ded_cols:
        if f"-{side}-" not in col:
            continue
        if any(tok.lower() in col.lower() for tok in tokens):
            total += group[col].map(_num).sum()
    return round(total, 2)


def _derive_period(df: pd.DataFrame) -> str:
    dates = [d for d in (_parse_date(v) for v in df[COL_PAY_DATE]) if d is not None]
    if not dates:
        return datetime.now().strftime("%Y-%m-%d")
    end = max(dates)
    # Monthly JE -> last day of the pay month
    if end.month == 12:
        nxt = end.replace(year=end.year + 1, month=1, day=1)
    else:
        nxt = end.replace(month=end.month + 1, day=1)
    last_day = (nxt - pd.Timedelta(days=1)).date()
    return last_day.strftime("%Y-%m-%d")


def _parse_date(value: object):
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _first_nonempty(series: pd.Series) -> str:
    for v in series:
        s = str(v).strip()
        if s:
            return s
    return ""


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(c).strip() for c in df.columns]
    return out


def _require_columns(df: pd.DataFrame, required: list[str]) -> None:
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"BambooHR export is missing required columns: {', '.join(missing)}")


def _num(value: object) -> float:
    text = str(value or "").strip().replace(",", "").replace("$", "")
    if text in ("", "-"):
        return 0.0
    neg = text.startswith("(") and text.endswith(")")
    text = text.replace("(", "").replace(")", "")
    try:
        v = float(text)
    except ValueError:
        return 0.0
    return -v if neg else v
