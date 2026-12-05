"""
Indian income tax calculator for individuals: old vs new regime, by financial year.

The LLM never does the arithmetic. It extracts the inputs (structured output), calls calculate_tax / compare_regimes
as tools, and explains the result. Rules are data with a source and a validity window, the same time-aware idea as
the RBI version store: "slabs for FY 2024-25" and "slabs now" come from different rows.

Covers: salary + other normal-rate income, standard deduction, common old-regime deductions with their caps,
age-based exemption (old regime), section 87A rebate with marginal relief, surcharge with marginal relief, 4% cess.
Does NOT cover: special-rate income (capital gains, lottery, crypto), business income computation, HUFs/firms,
AMT, relief u/s 89. The calculator says so instead of guessing.

From 1 Apr 2026 the Income-tax Act, 2025 replaces the 1961 Act and "previous year / assessment year" become
"tax year". Budget 2026 kept the slabs unchanged, so tax year 2026-27 uses the FY 2025-26 rates.
This is a learning project, not tax advice.
"""

from dataclasses import asdict, dataclass, field

LAKH, CRORE = 100_000, 10_000_000
INF = float("inf")

# Each rule set: valid for the listed financial years (= tax years from 2026-27). Sources in SOURCES.
RULES = {
    "2024-25": {
        "new": {"slabs": [(3 * LAKH, 0), (7 * LAKH, .05), (10 * LAKH, .10), (12 * LAKH, .15), (15 * LAKH, .20), (INF, .30)],
                "std_deduction": 75_000, "rebate_limit": 7 * LAKH, "rebate_max": 25_000, "surcharge_cap": .25},
        "old": {"slabs": [(2.5 * LAKH, 0), (5 * LAKH, .05), (10 * LAKH, .20), (INF, .30)],
                "std_deduction": 50_000, "rebate_limit": 5 * LAKH, "rebate_max": 12_500, "surcharge_cap": .37},
        "law": "Income-tax Act, 1961 (Finance (No. 2) Act, 2024)",
    },
    "2025-26": {
        "new": {"slabs": [(4 * LAKH, 0), (8 * LAKH, .05), (12 * LAKH, .10), (16 * LAKH, .15), (20 * LAKH, .20),
                          (24 * LAKH, .25), (INF, .30)],
                "std_deduction": 75_000, "rebate_limit": 12 * LAKH, "rebate_max": 60_000, "surcharge_cap": .25},
        "old": {"slabs": [(2.5 * LAKH, 0), (5 * LAKH, .05), (10 * LAKH, .20), (INF, .30)],
                "std_deduction": 50_000, "rebate_limit": 5 * LAKH, "rebate_max": 12_500, "surcharge_cap": .37},
        "law": "Income-tax Act, 1961 (Finance Act, 2025)",
    },
}
RULES["2026-27"] = dict(RULES["2025-26"], law="Income-tax Act, 2025 (tax year 2026-27; Budget 2026 kept slabs unchanged)")

SOURCES = {
    "slabs_fy2025_26": "https://cleartax.in/guide/taxes/",
    "budget_2026_no_change": "https://scroll.in/latest/1090410/scroll_in",
    "official": "https://www.incometax.gov.in/iec/foportal/",
}

SURCHARGE = [(50 * LAKH, .10), (1 * CRORE, .15), (2 * CRORE, .25), (5 * CRORE, .37)]  # rate applies ABOVE threshold
CESS = .04

# Old regime deduction caps (individual). None = no cap here.
OLD_CAPS = {"80C": 150_000, "80CCD1B": 50_000, "80D": 100_000, "home_loan_interest": 200_000,
            "hra_exempt": None, "80TTA": 10_000, "other": None}
NEW_ALLOWED = {"80CCD2"}  # employer NPS contribution is the main one still allowed in the new regime


@dataclass
class TaxInput:
    fy: str = "2025-26"
    salary: float = 0           # gross salary (after exempt allowances other than HRA)
    other_income: float = 0     # interest, rent after 30% deduction, etc. (normal rates only)
    age: int = 30
    deductions: dict = field(default_factory=dict)   # e.g. {"80C": 150000, "80D": 25000}
    special_rate_income: float = 0                   # capital gains etc.: not handled, triggers a warning


def slab_tax(income, slabs):
    tax, lower = 0.0, 0.0
    for upper, rate in slabs:
        if income > lower:
            tax += (min(income, upper) - lower) * rate
        lower = upper
    return tax


def _old_slabs(slabs, age):
    exempt = 5 * LAKH if age >= 80 else 3 * LAKH if age >= 60 else None
    if exempt is None:
        return slabs
    out = [(exempt, 0)] + [(u, r) for u, r in slabs if u > exempt]
    return out


def _surcharge(income, tax, slabs, cap):
    """Surcharge with marginal relief: total tax above a threshold can't exceed tax at the threshold + extra income."""
    rate, threshold = 0.0, None
    for t, r in SURCHARGE:
        if income > t:
            rate, threshold = min(r, cap), t
    if not rate:
        return 0.0, 0.0
    sur = tax * rate
    prev_rate = max([min(r, cap) for t, r in SURCHARGE if t < threshold] or [0])
    at_threshold = slab_tax(threshold, slabs) * (1 + prev_rate)
    relief = max(0.0, tax + sur - (at_threshold + income - threshold))
    return sur - relief, relief


def calculate_tax(inp: TaxInput, regime: str):
    if inp.fy not in RULES:
        return {"error": f"no rules for FY {inp.fy}; known: {sorted(RULES)}"}
    r = RULES[inp.fy][regime]
    slabs = _old_slabs(r["slabs"], inp.age) if regime == "old" else r["slabs"]
    steps, warnings = [], []
    if inp.special_rate_income:
        warnings.append("Capital gains and other special-rate income are not included; they are taxed separately "
                        "and get no 87A rebate in the new regime.")

    std = min(r["std_deduction"], inp.salary)
    gross = inp.salary + inp.other_income
    allowed = {}
    for k, v in (inp.deductions or {}).items():
        if regime == "old":
            cap = OLD_CAPS.get(k, None) if k in OLD_CAPS else None
            allowed[k] = min(v, cap) if cap else v
            if cap and v > cap:
                warnings.append(f"{k} capped at {cap:,.0f}")
        elif k in NEW_ALLOWED:
            allowed[k] = v
        else:
            warnings.append(f"{k} is not allowed in the new regime, ignored")
    taxable = max(0.0, gross - std - sum(allowed.values()))
    taxable = round(taxable / 10) * 10          # sec. 288A: round to nearest 10
    steps += [("gross income", gross), ("standard deduction", -std)] + [(f"deduction {k}", -v) for k, v in allowed.items()]
    steps.append(("taxable income", taxable))

    tax = slab_tax(taxable, slabs)
    steps.append(("tax on slabs", tax))
    rebate = 0.0
    if taxable <= r["rebate_limit"]:
        rebate = min(tax, r["rebate_max"])
    elif regime == "new" and tax > taxable - r["rebate_limit"]:      # marginal relief on 87A (new regime)
        rebate = tax - (taxable - r["rebate_limit"])
    tax -= rebate
    if rebate:
        steps.append(("87A rebate", -rebate))
    sur, sur_relief = _surcharge(taxable, tax, slabs, r["surcharge_cap"])
    if sur:
        steps.append(("surcharge", sur))
    cess = (tax + sur) * CESS
    steps.append(("4% health and education cess", cess))
    total = round(tax + sur + cess)
    steps.append(("total tax", total))
    return {"fy": inp.fy, "regime": regime, "law": RULES[inp.fy]["law"], "taxable_income": taxable,
            "total_tax": total, "effective_rate": round(100 * total / gross, 2) if gross else 0.0,
            "steps": [{"item": k, "amount": round(v)} for k, v in steps], "warnings": warnings,
            "inputs": asdict(inp)}


def compare_regimes(inp: TaxInput):
    new, old = calculate_tax(inp, "new"), calculate_tax(inp, "old")
    if "error" in new:
        return new
    better = "new" if new["total_tax"] <= old["total_tax"] else "old"
    return {"new": new, "old": old, "better": better, "saving": abs(new["total_tax"] - old["total_tax"])}


def which_itr_form(resident=True, total_income=0, has_business=False, presumptive_business=False,
                   has_capital_gains=False, ltcg_112a=0, house_properties=1, foreign_assets=False,
                   is_director=False, unlisted_shares=False, agri_income=0):
    """Rule-based ITR form picker for individuals. Returns the form and the reasons."""
    reasons = []
    if has_business and not presumptive_business:
        return {"form": "ITR-3", "reasons": ["income from business or profession (not presumptive)"]}
    complex_flags = [(not resident, "not resident"), (foreign_assets, "foreign assets or income"),
                     (is_director, "director in a company"), (unlisted_shares, "holds unlisted equity shares"),
                     (total_income > 50 * LAKH, "total income above 50 lakh"), (agri_income > 5000, "agricultural income above 5,000"),
                     (house_properties > 1, "more than one house property"),
                     (has_capital_gains and not (ltcg_112a and ltcg_112a <= 125_000), "capital gains beyond small 112A LTCG")]
    hits = [why for flag, why in complex_flags if flag]
    if presumptive_business:
        if hits:
            return {"form": "ITR-3", "reasons": ["presumptive business but " + ", ".join(hits)]}
        return {"form": "ITR-4 (Sugam)", "reasons": ["presumptive business income (44AD/44ADA/44AE), income up to 50 lakh"]}
    if hits:
        return {"form": "ITR-2", "reasons": hits}
    reasons.append("resident, income up to 50 lakh from salary, one house property, other sources")
    if ltcg_112a:
        reasons.append("LTCG u/s 112A up to 1.25 lakh is allowed in ITR-1 from AY 2025-26")
    return {"form": "ITR-1 (Sahaj)", "reasons": reasons}
