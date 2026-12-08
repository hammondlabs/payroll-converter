from __future__ import annotations

from pathlib import Path
import re

import pandas as pd
import pytest

from payroll_converter.journal import OPTIONAL_KEYS, build_journal, load_config
from payroll_converter.journal.bamboo_adapter import build_employee_facts, read_bamboo_export
from payroll_converter.journal.engine import EmployeeFact, ValidationIssue
from payroll_converter.journal.export import build_entity_journals, lines_to_dataframe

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


# Target chart of accounts (chart-of-accounts/docs/payroll-phasing.md §1b). Non-payroll
# accounts the payroll JE legitimately touches are listed separately; anything outside both
# sets means a rule still points at a legacy account name.
TARGET_ACCOUNTS = {
    "6010 Wages",
    "6020 Employer Payroll Taxes",
    "6030 401(k) Employer Contribution",
    "6040 Employee Benefits",
    "2210 Bamboo Payroll Clearing",
    "2215 Payroll Suspense",
    "2220 401(k) Payable",
    "2230 401(k) Loan Payable",
    "2240 Health Insurance Payable",
    "2250 Colonial Life Payable",
    "2260 HSA Payable",
    "2270 Credit Card Tips",
    "2280 Garnishments Payable",
}
NON_PAYROLL_ACCOUNTS = {
    "2910 Due To Wren House Brewing Co.",
    "1910 Due From Sudhalle, LLC",
    "1920 Due From Paradise Wren, LLC",
    "Independent Contractors",
    "Ask My Accountant",
}
# Accounts that are group-wide on WHBC only — the subs are funded by WHBC's single bank
# account and post none of these (payroll-phasing.md §1b).
WHBC_ONLY_ACCOUNTS = {
    "2210 Bamboo Payroll Clearing",
    "2215 Payroll Suspense",
    "2220 401(k) Payable",
    "2230 401(k) Loan Payable",
    "2240 Health Insurance Payable",
    "2250 Colonial Life Payable",
    "2260 HSA Payable",
    "2280 Garnishments Payable",
}


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample BambooHR export not present")
def test_journal_posts_only_to_target_accounts():
    df = read_bamboo_export(SAMPLE)
    facts, period = build_employee_facts(df, [])
    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)

    # {Employee} sub-accounts (2230, Due from ...) compare on their parent
    used = {l.account.split(":")[0] for l in result.lines}
    assert used <= TARGET_ACCOUNTS | NON_PAYROLL_ACCOUNTS, sorted(
        used - TARGET_ACCOUNTS - NON_PAYROLL_ACCOUNTS
    )


@pytest.mark.skipif(not SAMPLE.exists(), reason="sample BambooHR export not present")
def test_clearing_absorbs_net_pay_and_all_taxes():
    """2210 is what the Bamboo ACH draws against, so it must equal net pay plus every
    EE and ER tax across all entities — that identity is what drives it to zero."""
    df = read_bamboo_export(SAMPLE)
    facts, period = build_employee_facts(df, [])
    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)

    clearing = round(
        sum(
            l.credit - l.debit
            for l in result.lines
            if l.account == "2210 Bamboo Payroll Clearing"
        ),
        2,
    )
    expected = round(
        sum(f.values["Net Pay"] + f.values["Total EE+ER Taxes"] for f in facts), 2
    )
    assert abs(clearing - expected) < 0.01


def _sub_only_journal():
    """One Sudhalle employee, nobody at WHBC. Figures reconcile: gross 1000 + tips 200
    less EE tax 130 / EE health 100 / EE 401k 70 = net 900."""
    facts = [
        EmployeeFact(
            employee_id="900",
            location_name="Sudhalle",
            department="Taprooms",
            values={
                "Total Wages": 1000.0,
                "Paycheck Tips": 200.0,
                "Net Pay": 900.0,
                "Total EE+ER Taxes": 192.0,
                "Net Pay + Total Taxes": 1092.0,
                "ER Social Security": 62.0,
                "Health ER": 150.0,
                "Health EE+ER": 250.0,
                "401k ER": 50.0,
                "401k EE+ER": 120.0,
            },
        )
    ]
    return build_journal(facts, load_config(), "2026-06-30", optional_keys=OPTIONAL_KEYS)


def test_subs_post_no_clearing_or_deduction_payable():
    """WHBC's single bank account funds the whole group, so 2210 and every deduction
    payable are group-wide on WHBC — the subs post neither (payroll-phasing.md §1b)."""
    result = _sub_only_journal()
    sub_accounts = {
        l.account.split(":")[0] for l in result.lines if l.entity != "WHBC"
    }
    assert not (sub_accounts & WHBC_ONLY_ACCOUNTS), sorted(
        sub_accounts & WHBC_ONLY_ACCOUNTS
    )
    assert sub_accounts == {
        "6010 Wages",
        "6020 Employer Payroll Taxes",
        "6030 401(k) Employer Contribution",
        "6040 Employee Benefits",
        "2270 Credit Card Tips",
        "2910 Due To Wren House Brewing Co.",
    }


def test_whbc_books_no_sub_wage_expense():
    """WHBC's side of a sub payroll run is a Due From asset, not a P&L line — otherwise
    group wages double-count and the sub's performance is understated."""
    result = _sub_only_journal()
    whbc_expense = [
        l for l in result.lines if l.entity == "WHBC" and l.account.startswith("6")
    ]
    assert not whbc_expense, [l.account for l in whbc_expense]


def test_due_from_and_due_to_mirror_exactly():
    result = _sub_only_journal()
    due_to = round(
        sum(
            l.credit - l.debit
            for l in result.lines
            if l.account.startswith("2910 Due To")
        ),
        2,
    )
    due_from = round(
        sum(
            l.debit - l.credit
            for l in result.lines
            if l.account.startswith("1910 Due From")
        ),
        2,
    )
    assert due_to == due_from == 1462.0


def test_sub_account_export_strings_drop_parent_number():
    """QBO matches a sub-account by its numberless name path (Parent:Child), while a
    top-level account matches as 'Number Name'. The import string must honor that or QBO
    can't find the sub-account on JE import — the whole point of this export step."""
    accounts = set(lines_to_dataframe(_sub_only_journal().lines)["Account"])
    # sub-accounts: colon path kept, every segment's leading number stripped
    assert "Due To Wren House Brewing Co.:Payroll Advances" in accounts
    assert "Due From Sudhalle, LLC:Payroll Advances" in accounts
    assert not any(":" in a and re.match(r"^\d", a) for a in accounts)
    # top-level accounts keep their number
    assert "6010 Wages" in accounts


def test_401k_loan_account_abbreviates_first_name():
    """QBO's 401(k) loan sub-accounts are named '<First Initial>. <Last>', so the loan
    posting must target that name and not the full first name."""
    facts = [
        EmployeeFact(
            employee_id="7",
            location_name="Phoenix",
            department="Taprooms",
            values={"Total Wages": 1000.0, "Net Pay": 950.0, "401k Loan EE": 50.0},
            name="Jordan Fisher",
        )
    ]
    result = build_journal(facts, load_config(), "2026-06-30", optional_keys=OPTIONAL_KEYS)
    accounts = set(lines_to_dataframe(result.lines)["Account"])
    assert "401(k) Loan Payable:J. Fisher" in accounts
    assert not any("Jordan" in a for a in accounts)


def test_er_health_debits_benefits_and_credits_health_payable():
    """WHBC posts the ER premium to 6040 and the whole EE+ER premium to 2240, so the
    carrier ACH clears 2240 to zero."""
    facts = [
        EmployeeFact(
            employee_id="1",
            location_name="Phoenix",
            department="Taprooms",
            values={
                "Total Wages": 1000.0,
                "Net Pay": 900.0,
                "Health EE": 100.0,
                "Health ER": 300.0,
                "Health EE+ER": 400.0,
            },
        )
    ]
    result = build_journal(facts, load_config(), "2026-06-30", optional_keys=OPTIONAL_KEYS)
    by_account = {l.account: l for l in result.lines}

    assert by_account["6040 Employee Benefits"].debit == 300.0
    assert by_account["2240 Health Insurance Payable"].credit == 400.0
    d = round(sum(l.debit for l in result.lines), 2)
    c = round(sum(l.credit for l in result.lines), 2)
    assert abs(d - c) < 0.01


def test_suspense_not_emitted_when_net_pay_reconciles():
    """2215 is a manual-corrections account: a run whose net-pay identity holds must
    not touch it."""
    df = pd.DataFrame(
        {
            "Pay Date": ["2026-06-12"],
            "BHR Employee Id": ["1"],
            "Location Name": ["Phoenix"],
            "Department Name": ["Taprooms"],
            "Total Gross Wage": ["1000"],
            "Total Taxable Wages": ["1000"],
            "Total Employee Tax": ["200"],
            "Total Direct Deposit Net": ["800"],
        }
    )
    facts, period = build_employee_facts(df, [])
    assert facts[0].values["Unreconciled Net"] == 0.0

    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)
    assert not [l for l in result.lines if l.account == "2215 Payroll Suspense"]


def test_all_er_taxes_collapse_into_one_expense_account():
    facts = [
        EmployeeFact(
            employee_id="1",
            location_name="Phoenix",
            department="Taprooms",
            values={
                "Total Wages": 1000.0,
                "Net Pay": 1000.0,
                "ER Social Security": 62.0,
                "ER Medicare": 14.5,
                "ER FUTA": 6.0,
                "ER AZ SUTA": 20.0,
                "ER OR UI": 10.0,
                "Total EE+ER Taxes": 112.5,
            },
        )
    ]
    result = build_journal(facts, load_config(), "2026-06-30", optional_keys=OPTIONAL_KEYS)
    tax_lines = [l for l in result.lines if l.account == "6020 Employer Payroll Taxes"]
    assert len(tax_lines) == 5
    assert round(sum(l.debit for l in tax_lines), 2) == 112.5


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


def test_non_taxable_wages_split_into_contractor_and_reimbursement():
    """Non-taxable wages are split: reimbursement (own column) -> Ask My Accountant,
    the remainder -> Independent Contractors as contractor pay. Base wages come from
    taxable wages only, and the journal balances."""
    df = pd.DataFrame(
        {
            "Pay Date": ["2026-06-12"],
            "BHR Employee Id": ["258"],
            "Location Name": ["Phoenix"],
            "Department Name": ["Wholesale"],
            "Total Gross Wage": ["105"],
            "Total Taxable Wages": ["0"],
            "Total Non-Taxable Wages": ["105"],
            "Wages-Reimbursement - Non Taxable": ["15"],
            "Total Direct Deposit Net": ["105"],
        }
    )
    facts, period = build_employee_facts(df, [])
    values = facts[0].values
    assert values["Contractor Pay"] == 90.0
    assert values["Reimbursement"] == 15.0
    assert values["Total Wages"] == 0.0

    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)
    by_account = {(l.account): l for l in result.lines}
    assert by_account["Independent Contractors"].debit == 90.0
    assert by_account["Ask My Accountant"].debit == 15.0
    assert "258" in by_account["Ask My Accountant"].description
    d = round(sum(l.debit for l in result.lines), 2)
    c = round(sum(l.credit for l in result.lines), 2)
    assert abs(d - c) < 0.01


def test_memo_uses_employee_name_when_present():
    df = pd.DataFrame(
        {
            "Pay Date": ["2026-06-12"],
            "BHR Employee Id": ["258"],
            "First Name": ["Jamie"],
            "Last Name": ["Lee"],
            "Location Name": ["Phoenix"],
            "Department Name": ["Wholesale"],
            "Total Gross Wage": ["90"],
            "Total Taxable Wages": ["0"],
            "Total Non-Taxable Wages": ["90"],
            "Total Direct Deposit Net": ["90"],
        }
    )
    facts, period = build_employee_facts(df, [])
    assert facts[0].name == "Jamie Lee"
    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)
    contractor = next(l for l in result.lines if l.account == "Independent Contractors")
    assert contractor.description == "Contractor Pay (Jamie Lee)"


def test_sub_contractor_hits_sub_expense_and_intercompany():
    """A contractor at a sub location books the expense on the sub's own
    Independent Contractors account and flows through Due-to / Due-from."""
    facts = [
        EmployeeFact(
            employee_id="900",
            location_name="Sudhalle",
            department="Taprooms",
            values={"Contractor Pay": 100.0, "Net Pay": 100.0, "Net Pay + Total Taxes": 100.0},
        )
    ]
    result = build_journal(facts, load_config(), "2026-06-30", optional_keys=OPTIONAL_KEYS)

    sub_expense = [
        l for l in result.lines
        if l.entity == "Sudhalle" and l.account == "Independent Contractors"
    ]
    assert sub_expense and sub_expense[0].debit == 100.0
    assert any(
        l.entity == "Sudhalle" and l.account.startswith("2910 Due To Wren House")
        for l in result.lines
    )
    assert any(
        l.entity == "WHBC" and l.account.startswith("1910 Due From Sudhalle")
        for l in result.lines
    )
    for ent in {l.entity for l in result.lines}:
        d = round(sum(l.debit for l in result.lines if l.entity == ent), 2)
        c = round(sum(l.credit for l in result.lines if l.entity == ent), 2)
        assert abs(d - c) < 0.01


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


def _single_employee_df(ded: dict[str, list[str]], gross="1000", ee_tax="200", net="800"):
    base = {
        "Pay Date": ["2026-06-12"],
        "BHR Employee Id": ["1"],
        "Location Name": ["Sudhalle"],
        "Department Name": ["Taprooms"],
        "Total Gross Wage": [gross],
        "Total Taxable Wages": [gross],
        "Total Employee Tax": [ee_tax],
        "Total Direct Deposit Net": [net],
    }
    base.update(ded)
    return pd.DataFrame(base)


def test_health_catchup_and_emi_plans_map_to_health_group():
    """The catch-up type payroll admin creates for an under-withheld premium, and the EMI
    Health plans, must land in the Health group so they clear 2240 like any other premium."""
    df = _single_employee_df(
        {
            "Ded-Missed deductions for health insurance-EE-Uncollected": ["200.00"],
            "Ded-EMI Health (5000) HSA-EE-Uncollected": ["50.00"],
            "Ded-EMI Health 7500-EE-Uncollected": ["25.00"],
            "Ded-Medical-EE-Uncollected": ["88.00"],
        },
        gross="1363.00",
        ee_tax="200",
        net="800",
    )
    issues: list[ValidationIssue] = []
    facts, _ = build_employee_facts(df, issues)

    assert facts[0].values["Health EE"] == 363.0
    # HSA group is the Health Equity contribution, not the HSA-qualified plan premium
    assert facts[0].values["HSA EE"] == 0.0
    assert facts[0].values["Unreconciled Net"] == 0.0
    assert not [i for i in issues if "matches no benefit group" in i.message]


def test_unmapped_ee_deduction_column_is_named_not_silently_dropped():
    """A new BambooHR deduction type used to surface only as an unexplained balance
    error; it must now be reported by column name and amount."""
    df = _single_employee_df(
        {"Ded-Unrecognised new deduction type-EE-Uncollected": ["150.00"]},
        gross="1150.00",
        ee_tax="200",
        net="800",
    )
    issues: list[ValidationIssue] = []
    facts, period = build_employee_facts(df, issues)

    unmapped = [i for i in issues if "matches no benefit group" in i.message]
    assert len(unmapped) == 1
    assert "Ded-Unrecognised new deduction type-EE-Uncollected" in unmapped[0].message
    assert "150.00" in unmapped[0].message
    assert "out of balance" in unmapped[0].message
    # the money is still accounted for by the net-pay identity, so it is not double-counted
    assert facts[0].values["Unreconciled Net"] == 0.0

    # and the JE really is out of balance by that amount, which the warning now explains
    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)
    d = round(sum(l.debit for l in result.lines), 2)
    c = round(sum(l.credit for l in result.lines), 2)
    assert round(d - c, 2) == 150.0


def test_unmapped_er_deduction_column_warns_without_claiming_imbalance():
    df = _single_employee_df({"Ded-Unrecognised new deduction type-ER-Uncollected": ["75.00"]})
    issues: list[ValidationIssue] = []
    build_employee_facts(df, issues)

    unmapped = [i for i in issues if "matches no benefit group" in i.message]
    assert len(unmapped) == 1
    assert "understated" in unmapped[0].message
    assert "out of balance" not in unmapped[0].message


def test_mapped_deduction_columns_produce_no_unmapped_warning():
    df = _single_employee_df(
        {
            "Ded-Guardian Dental 2027-EE-Uncollected": ["7.43"],
            "Ded-Guideline 401(k) Loan-EE-Uncollected": ["50.00"],
            "Ded-Health Equity HSA-EE-Uncollected": ["100.00"],
            "Ded-Accrue Roth 401(k)-ER-Uncollected": ["30.00"],
        },
        gross="1157.43",
        ee_tax="200",
        net="800",
    )
    issues: list[ValidationIssue] = []
    facts, _ = build_employee_facts(df, issues)

    assert not [i for i in issues if "matches no benefit group" in i.message]
    assert facts[0].values["Health EE"] == 7.43
    assert facts[0].values["401k Loan EE"] == 50.0
    assert facts[0].values["HSA EE"] == 100.0


def test_zero_valued_unmapped_column_does_not_warn():
    """The 2027 plan columns ship empty until the plans go live; an empty column is not
    yet a problem and must not produce noise."""
    df = _single_employee_df({"Ded-Unrecognised new deduction type-EE-Uncollected": [".00"]})
    issues: list[ValidationIssue] = []
    build_employee_facts(df, issues)

    assert not [i for i in issues if "matches no benefit group" in i.message]


def test_ramp_personal_spend_credits_ask_my_accountant_at_the_employees_entity():
    """Personal spend on a company Ramp card is recovered by withholding, but the original
    charge still needs coding to a real expense, so the credit parks in the holding account
    at the entity that will do the reclass -- not in a payroll liability at the payer."""
    df = _single_employee_df(
        {"Ded-Personal spend on ramp card-EE-Uncollected": ["150.00"]},
        gross="1150.00",
        ee_tax="200",
        net="800",
    )
    issues: list[ValidationIssue] = []
    facts, period = build_employee_facts(df, issues)

    assert facts[0].values["Ramp Personal Spend EE"] == 150.0
    assert facts[0].values["Unreconciled Net"] == 0.0
    assert not [i for i in issues if "matches no benefit group" in i.message]

    result = build_journal(facts, load_config(), period, optional_keys=OPTIONAL_KEYS)
    ama = [l for l in result.lines if l.account == "Ask My Accountant"]
    assert len(ama) == 1
    # Sudhalle employee -> holding entry stays on Sudhalle, no intercompany leg
    assert ama[0].entity == "Sudhalle"
    assert ama[0].credit == 150.0 and ama[0].debit == 0.0
    assert "Ramp" in ama[0].description

    d = round(sum(l.debit for l in result.lines), 2)
    c = round(sum(l.credit for l in result.lines), 2)
    assert abs(d - c) < 0.01


def test_ramp_personal_spend_is_not_rolled_into_a_benefit_group():
    """It is not a benefit: it must not inflate Health/HSA or the 401k loan account."""
    df = _single_employee_df(
        {
            "Ded-Personal spend on ramp card-EE-Uncollected": ["150.00"],
            "Ded-Medical-EE-Uncollected": ["88.00"],
            "Ded-Guideline 401(k) Loan-EE-Uncollected": ["50.00"],
        },
        gross="1288.00",
        ee_tax="200",
        net="800",
    )
    facts, _ = build_employee_facts(df, [])

    assert facts[0].values["Ramp Personal Spend EE"] == 150.0
    assert facts[0].values["Health EE"] == 88.0
    assert facts[0].values["401k Loan EE"] == 50.0
    assert facts[0].values["HSA EE"] == 0.0
