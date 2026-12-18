from __future__ import annotations

from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
import zipfile

import pandas as pd
import streamlit as st

from payroll_converter.journal import OPTIONAL_KEYS, build_config, build_journal
from payroll_converter.journal.bamboo_adapter import build_employee_facts, read_bamboo_export
from payroll_converter.journal.config import DEFAULT_CONFIG_DIR
from payroll_converter.journal.export import (
    build_entity_journals,
    build_review_workbook,
    journal_totals,
    lines_to_dataframe,
)

st.title("BambooHR → Journal Entries")
st.caption(
    "Build QBO intercompany journal entries from a BambooHR payroll export — "
    "allocating wages, taxes, benefits, and 401k across entities and locations."
)


def _load_default(name: str) -> dict:
    with (DEFAULT_CONFIG_DIR / name).open(encoding="utf-8") as f:
        return json.load(f)


# --- Config (display + override edits) ---
with st.sidebar:
    st.header("Config")
    st.caption("Bundled config is loaded by default. Upload a JSON file to override, or edit below.")
    rules_up = st.file_uploader("rules.json override", type=["json"], key="rules_json")
    loc_up = st.file_uploader("locations.json override", type=["json"], key="loc_json")
    acct_up = st.file_uploader("accounts.json override", type=["json"], key="acct_json")

rules_raw = json.load(rules_up) if rules_up else _load_default("rules.json")
locations_raw = json.load(loc_up) if loc_up else _load_default("locations.json")
accounts_raw = json.load(acct_up) if acct_up else _load_default("accounts.json")

with st.expander("Review / edit config", expanded=False):
    st.markdown("**Rules**")
    rules_df = st.data_editor(
        pd.DataFrame(
            [{"Rule": k, "Value": v} for k, v in rules_raw.get("rules", {}).items()]
        ),
        hide_index=True,
        width="stretch",
        key="rules_editor",
    )
    st.markdown("**Locations**")
    loc_df = st.data_editor(
        pd.DataFrame(locations_raw.get("locations", [])),
        hide_index=True,
        width="stretch",
        num_rows="dynamic",
        key="loc_editor",
    )
    st.markdown("**Accounts**")
    acct_df = st.data_editor(
        pd.DataFrame(accounts_raw.get("accounts", [])),
        hide_index=True,
        width="stretch",
        num_rows="dynamic",
        key="acct_editor",
    )

# Fold any edits back into the raw dicts
rules_raw = {
    "rules": {str(r["Rule"]): str(r["Value"]) for _, r in rules_df.iterrows() if str(r["Rule"]).strip()},
    "_notes": rules_raw.get("_notes", {}),
}
locations_raw = {"locations": loc_df.fillna("").to_dict(orient="records")}
accounts_raw = {"accounts": acct_df.fillna("").to_dict(orient="records")}

try:
    config = build_config(rules_raw, locations_raw, accounts_raw)
except Exception as exc:  # noqa: BLE001
    st.error(f"Config error: {exc}")
    st.stop()

# --- Export options ---
nest_parent = config.rule("Export_NestParent").strip() or "Payroll Expenses"
nest_on = st.toggle(
    f"Nest payroll expense accounts under “{nest_parent}”",
    value=config.rule_bool("Export_NestUnderParent", False),
    help=(
        f"On: 60xx accounts export as sub-accounts, e.g. “{nest_parent}:Wages”. Use this while "
        "they sit under that parent in QuickBooks. Off: they export as top-level accounts, "
        "e.g. “6010 Wages”. The default comes from the Export_NestUnderParent rule."
    ),
)
config.rules["Export_NestUnderParent"] = str(nest_on)

# --- Input ---
st.subheader("BambooHR export")
export_file = st.file_uploader(
    "BambooHR payroll CSV (one row per employee per pay date)",
    type=["csv"],
    key="bamboo_export",
)
if not export_file:
    st.info("Upload the BambooHR intercompany export CSV to build journal entries.")
    st.stop()

try:
    df = read_bamboo_export(export_file)
    adapter_issues: list = []
    facts, period = build_employee_facts(df, adapter_issues)
    result = build_journal(facts, config, period, optional_keys=OPTIONAL_KEYS)
except Exception as exc:  # noqa: BLE001
    st.error(str(exc))
    st.stop()

# Adapter-level issues (e.g. unreconciled net) + engine issues (balance, unmapped keys)
all_issues = adapter_issues + result.issues
severity_order = {"ERROR": 0, "WARNING": 1, "INFO": 2}
all_issues.sort(key=lambda i: severity_order.get(i.severity, 3))
issues_df = pd.DataFrame(
    [{"Severity": i.severity, "Source": i.source, "Key": i.key, "Message": i.message} for i in all_issues],
    columns=["Severity", "Source", "Key", "Message"],
)
error_count = int((issues_df["Severity"] == "ERROR").sum()) if not issues_df.empty else 0
warning_count = int((issues_df["Severity"] == "WARNING").sum()) if not issues_df.empty else 0

lines_df = lines_to_dataframe(result.lines, config)
journals = build_entity_journals(result.lines, config, period)

m = st.columns(5)
m[0].metric("Period", period)
m[1].metric("Employees", len(facts))
m[2].metric("Journals", len(journals))
m[3].metric("Errors", error_count)
m[4].metric("Warnings", warning_count)

if error_count:
    st.error("Resolve validation errors before importing into QBO.")
else:
    st.success("All journals balance. Review warnings, then import into QBO.")


def _show_totals(jdf: pd.DataFrame) -> None:
    debit, credit = journal_totals(jdf)
    diff = round(debit - credit, 2)
    t = st.columns(3)
    t[0].metric("Total debits", f"${debit:,.2f}")
    t[1].metric("Total credits", f"${credit:,.2f}")
    t[2].metric("Difference", f"${diff:,.2f}" if diff else "Balanced")


tabs = st.tabs(["Validation", "Journal Lines"] + list(journals.keys()))
with tabs[0]:
    st.dataframe(issues_df, width="stretch", hide_index=True)
with tabs[1]:
    _show_totals(lines_df)
    st.dataframe(lines_df, width="stretch", hide_index=True)
for tab, (name, jdf) in zip(tabs[2:], journals.items()):
    with tab:
        _show_totals(jdf)
        st.dataframe(jdf, width="stretch", hide_index=True)

# --- Downloads ---
timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
zip_buffer = BytesIO()
with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
    for name, jdf in journals.items():
        zf.writestr(f"{name}.csv", jdf.to_csv(index=False))

review = build_review_workbook(df, lines_df, journals, issues_df)

cols = st.columns(2)
cols[0].download_button(
    "Download all JE CSVs (zip)",
    zip_buffer.getvalue(),
    file_name=f"qbo-journals_{period}_{timestamp}.zip",
    mime="application/zip",
)
cols[1].download_button(
    "Download review workbook (xlsx)",
    review,
    file_name=f"journal-review_{period}_{timestamp}.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)
