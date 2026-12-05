"""A tiny synthetic direction with three versions, for the demo command and the tests.
Not real RBI text: the numbers are made up so the tests can check exact behaviour."""

from .parse import split_paragraphs

V1 = """Reserve Bank of India (Demo Bank - Capital Buffers) Directions, 2025
1. Short title and commencement
These Directions shall come into force with immediate effect.
2. Applicability
These Directions apply to all commercial banks.
3. Definitions
(a) "CET1" means Common Equity Tier 1 capital.
4. Capital conservation buffer
Banks shall maintain a capital conservation buffer of 2.5 per cent of risk weighted assets.
5. Countercyclical buffer
The countercyclical buffer shall be zero until further notice.
6. Reporting
Banks shall report the buffers to the Department of Supervision every quarter.
"""

# Jan 2026: para 4 changes the number, para 5 untouched, new para 6 inserted, old 6 becomes 7
V2 = V1.replace("2.5 per cent of risk weighted assets.", "3.0 per cent of risk weighted assets.") \
       .replace("6. Reporting", "6. Leverage ratio\nBanks shall maintain a minimum leverage ratio of 4 per cent.\n7. Reporting")

# Jul 2026: countercyclical para removed, reporting frequency changed (paras renumbered back)
V3 = """Reserve Bank of India (Demo Bank - Capital Buffers) Directions, 2025
1. Short title and commencement
These Directions shall come into force with immediate effect.
2. Applicability
These Directions apply to all commercial banks and small finance banks.
3. Definitions
(a) "CET1" means Common Equity Tier 1 capital.
4. Capital conservation buffer
Banks shall maintain a capital conservation buffer of 3.0 per cent of risk weighted assets.
5. Leverage ratio
Banks shall maintain a minimum leverage ratio of 4 per cent.
6. Reporting
Banks shall report the buffers to the Department of Supervision every month.
"""

VERSIONS = [("2025-11-28", V1), ("2026-01-09", V2), ("2026-07-01", V3)]
TITLE = "Reserve Bank of India (Demo Bank - Capital Buffers) Directions, 2025 [synthetic]"


def build_demo(store, direction_id=9001):
    for d, text in VERSIONS:
        store.add_version(direction_id, d, split_paragraphs(text), title=TITLE,
                          pdf_url=f"https://example.invalid/demo_{d}.pdf")
    return store
