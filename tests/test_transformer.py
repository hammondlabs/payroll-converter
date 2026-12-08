from __future__ import annotations

import pandas as pd

from payroll_converter.transformer import (
    PAY_TYPE_CARD_TIPS,
    PAY_TYPE_DECLARED_CASH_TIPS,
    convert_square_to_bamboo,
)


def test_splits_regular_and_overtime_and_builds_extra_pay():
    hours_df = pd.DataFrame(
        [
            {
                "Employee number": "101",
                "First name": "Alex",
                "Last name": "Rivera",
                "Job title": "Beertender",
                "Clockout date": "2026-05-01",
                "Regular hours": "8",
                "Overtime hours": "2",
                "Hourly wage": "20.00",
                "Declared cash tips": "12.50",
            },
            {
                "Employee number": "",
                "First name": "Total",
                "Last name": "",
                "Job title": "",
                "Clockout date": "",
                "Regular hours": "8",
                "Overtime hours": "2",
                "Hourly wage": "",
                "Declared cash tips": "12.50",
            },
        ]
    )
    tips_df = pd.DataFrame(
        [
            {"Name": "Alex Rivera", "Tips": "42.25"},
            {"Name": "Total", "Tips": "42.25"},
        ]
    )

    result = convert_square_to_bamboo(hours_df, tips_df)

    assert len(result.bamboo_hours) == 2
    assert result.bamboo_hours.loc[0, "Rate Type (REG, OT, or DT)"] == "REG"
    assert result.bamboo_hours.loc[0, "Pay Rate"] == 20.00
    assert result.bamboo_hours.loc[1, "Rate Type (REG, OT, or DT)"] == "OT"
    assert result.bamboo_hours.loc[1, "Pay Rate"] == 30.00
    assert result.bamboo_hours.loc[1, "Hours Worked"] == 2
    assert result.bamboo_hours.loc[1, "Qualified OT Hours"] == 2
    assert result.bamboo_hours.loc[0, "Qualified OT Hours"] == ""

    assert len(result.bamboo_extra_pay) == 2
    assert result.bamboo_extra_pay.loc[0, "Employee Number"] == "101"
    assert result.bamboo_extra_pay.loc[0, "Amount"] == 42.25
    assert result.bamboo_extra_pay.loc[0, "Pay Type"] == PAY_TYPE_CARD_TIPS
    assert result.bamboo_extra_pay.loc[1, "Amount"] == 12.50
    assert result.bamboo_extra_pay.loc[1, "Pay Type"] == PAY_TYPE_DECLARED_CASH_TIPS
    assert not result.has_errors


def test_untracked_employees_with_non_zero_tips_is_error():
    hours_df = pd.DataFrame(
        [
            {
                "Employee number": "101",
                "First name": "Alex",
                "Last name": "Rivera",
                "Job title": "Beertender",
                "Clockout date": "2026-05-01",
                "Regular hours": "8",
                "Overtime hours": "0",
                "Hourly wage": "20.00",
                "Declared cash tips": "0",
            }
        ]
    )
    tips_df = pd.DataFrame(
        [
            {"Name": "Untracked Employees", "Tips": "10"},
        ]
    )

    result = convert_square_to_bamboo(hours_df, tips_df)

    assert result.has_errors
    assert "Untracked Employees" in result.validation_report.loc[0, "message"]


def test_missing_tips_employee_number_match_is_error():
    hours_df = pd.DataFrame(
        [
            {
                "Employee number": "101",
                "First name": "Alex",
                "Last name": "Rivera",
                "Job title": "Beertender",
                "Clockout date": "2026-05-01",
                "Regular hours": "8",
                "Overtime hours": "0",
                "Hourly wage": "20.00",
                "Declared cash tips": "0",
            }
        ]
    )
    tips_df = pd.DataFrame(
        [
            {"Name": "Jamie Lee", "Tips": "25.00"},
        ]
    )

    result = convert_square_to_bamboo(hours_df, tips_df)

    assert result.has_errors
    assert result.bamboo_extra_pay.loc[0, "Employee Number"] == ""


def test_uploaded_template_headers_are_preserved():
    hours_df = pd.DataFrame(
        [
            {
                "Employee number": "101",
                "First name": "Alex",
                "Last name": "Rivera",
                "Job title": "Beertender",
                "Clockout date": "2026-05-01",
                "Regular hours": "8",
                "Overtime hours": "0",
                "Hourly wage": "20.00",
                "Declared cash tips": "0",
            }
        ]
    )
    tips_df = pd.DataFrame([{"Name": "Alex Rivera", "Tips": "0"}])
    template_df = pd.DataFrame(columns=["Employee #", "Hours Worked", "Unused Column"])

    result = convert_square_to_bamboo(
        hours_df, tips_df, hours_template_df=template_df
    )

    assert list(result.bamboo_hours.columns) == [
        "Employee #",
        "Hours Worked",
        "Unused Column",
    ]
    assert result.bamboo_hours.loc[0, "Unused Column"] == ""


def test_pay_type_names_match_current_bamboo_labels():
    assert PAY_TYPE_CARD_TIPS == "Tips Payable Taxable (OBBB Box 7,12 TP)"
    assert PAY_TYPE_DECLARED_CASH_TIPS == "Tips Non Payable Taxable (OBBB Box 7, 12 TP)"
