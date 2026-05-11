from __future__ import annotations

from datetime import datetime

import streamlit as st

from payroll_converter.transformer import (
    convert_square_to_bamboo,
    read_csv_upload,
)


APP_VERSION = "0.1.0"


st.set_page_config(page_title="Payroll Converter", layout="wide")

st.title("Payroll Converter")
st.caption(f"Version {APP_VERSION}")

with st.sidebar:
    st.header("Settings")
    overtime_multiplier = st.number_input(
        "Overtime multiplier",
        min_value=1.0,
        max_value=3.0,
        value=1.5,
        step=0.05,
    )
    aggregate_cash_tips = st.checkbox("Aggregate declared cash tips by employee", True)

    st.header("Optional Bamboo templates")
    hours_template_file = st.file_uploader(
        "Bamboo hours template CSV",
        type=["csv"],
        key="hours_template",
    )
    extra_pay_template_file = st.file_uploader(
        "Bamboo one-time extra pay template CSV",
        type=["csv"],
        key="extra_pay_template",
    )

st.subheader("Square exports")
hours_file = st.file_uploader(
    "Square hours export CSV",
    type=["csv"],
    key="hours_export",
)
tips_file = st.file_uploader(
    "Square team sales tips export CSV",
    type=["csv"],
    key="tips_export",
)

if not hours_file or not tips_file:
    st.info("Upload the Square hours export and Square team sales tips export to begin.")
    st.stop()

try:
    hours_df = read_csv_upload(hours_file)
    tips_df = read_csv_upload(tips_file)
    hours_template_df = (
        read_csv_upload(hours_template_file) if hours_template_file else None
    )
    extra_pay_template_df = (
        read_csv_upload(extra_pay_template_file) if extra_pay_template_file else None
    )

    result = convert_square_to_bamboo(
        hours_df,
        tips_df,
        hours_template_df=hours_template_df,
        extra_pay_template_df=extra_pay_template_df,
        overtime_multiplier=overtime_multiplier,
        aggregate_declared_cash_tips=aggregate_cash_tips,
    )
except Exception as exc:
    st.error(str(exc))
    st.stop()

error_count = (
    int((result.validation_report["severity"] == "ERROR").sum())
    if not result.validation_report.empty
    else 0
)
warning_count = (
    int((result.validation_report["severity"] == "WARNING").sum())
    if not result.validation_report.empty
    else 0
)

metric_cols = st.columns(4)
metric_cols[0].metric("Bamboo hours rows", len(result.bamboo_hours))
metric_cols[1].metric("Extra pay rows", len(result.bamboo_extra_pay))
metric_cols[2].metric("Errors", error_count)
metric_cols[3].metric("Warnings", warning_count)

if error_count:
    st.error("Resolve validation errors before importing these files into BambooHR.")
else:
    st.success("Conversion completed with no validation errors.")

tab_validation, tab_hours, tab_extra = st.tabs(
    ["Validation", "Bamboo Hours", "Bamboo Extra Pay"]
)

with tab_validation:
    st.dataframe(result.validation_report, width="stretch", hide_index=True)

with tab_hours:
    st.dataframe(result.bamboo_hours, width="stretch", hide_index=True)

with tab_extra:
    st.dataframe(result.bamboo_extra_pay, width="stretch", hide_index=True)

timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
download_cols = st.columns(4)

download_cols[0].download_button(
    "Download hours CSV",
    result.bamboo_hours.to_csv(index=False).encode("utf-8-sig"),
    file_name=f"bamboo-hours-import_{timestamp}.csv",
    mime="text/csv",
)
download_cols[1].download_button(
    "Download extra pay CSV",
    result.bamboo_extra_pay.to_csv(index=False).encode("utf-8-sig"),
    file_name=f"bamboo-extra-pay-import_{timestamp}.csv",
    mime="text/csv",
)
download_cols[2].download_button(
    "Download validation CSV",
    result.validation_report.to_csv(index=False).encode("utf-8-sig"),
    file_name=f"validation-report_{timestamp}.csv",
    mime="text/csv",
)
download_cols[3].download_button(
    "Download review XLSX",
    result.review_workbook,
    file_name=f"payroll-review_{timestamp}.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)
