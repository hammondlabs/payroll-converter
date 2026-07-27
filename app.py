from __future__ import annotations

from pathlib import Path

import streamlit as st

APP_VERSION = "0.2.3"

# Absolute paths so the pages resolve both in dev and inside the PyInstaller
# one-file bundle (which extracts to a temp dir at runtime).
VIEWS = Path(__file__).resolve().parent / "views"

st.set_page_config(page_title="Payroll Tools", layout="wide")

square_to_bamboo = st.Page(
    VIEWS / "square_to_bamboo.py",
    title="Square → BambooHR",
    icon=":material/schedule:",
    default=True,
)
journal_entries = st.Page(
    VIEWS / "journal_entries.py",
    title="BambooHR → Journal Entries",
    icon=":material/account_balance:",
)

with st.sidebar:
    st.title("Payroll Tools")
    st.caption(f"Version {APP_VERSION}")

st.navigation([square_to_bamboo, journal_entries]).run()
