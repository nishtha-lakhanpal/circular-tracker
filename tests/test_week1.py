import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tracker.dates import find_dates, parse_as_of
from tracker.demo_data import V1, V2, build_demo
from tracker.diff import diff_paragraphs, diff_versions
from tracker.parse import split_paragraphs
from tracker.scrape_rbi import date_from_pdf_url, find_pdf_link, list_previous_versions, parse_date
from tracker.search import search_as_of
from tracker.store import Store

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def demo_store(tmp_path):
    return build_demo(Store(str(tmp_path / "t.db")))


# ---------- parsing ----------
def test_split_paragraphs_numbers_and_subitems():
    ps = split_paragraphs(V1)
    assert [p["para_no"] for p in ps] == ["preamble", "1", "2", "3", "4", "5", "6"]
    assert '"CET1"' in ps[3]["text"]   # sub-item (a) stays inside para 3


def test_split_ignores_amounts_and_years_and_page_numbers():
    text = "1. Scope\nApplies from\n2025 onwards.\n40 per cent of exposure\n3\n2. Limits\nLimit is 25 per cent.\n5.1 not a para\n"
    assert [p["para_no"] for p in split_paragraphs(text)] == ["1", "2"]


def test_split_decimal_numbering():
    text = "1. A\nx\n1.1 B\ny\n1.2 C\nz\n2. D\nw\n2.1 E\nv\n"
    assert [p["para_no"] for p in split_paragraphs(text)] == ["1", "1.1", "1.2", "2", "2.1"]


def test_pdf_roundtrip(tmp_path):
    import pymupdf
    path = tmp_path / "v.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), V1, fontsize=9)
    doc.save(path)
    from tracker.parse import parse_pdf
    assert [p["para_no"] for p in parse_pdf(str(path))][1:] == ["1", "2", "3", "4", "5", "6"]


# ---------- scraping (offline, saved HTML) ----------
def test_previous_versions_page():
    html = open(os.path.join(FIX, "rbi_prev_versions.html"), encoding="utf-8").read()
    vs = list_previous_versions(html)
    assert [v["date"] for v in vs] == ["2025-11-28", "2026-01-01", "2026-01-09"]
    assert vs[2]["histid"] == 11 and vs[2]["url"].endswith("id=13159&Histid=11")


def test_version_page_pdf_link():
    html = open(os.path.join(FIX, "rbi_version_page.html"), encoding="utf-8").read()
    url = find_pdf_link(html)
    assert url == "https://rbidocs.rbi.org.in/rdocs/notification/PDFs/NOTIFICATION_13159_28_11_2025.PDF"
    assert date_from_pdf_url(url) == "2025-11-28"
    assert parse_date("Updated as on Sept 9, 2026") == "2026-09-09"


# ---------- versions and as-of ----------
def test_version_in_force(tmp_path):
    st = demo_store(tmp_path)
    assert st.version_in_force(9001, "2025-11-27") is None          # before the first version: abstain
    assert st.version_in_force(9001, "2025-11-28")["version_date"] == "2025-11-28"
    assert st.version_in_force(9001, "2026-03-31")["version_date"] == "2026-01-09"
    assert st.version_in_force(9001, "2026-07-01")["version_date"] == "2026-07-01"
    assert st.versions(9001)[0]["valid_to"] == "2026-01-09"


def test_search_returns_rule_in_force(tmp_path):
    st = demo_store(tmp_path)
    old = search_as_of(st, "capital conservation buffer", "2025-12-15", k=1)[0]
    new = search_as_of(st, "capital conservation buffer", "2026-03-31", k=1)[0]
    assert "2.5 per cent" in old["text"] and old["version_date"] == "2025-11-28"
    assert "3.0 per cent" in new["text"] and new["version_date"] == "2026-01-09"
    assert search_as_of(st, "capital conservation buffer", "2024-01-01") == []


# ---------- diff ----------
def test_diff_v1_v2():
    ch = {(c["type"], c["para_no"] or c["old_para_no"]) for c in
          diff_paragraphs(split_paragraphs(V1), split_paragraphs(V2)) if c["type"] != "unchanged"}
    assert ch == {("modified", "4"), ("added", "6"), ("renumbered", "7")}


def test_diff_v2_v3(tmp_path):
    st = demo_store(tmp_path)
    d = diff_versions(st, 9001, "2026-01-31", "2026-07-31")
    got = {(c["type"], c["old_para_no"], c["para_no"]) for c in d["changes"]}
    assert got == {("modified", "2", "2"), ("removed", "5", None), ("renumbered", "6", "5"),
                   ("renumbered+modified", "7", "6")}
    para4 = diff_versions(st, 9001, "2025-12-01", "2026-02-01")["changes"][0]
    assert ("-", "2.5") in para4["words"] and ("+", "3.0") in para4["words"]


def test_history(tmp_path):
    st = demo_store(tmp_path)
    h = st.paragraph_history(9001, "4")
    assert [r["changed"] for r in h] == [True, True, False]


# ---------- dates ----------
def test_dates():
    assert parse_as_of("What was the buffer as of March 2026?") == "2026-03-31"
    assert parse_as_of("rule on 5 Jan 2026") == "2026-01-05"
    assert parse_as_of("as on 15/03/2026") == "2026-03-15"
    assert parse_as_of("what was it in 2025") == "2025-12-31"
    assert parse_as_of("what is the current buffer") is None
    assert parse_as_of("banks may keep a buffer") is None
    assert find_dates("what changed between Jan and July 2026") == ["2026-01-31", "2026-07-31"]
    assert find_dates("from 2026-01-01 to Sep 30, 2026") == ["2026-01-01", "2026-09-30"]


# ---------- non-PDF responses and manual import ----------
class FakeFetcher:
    """Serves the saved HTML pages; the PDF host answers with an HTML page (what happened on the live site)."""
    def __init__(self, pdf_bytes=b"<html>Please enable JavaScript</html>"):
        self.pdf_bytes = pdf_bytes

    def get(self, url):
        class R: pass
        r = R()
        name = "rbi_prev_versions.html" if "Histid" not in url and "PreVersion" in url else "rbi_version_page.html"
        r.text = open(os.path.join(FIX, name), encoding="utf-8").read()
        return r

    def get_pdf(self, url):
        from tracker.scrape_rbi import is_pdf
        return self.pdf_bytes if is_pdf(self.pdf_bytes) else None


def _pdf_bytes(text):
    import pymupdf
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), text, fontsize=9)
    return doc.tobytes()


def test_scrape_rejects_html_and_lists_missing(tmp_path):
    from tracker.scrape_rbi import scrape_direction
    out = tmp_path / "raw"
    scrape_direction(13159, str(out), FakeFetcher())
    folder = out / "13159"
    assert not list(folder.glob("*.pdf"))
    assert "NOTIFICATION_13159_28_11_2025.PDF" in (folder / "MISSING.txt").read_text()


def test_import_then_ingest(tmp_path):
    from tracker.scrape_rbi import import_pdfs, scrape_direction
    out = tmp_path / "raw"
    scrape_direction(13159, str(out), FakeFetcher())          # manifest + MISSING.txt
    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "NOTIFICATION_13159_28_11_2025.PDF").write_bytes(_pdf_bytes(V1))
    (dl / "NOTIFICATION_13159_09_01_2026 (1).pdf").write_bytes(_pdf_bytes(V2))
    (dl / "NOTIFICATION_13159_01_01_2026.PDF").write_bytes(b"<html>bot check</html>")
    assert import_pdfs(str(dl), str(out)) == 2
    st = Store(str(tmp_path / "t.db"))
    st.add_version(13159, "2026-01-01", [{"para_no": "1", "text": "junk", "hash": "x"}])   # stale bad row
    st.ingest_folder(str(out / "13159"))
    assert [v["version_date"] for v in st.versions(13159)] == ["2025-11-28", "2026-01-09"]
    assert len(st.paragraphs(13159, "2026-01-09")) == 8


def test_number_on_its_own_line():
    text = "1.\nShort title\n2.\nApplicability\nBanks\n3. Definitions\nx\n4.\nBuffer of 2.5 per cent\n"
    ps = split_paragraphs(text)
    assert [p["para_no"] for p in ps] == ["1", "2", "3", "4"] and ps[3]["text"] == "Buffer of 2.5 per cent"


# ---------- real-PDF noise seen on direction 13159 ----------
def test_footnote_markers_and_notes_are_not_changes():
    old = "1. A\nx\n2. The claims on non-resident corporates [***]2 shall be risk weighted.\n3. C\ny\n"
    new = ("1. A\nx\n2. The claims on non-resident corporates [***]12 shall be risk weighted.\n"
           "12 Amended w.e.f. January 09, 2026, vide Reserve Bank of India (Commercial Banks - Prudential\n"
           "Norms on Capital Adequacy) Amendment Directions, 2026 dated January 09, 2026\n3. C\ny\n")
    a, b = split_paragraphs(old), split_paragraphs(new)
    assert b[1]["notes"] and "w.e.f. January 09, 2026" in b[1]["notes"][0]
    assert "Amended" not in b[1]["text"]
    assert all(c["type"] == "unchanged" for c in diff_paragraphs(a, b))


def test_table_cell_order_is_not_a_change():
    a = split_paragraphs("1. Risk weights\nAAA 20% AA 30% A 50%\n2. B\nx\n")
    b = split_paragraphs("1. Risk weights\nAA 30% AAA 20% A 50%\n2. B\nx\n")
    assert all(c["type"] == "unchanged" for c in diff_paragraphs(a, b))


def test_toc_dot_leaders_dropped():
    ps = split_paragraphs("Table of Contents\nChapter I Preliminary ........................ 4\n1. Short title\nx\n")
    assert "...." not in ps[0]["text"]


def test_real_change_still_detected():
    a = split_paragraphs("1. A\nx\n2. Capital charge is 30 per cent of the settlement amount.\n")
    b = split_paragraphs("1. A\nx\n2. Capital charge is 50 per cent of the settlement amount.\n")
    ch = [c for c in diff_paragraphs(a, b) if c["type"] != "unchanged"]
    assert len(ch) == 1 and ("+", "50") in ch[0]["words"]


def test_normalize_keeps_real_numbers():
    from tracker.parse import normalize
    assert "9.6 years" in normalize("Tier 1 of 9.6 years")
    assert normalize("buffer of 2.5 per cent") != normalize("buffer of 2.7 per cent")
    assert normalize("limit of 1,50,000") != normalize("limit of 1,75,000")
    assert normalize("exposures15, Fund") == normalize("exposures5, Fund")
    assert normalize("[***]11);") == normalize("[***]3);")


# ---------- layout-only changes (second run on 13159) ----------
def test_standalone_footnote_numbers_ignored():
    a = split_paragraphs("1. A\nx\n2. Disclosure of exposures5, fund based. 5 That is after offsets.\n")
    b = split_paragraphs("1. A\nx\n2. Disclosure of exposures15, fund based. 15 That is after offsets.\n")
    assert all(c["type"] == "unchanged" for c in diff_paragraphs(a, b))


def test_table_moved_across_boundary_is_layout():
    a = split_paragraphs("1. A\nx\n2. Long term ratings risk weights are\n3. Earlier exposures follow. AA 55% A 95%\n")
    b = split_paragraphs("1. A\nx\n2. Long term ratings risk weights are AA 55% A 95%\n3. Earlier exposures follow.\n")
    assert {c["type"] for c in diff_paragraphs(a, b)} <= {"unchanged", "layout"}


def test_number_change_is_never_layout():
    a = split_paragraphs("1. A\nx\n2. Weights: over 9.6 years 0.90\n")
    b = split_paragraphs("1. A\nx\n2. Weights: over 10.6 years 0.90\n")
    ch = [c for c in diff_paragraphs(a, b) if c["type"] != "unchanged"]
    assert ch[0]["type"] == "modified" and ch[0]["added_words"] == ["10.6"]


def test_dropping_not_is_never_layout():
    a = split_paragraphs("1. A\nx\n2. A bank shall not invest in its own shares and shall not lend.\n")
    b = split_paragraphs("1. A\nx\n2. A bank shall invest in its own shares and shall not lend.\n")
    ch = [c for c in diff_paragraphs(a, b) if c["type"] != "unchanged"]
    assert ch[0]["type"] == "modified" and ch[0]["removed_words"] == ["not"]


def test_split_tokens_and_moved_table_across_three_words():
    a = split_paragraphs("1. A\nx\n2. Rates are\n3. See circular RBI/2008- 09/302 dated 2008. AA 55% A 95%\n")
    b = split_paragraphs("1. A\nx\n2. Rates are AA 55% A 95%\n3. See circular RBI/2008-09/302 dated 2008.\n")
    assert {c["type"] for c in diff_paragraphs(a, b)} <= {"unchanged", "layout"}
    from tracker.parse import normalize
    assert normalize("gains (losses).25 Total") == normalize("gains (losses).35 Total")
