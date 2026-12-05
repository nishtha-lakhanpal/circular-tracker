"""
Deterministic "as of" date parsing, done before any LLM sees the question.
 
"as of March 2026"     -> 2026-03-31 (end of month: the rule in force during that month's last day)
"on 5 Jan 2026"        -> 2026-01-05
"in 2025"              -> 2025-12-31
"2026-03-15"           -> 2026-03-15
"between Jan and July 2026" -> two dates (see find_dates)
No date -> None (caller uses today).
"""
 
import calendar
import re
from datetime import date, timedelta
 
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
MONTHS["sept"] = 9
MON = r"(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
 
ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + MON + r",?\s+(\d{4})\b", re.I)
MDY = re.compile(r"\b" + MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,\s*(\d{4})\b", re.I)
NUM = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")          # Indian order: dd/mm/yyyy
MY = re.compile(r"\b" + MON + r",?\s+(\d{4})\b", re.I)
M_ONLY = re.compile(r"\b" + MON + r"\b(?!\s*,?\s*\d)", re.I)         # "Jan" in "between Jan and July 2026"
Y = re.compile(r"\b(?:in|during|of|for|as of|end of)\s+(20\d{2}|19\d{2})\b", re.I)
 
 
def _eom(y, m):
    return date(y, m, calendar.monthrange(y, m)[1])
 
 
def find_dates(text):
    """All dates in the text, in order of appearance. Months without a year borrow the next year mentioned."""
    return [d.isoformat() for d, _ in _find(text)]
 
 
def _find(text):
    """[(date, granularity)] with granularity 'day', 'month' or 'year'."""
    hits, taken = [], []
 
    def free(a, b):
        return all(b <= x or a >= y for x, y in taken)
 
    def add(m, d, g="day"):
        if free(*m.span()):
            taken.append(m.span())
            hits.append((m.start(), d, g))
 
    for m in ISO.finditer(text):
        add(m, date(int(m[1]), int(m[2]), int(m[3])))
    for m in DMY.finditer(text):
        add(m, date(int(m[3]), MONTHS[m[2].lower()], int(m[1])))
    for m in MDY.finditer(text):
        add(m, date(int(m[3]), MONTHS[m[1].lower()], int(m[2])))
    for m in NUM.finditer(text):
        add(m, date(int(m[3]), int(m[2]), int(m[1])))
    for m in MY.finditer(text):
        add(m, _eom(int(m[2]), MONTHS[m[1].lower()]), "month")
    for m in Y.finditer(text):
        if free(*m.span(1)):
            taken.append(m.span(1))
            hits.append((m.start(1), date(int(m[1]), 12, 31), "year"))
    # bare months ("between Jan and July 2026"): borrow the year of the next dated hit
    years = sorted(hits)
    for m in M_ONLY.finditer(text):
        if not free(*m.span()) or m[1].lower() == "may":
            continue  # a bare "may" is usually the verb
        later = [d for pos, d, _ in years if pos > m.start()]
        if later:
            taken.append(m.span())
            hits.append((m.start(), _eom(later[0].year, MONTHS[m[1].lower()]), "month"))
    return [(d, g) for _, d, g in sorted(hits)]
 
 
def date_range(text):
    """(from_date, to_date) for "what changed between X and Y" questions, or None.
    A month or year on the 'from' side means its START: "between January and July 2026" compares the rule
    in force on 31 Dec 2025 with the rule in force on 31 Jul 2026, so January's own amendments are included."""
    found = _find(text)
    if len(found) < 2:
        return None
    (d1, g1), (d2, _) = found[0], found[-1]
    if g1 == "month":
        d1 = d1.replace(day=1) - timedelta(days=1)
    elif g1 == "year":
        d1 = date(d1.year - 1, 12, 31)
    return d1.isoformat(), d2.isoformat()
 
 
def parse_as_of(text):
    """The as-of date of a question: the last date mentioned, or None (caller uses today)."""
    ds = find_dates(text)
    return ds[-1] if ds else None
 