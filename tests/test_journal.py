from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from payroll_converter.journal import OPTIONAL_KEYS, build_journal, load_config
from payroll_converter.journal.bamboo_adapter import build_employee_facts, read_bamboo_export
from payroll_converter.journal.engine import EmployeeFact, ValidationIssue
from payroll_converter.journal.export import build_entity_journals

SAMPLE = (
    Path(__file__).resolve().parents[1]
    / "apps-script-journal-creator"
    / "Export for Intercompany Journal Creator_(Wren House Brewing)–table.csv"
)


def _num(v):
    s = str(v).replace(",", "").strip()
    return float(s) if s not in ("", "-") else 0.0


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample BambooHR export not present")
def test_june_export_balances_overall_and_per_entity():
    df = read_bamboo_export(SAMPLE)
    issues: list[ValidationIssue] = []
    facts, period = build_employee_facts(df, issues)
    config = load_config()

    result = build_journal(facts, config, period, optional_keys=OPTIONAL_KEYS)

    balance_errors = [i for i in result.issues if i.source == "balance"]
    assert not balance_errors, [i.message for i in balance_errors]

    total_debit = round(sum(l.debit for l in result.lines), 2)
    total_credit = round(sum(l.credit for l in result.lines), 2)
    assert abs(total_debit - total_credit) < 0.01


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample BambooHR export not present")
def test_expected_variant_keys_do_not_warn():
    """Only genuinely-actionable warnings survive; the EE/ER/EE+ER variant and
    intercompany calc keys must not produce 'No account rule' noise."""
    df = read_bamboo_export(SAMPLE)
    facts, period = build_employee_facts(df, [])
    config = load_config()
    result = build_journal(facts, config, period, optional_keys=OPTIONAL_KEYS)

    warnings = [i for i in result.issues if i.severity == "WARNING"]
    assert all("No account rule" not in w.message for w in warnings), [
        w.message for w in warnings
    ]


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample BambooHR export not present")
def test_each_exported_journal_balances():
    df = read_bamboo_export(SAMPLE)
    facts, period = build_employee_facts(df, [])
    config = load_config()
    result = build_journal(facts, config, period, optional_keys=OPTIONAL_KEYS)
    journals = build_entity_journals(result.lines, config, period)

    assert journals, "expected at least one entity journal"
    for name, jdf in journals.items():
        d = round(sum(_num(v) for v in jdf["Debit"]), 2)
        c = round(sum(_num(v) for v in jdf["Credit"]), 2)
        assert abs(d - c) < 0.01, f"{name} unbalanced: debit {d} credit {c}"


def test_period_is_month_end_from_pay_dates():
    df = pd.DataFrame(
        {
            "Pay Date": ["2026-06-12", "2026-06-26"],
            "BHR Employee Id": ["1", "1"],
            "Location Name": ["Phoenix", "Phoenix"],
            "Department Name": ["Taprooms", "Taprooms"],
            "Total Gross Wage": ["1000", "1000"],
        }
    )
    _, period = build_employee_facts(df, [])
    assert period == "2026-06-30"


def test_paying_entity_wages_have_no_intercompany():
    facts = [
        EmployeeFact(
            employee_id="1",
            location_name="Phoenix",
            department="Taprooms",
            values={"Total Wages": 1000.0, "Net Pay": 800.0, "Total EE+ER Taxes": 200.0},
        )
    ]
    config = load_config()
    result = build_journal(facts, config, "2026-06-30")
    entities = {l.entity for l in result.lines}
    assert entities == {"WHBC"}
    d = round(sum(l.debit for l in result.lines), 2)
    c = round(sum(l.credit for l in result.lines), 2)
    assert abs(d - c) < 0.01
