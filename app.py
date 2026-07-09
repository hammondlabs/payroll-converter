from __future__ import annotations

import streamlit as st

APP_VERSION = "0.2.0"

st.set_page_config(page_title="Payroll Tools", layout="wide")

square_to_bamboo = st.Page(
    "views/square_to_bamboo.py",
    title="Square → BambooHR",
    icon=":material/schedule:",
    default=True,
)
journal_entries = st.Page(
    "views/journal_entries.py",
    title="BambooHR → Journal Entries",
    icon=":material/account_balance:",
)

with st.sidebar:
    st.title("Payroll Tools")
    st.caption(f"Version {APP_VERSION}")

st.navigation([square_to_bamboo, journal_entries]).run()
