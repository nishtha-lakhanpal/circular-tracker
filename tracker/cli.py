"""
Command line for week 1.
 
    python -m tracker.cli scrape 13159 13160          # download every version (run on your laptop)
    python -m tracker.cli import-pdfs C:\\Users\\you\\Downloads   # PDFs you saved from your browser
    python -m tracker.cli ingest                       # parse data/raw/* into data/tracker.db
    python -m tracker.cli list                         # directions and version counts
    python -m tracker.cli versions 13159               # version dates and validity windows
    python -m tracker.cli asof "capital conservation buffer" --date "March 2026" [--direction 13159]
    python -m tracker.cli diff 13159 2026-01-01 2026-07-01
    python -m tracker.cli history 13159 5.2
    python -m tracker.cli tax --salary 1500000 --ded 80C=150000 --ded 80D=25000 --fy 2025-26
    python -m tracker.cli label 13159                  # Gemini labels each change substantive / formatting (once)
    python -m tracker.cli ask "What changed in direction 13159 between Jan and July 2026?"  [--offline]
    python -m tracker.cli demo                         # builds a tiny synthetic db and runs all of the above
"""
 
import argparse
import glob
import json
import os
import sys
from datetime import date
 
from .dates import find_dates, parse_as_of
from .diff import diff_versions
from .search import search_as_of
from .store import Store
 
DB = os.environ.get("TRACKER_DB", "data/tracker.db")
RAW = "data/raw"
COL = {"-": "\033[31m", "+": "\033[32m", "=": "", "end": "\033[0m"}
 
 
def to_date(text):
    return parse_as_of(text) or text if text else date.today().isoformat()
 
 
def short(t, n=220):
    t = t or ""
    return t if len(t) <= n else t[:n] + " ..."
 
 
def show_words(words, color=True):
    out = []
    for op, txt in words:
        if op == "=":
            out.append(short(txt, 80) if len(txt) > 160 else txt)
        elif color and sys.stdout.isatty():
            out.append(f"{COL[op]}[{op}{txt}]{COL['end']}")
        else:
            out.append(f"[{op}{txt}]")
    return " ".join(out)
 
 
def cmd_list(st, a):
    for d in st.directions():
        print(f"{d['id']:>6}  {d['n_versions']:>2} versions  {d['first']} .. {d['last']}  {short(d['title'] or '', 90)}")
 
 
def cmd_versions(st, a):
    for v in st.versions(a.direction):
        n = len(st.paragraphs(a.direction, v["version_date"]))
        print(f"{v['version_date']}  in force until {v['valid_to'] or 'now':<10}  {n:>4} paragraphs  {v['pdf_url'] or ''}")
 
 
def cmd_asof(st, a):
    as_of = to_date(a.date) if a.date else (parse_as_of(a.query) or date.today().isoformat())
    hits = search_as_of(st, a.query, as_of, a.direction, a.k)
    print(f"as of {as_of}: {len(hits)} hits")
    if not hits:
        print("no version in force on that date (or no match)")
    for h in hits:
        print(f"\n[{h['direction_id']} para {h['para_no']} | version {h['version_date']}, in force until "
              f"{h['valid_to'] or 'now'} | score {h['score']}]\n  {short(h['text'], 400)}")
 
 
def cmd_diff(st, a):
    d = diff_versions(st, a.direction, to_date(a.from_date), to_date(a.to_date), include_layout=a.all)
    if a.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return
    print(f"direction {d['direction_id']}: version {d['from_version']} -> {d['to_version']}  {d.get('summary', d.get('note'))}")
    if d.get("layout_only_hidden"):
        print(f"({d['layout_only_hidden']} layout-only changes hidden: table/footnote extraction differences. --all shows them)")
    from .label import get_labels
    labels = get_labels(st, a.direction, d.get("from_version"), d.get("to_version"))
    if labels:
        def lab_of(c):
            return labels.get(c["para_no"]) if c["type"] in ("modified", "renumbered+modified") else None
        n_fmt = sum(1 for c in d["changes"] if (lab_of(c) or {}).get("label") == "formatting")
        if not a.all:
            d["changes"] = [c for c in d["changes"] if (lab_of(c) or {}).get("label") != "formatting"]
        print(f"(LLM labels: {n_fmt} changes are formatting only" + ("" if a.all else ", hidden") + ")")
    for c in d["changes"]:
        label = c["para_no"] or c["old_para_no"]
        if c["type"].startswith("renumbered"):
            label = f"{c['old_para_no']} -> {c['para_no']}"
        lab = lab_of(c) if labels else None
        print(f"\n{c['type'].upper():<20} para {label}" + (f"   [{lab['label']}] {lab['summary']}" if lab else ""))
        for n in c.get("amendment_notes", []):
            print("  note: " + short(n, 200))
        if c.get("added_words") or c.get("removed_words"):
            print(f"  words added: {short(' '.join(c['added_words']), 150) or '-'}   removed: {short(' '.join(c['removed_words']), 150) or '-'}")
        if "words" in c:
            print("  " + show_words(c["words"]))
        else:
            print("  " + short(c["after"] or c["before"], 300))
 
 
def cmd_history(st, a):
    for r in st.paragraph_history(a.direction, a.para):
        flag = "CHANGED" if r["changed"] else "same   "
        print(f"{r['version_date']}  {flag}  {short(r['text'] or '(not present)', 150)}")
 
 
def cmd_scrape(st, a):
    from .scrape_rbi import scrape_direction
    for d in a.ids:
        scrape_direction(int(d), RAW)
 
 
def cmd_import_pdfs(st, a):
    from .scrape_rbi import import_pdfs
    import_pdfs(a.folder, RAW)
 
 
def cmd_ingest(st, a):
    for folder in sorted(glob.glob(os.path.join(RAW, "*"))):
        if os.path.exists(os.path.join(folder, "manifest.json")):
            print(folder)
            st.ingest_folder(folder)
 
 
def cmd_tax(_, a):
    from .tax import TaxInput, compare_regimes, which_itr_form
    ded = dict((k, float(v)) for k, v in (x.split("=") for x in a.ded or []))
    c = compare_regimes(TaxInput(fy=a.fy, salary=a.salary, other_income=a.other, age=a.age, deductions=ded))
    if "error" in c:
        print(c["error"]); return
    for regime in ("new", "old"):
        r = c[regime]
        print(f"\n{regime.upper()} regime, FY {r['fy']} ({r['law']})")
        for s in r["steps"]:
            print(f"  {s['item']:<32} {s['amount']:>14,}")
        for w in r["warnings"]:
            print("  note:", w)
    print(f"\nBetter: {c['better']} regime, saves {c['saving']:,} rupees")
    f = which_itr_form(total_income=a.salary + a.other)
    print(f"ITR form (salary/other income only): {f['form']} ({'; '.join(f['reasons'])})")
    print("Learning project, not tax advice. Check incometax.gov.in before filing.")
 
 
def _llm(a):
    from .llm import get_llm
    return get_llm(offline=a.offline, model=a.model)
 
 
def cmd_ask(st, a):
    from .agent import Agent
    llm = _llm(a)
    r = Agent(st, llm).ask(a.question)
    if a.json:
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return
    ans = r["answer"]
    print(ans["answer"])
    for c in ans["changes"]:
        print(f"  - para {c['para_no']} ({c['change_type']}): {c['summary']}")
    if ans["citations"]:
        print("Sources: " + "; ".join(f"direction {c['direction_id']} para {c['para_no']} (version {c['version_date']})"
                                      for c in ans["citations"]))
    print(f"[mode: {r['mode']} | tools: {', '.join(t['tool'] for t in r['tools']) or 'none'} | "
          f"LLM calls: {r['llm_calls']}, cache hits: {r['cache_hits']}"
          + (f" | {r['dropped_citations']} invalid citations removed" if r["dropped_citations"] else "") + "]")
 
 
def cmd_label(st, a):
    from .label import label_direction, label_pair
    from .llm import QuotaExceeded
    llm = _llm(a)
    if a.relabel:
        st.db.execute("DELETE FROM change_labels WHERE direction_id=?", (a.direction,)) \
            if st.db.execute("SELECT 1 FROM sqlite_master WHERE name='change_labels'").fetchone() else None
        st.db.commit()
    try:
        if a.from_date and a.to_date:
            n, cached = label_pair(st, llm, a.direction, to_date(a.from_date), to_date(a.to_date))
            print(f"{n} new labels, {cached} already labelled")
        else:
            print(f"{label_direction(st, llm, a.direction)} new labels")
    except QuotaExceeded as e:
        print(f"\nQuota reached, stopped. Labels so far are saved; run the same command later to continue.\n{e}")
 
 
def cmd_demo(_, a):
    from .demo_data import build_demo
    path = "data/demo.db"
    if os.path.exists(path):
        os.remove(path)
    st = build_demo(Store(path))
    ns = argparse.Namespace
    print("== list");            cmd_list(st, ns())
    print("\n== versions 9001");   cmd_versions(st, ns(direction=9001))
    for q in ["minimum capital conservation buffer as of March 2026",
              "minimum capital conservation buffer as of August 2026",
              "capital conservation buffer as of 2025-06-01"]:
        print(f"\n== asof: {q}")
        cmd_asof(st, ns(query=q, date=None, direction=None, k=1))
    print("\n== diff 9001 between Jan and July 2026  (dates parsed:",
          find_dates("between Jan and July 2026"), ")")
    cmd_diff(st, ns(direction=9001, from_date="Jan 2026", to_date="July 2026", json=False, all=False))
    print("\n== history 9001 para 4")
    cmd_history(st, ns(direction=9001, para="4"))
 
 
def main(argv=None):
    p = argparse.ArgumentParser(prog="tracker")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scrape"); s.add_argument("ids", nargs="+")
    s = sub.add_parser("import-pdfs"); s.add_argument("folder")
    sub.add_parser("ingest")
    sub.add_parser("list")
    s = sub.add_parser("versions"); s.add_argument("direction", type=int)
    s = sub.add_parser("asof"); s.add_argument("query"); s.add_argument("--date")
    s.add_argument("--direction", type=int); s.add_argument("-k", type=int, default=5)
    s = sub.add_parser("diff"); s.add_argument("direction", type=int); s.add_argument("from_date")
    s.add_argument("to_date"); s.add_argument("--json", action="store_true")
    s.add_argument("--all", action="store_true", help="also show layout-only changes")
    s = sub.add_parser("history"); s.add_argument("direction", type=int); s.add_argument("para")
    s = sub.add_parser("tax"); s.add_argument("--salary", type=float, default=0)
    s.add_argument("--other", type=float, default=0); s.add_argument("--age", type=int, default=30)
    s.add_argument("--fy", default="2025-26"); s.add_argument("--ded", action="append", help="e.g. --ded 80C=150000")
    s = sub.add_parser("ask"); s.add_argument("question"); s.add_argument("--json", action="store_true")
    s.add_argument("--offline", action="store_true", help="no API calls: rule-based tool choice and answers")
    s.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    s = sub.add_parser("label"); s.add_argument("direction", type=int)
    s.add_argument("--from", dest="from_date"); s.add_argument("--to", dest="to_date")
    s.add_argument("--relabel", action="store_true", help="drop this direction's stored labels first")
    s.add_argument("--offline", action="store_true")
    s.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    sub.add_parser("demo")
    a = p.parse_args(argv)
    st = None if a.cmd in ("demo", "tax", "scrape", "import-pdfs") else Store(DB)
    globals()["cmd_" + a.cmd.replace("-", "_")](st, a)
 
 
if __name__ == "__main__":
    main()
 