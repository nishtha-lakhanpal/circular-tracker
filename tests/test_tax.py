import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tracker.tax import TaxInput, calculate_tax, compare_regimes, which_itr_form

LAKH = 100_000


def tax(salary, regime="new", fy="2025-26", **kw):
    return calculate_tax(TaxInput(fy=fy, salary=salary, **kw), regime)["total_tax"]


def test_new_regime_zero_up_to_12_75_lakh_salary():
    assert tax(12.75 * LAKH) == 0                      # 12 lakh taxable after 75k standard deduction


def test_new_regime_marginal_relief_just_above_12_lakh():
    # taxable 12,10,000: slab tax 61,000 but relief caps it at income above 12 lakh = 10,000, + 4% cess
    assert tax(12.85 * LAKH) == 10_400


def test_new_regime_fy2025_26_20_lakh():
    # taxable 19.25L: 20k + 40k + 60k + 3.25L*20% = 185,000; +4% = 192,400
    assert tax(20 * LAKH) == 192_400


def test_rules_change_by_year():
    # same 10 lakh salary: FY24-25 taxable 9.25L -> 20k + 22.5k = 42,500 +cess = 44,200 ; FY25-26 -> rebate -> 0
    assert tax(10 * LAKH, fy="2024-25") == 44_200
    assert tax(10 * LAKH, fy="2025-26") == 0
    assert tax(10 * LAKH, fy="2026-27") == 0


def test_old_regime_with_deductions_and_caps():
    r = calculate_tax(TaxInput(salary=10 * LAKH, deductions={"80C": 200_000, "80D": 25_000}), "old")
    # taxable 10L - 50k - 1.5L - 25k = 7.75L -> 12,500 + 2.75L*20% = 67,500 +cess = 70,200
    assert r["taxable_income"] == 775_000 and r["total_tax"] == 70_200
    assert any("80C capped" in w for w in r["warnings"])


def test_old_regime_senior_and_rebate():
    assert tax(5.5 * LAKH, regime="old") == 0                        # taxable 5L -> rebate
    assert tax(8 * LAKH, regime="old", age=65) == tax(8 * LAKH, regime="old") - round(2500 * 1.04)


def test_new_regime_ignores_old_deductions():
    r = calculate_tax(TaxInput(salary=15 * LAKH, deductions={"80C": 150_000}), "new")
    assert r["taxable_income"] == 1_425_000 and any("not allowed" in w for w in r["warnings"])


def test_surcharge_marginal_relief():
    # just above 50 lakh taxable: extra tax over the threshold can't exceed the extra income
    at = tax(50.75 * LAKH)
    above = tax(50.85 * LAKH)
    assert above - at <= round(10_000 * 1.04) + 1


def test_compare_regimes():
    c = compare_regimes(TaxInput(salary=15 * LAKH, deductions={"80C": 150_000}))
    assert c["better"] == "new" and c["saving"] > 0


def test_itr_form():
    assert which_itr_form(total_income=9 * LAKH)["form"].startswith("ITR-1")
    assert which_itr_form(total_income=9 * LAKH, has_capital_gains=True, ltcg_112a=300_000)["form"] == "ITR-2"
    assert which_itr_form(has_business=True)["form"] == "ITR-3"
    assert which_itr_form(presumptive_business=True, total_income=20 * LAKH)["form"].startswith("ITR-4")
    assert which_itr_form(total_income=60 * LAKH)["form"] == "ITR-2"
