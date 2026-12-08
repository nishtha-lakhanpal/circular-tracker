"""Gradio app: ask, rule-as-of-date, red/green diff, version timeline, tax calculator.
 
    python app.py              # http://127.0.0.1:7860
    python app.py --share      # public *.gradio.live link for 72 hours (your PC must stay on)
    python app.py --offline    # never call Gemini
 
Uses data/tracker.db if it has directions, otherwise builds the synthetic demo direction in data/demo.db.
"""
import argparse
import html
import json
import os
import threading
from datetime import date
 
import gradio as gr
 
from tracker.agent import Agent, RuleLLM
from tracker.dates import find_dates
from tracker.diff import diff_versions, words_diff
from tracker.label import get_labels
from tracker.search import search_as_of
from tracker.store import Store
from tracker.tax import RULES, TaxInput, compare_regimes, which_itr_form
 
LAKH = 100_000
CSS = """
.ct-del {background: rgba(220, 38, 38, .18); color: inherit; text-decoration: line-through; border-radius: 3px; padding: 0 2px}
.ct-ins {background: rgba(22, 163, 74, .20); color: inherit; text-decoration: none; border-radius: 3px; padding: 0 2px}
.ct-card {border: 1px solid rgba(128,128,128,.35); border-radius: 8px; padding: 10px 14px; margin: 8px 0; line-height: 1.55}
.ct-head {font-weight: 600; margin-bottom: 4px}
.ct-tag {display: inline-block; font-size: 12px; border-radius: 10px; padding: 0 8px; margin-left: 6px;
         border: 1px solid rgba(128,128,128,.5)}
.ct-sub {background: rgba(234, 88, 12, .15)}
.ct-fmt {opacity: .7}
.ct-note {font-size: 13px; opacity: .8; margin-top: 6px}
.ct-tl {display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin: 10px 0}
.ct-dot {border: 1px solid rgba(128,128,128,.5); border-radius: 14px; padding: 3px 10px; font-size: 13px}
.ct-now {background: rgba(37, 99, 235, .18); font-weight: 600}
"""
 
 
# ---------------- setup ----------------
def open_store():
    """-> (db path, is_demo). Each worker thread opens its own connection (SQLite objects are per thread)."""
    if Store("data/tracker.db").directions():
        return "data/tracker.db", False
    from tracker.demo_data import build_demo
    st = Store("data/demo.db")
    if not st.directions():
        build_demo(st)
    return "data/demo.db", True
 
 
class ThreadStore:
    """Store-like object: the same methods, one SQLite connection per thread."""
    def __init__(self, path):
        self.path, self.local = path, threading.local()
 
    def __getattr__(self, name):
        if not hasattr(self.local, "st"):
            self.local.st = Store(self.path)
        return getattr(self.local.st, name)
 
 
def make_llm(offline):
    if offline:
        return RuleLLM(), "rules (offline)"
    try:
        from tracker.llm import GeminiLLM, DEFAULT_MODEL
        model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
        return GeminiLLM(model=model), model
    except Exception as e:                       # no key or no SDK: still usable
        return RuleLLM(), f"rules (no Gemini: {str(e)[:60]})"
 
 
STORE, IS_DEMO = None, False
LLM, LLM_NAME = None, ""
 
 
def dir_choices():
    return [(f"{d['id']}: {(d['title'] or '')[:80]}", d["id"]) for d in STORE.directions()]
 
 
def to_iso(text, default=None):
    text = (text or "").strip()
    if not text:
        return default or date.today().isoformat()
    ds = find_dates(text)
    if not ds:
        raise gr.Error(f"Could not read a date from '{text}'. Try 2026-03-15 or 'March 2026'.")
    return ds[-1]
 
 
def esc(t):
    return html.escape(t or "")
 
 
# ---------------- ask ----------------
def ask(question, offline):
    if not (question or "").strip():
        raise gr.Error("Type a question first.")
    llm = RuleLLM() if offline else LLM
    r = Agent(STORE, llm).ask(question)
    a = r["answer"]
    md = [a["answer"]]
    if a.get("changes"):
        md.append("\n**Changes**")
        md += [f"- para {c['para_no']} ({c['change_type']}): {c['summary']}" for c in a["changes"]]
    if a.get("citations"):
        md.append("\n**Sources:** " + ", ".join(
            f"dir {c['direction_id']} para {c['para_no']} (version {c['version_date']})" for c in a["citations"]))
    tools = ", ".join(t["tool"] for t in r["tools"]) or "none"
    md.append(f"\n<sub>mode: {r['mode']} | tools: {tools} | LLM calls: {r['llm_calls']}, cache hits: "
              f"{r['cache_hits']}" + (f" | {r['dropped_citations']} invalid citations removed" if r['dropped_citations'] else "")
              + "</sub>")
    return "\n".join(md), r
 
 
# ---------------- rule as of a date ----------------
def as_of(direction_id, when, query):
    d = to_iso(when)
    v = STORE.version_in_force(direction_id, d)
    if not v:
        return f"Direction {direction_id} did not exist on {d}. Nothing was in force."
    until = v["valid_to"] or "still in force"
    out = [f"<div class='ct-card'>On <b>{d}</b> the version in force was <b>{v['version_date']}</b> "
           f"(valid until {until}).</div>"]
    if (query or "").strip():
        hits = search_as_of(STORE, query, d, direction_id, k=5)
        if not hits:
            out.append("<p>No paragraph in that version matches the query.</p>")
        for h in hits:
            out.append(f"<div class='ct-card'><div class='ct-head'>para {esc(h['para_no'])}"
                       f"<span class='ct-tag'>score {h['score']}</span></div>{esc(h['text'][:1500])}</div>")
    return "".join(out)
 
 
# ---------------- diff ----------------
def render_words(c):
    if c["type"] == "added":
        return f"<ins class='ct-ins'>{esc(c['after'])}</ins>"
    if c["type"] == "removed":
        return f"<del class='ct-del'>{esc(c['before'])}</del>"
    parts = []
    for op, t in c.get("words") or words_diff(c["before"], c["after"]):
        t = esc(t)
        parts.append(t if op == "=" else f"<del class='ct-del'>{t}</del>" if op == "-" else f"<ins class='ct-ins'>{t}</ins>")
    return " ".join(parts)
 
 
def diff_html(direction_id, from_when, to_when, show_all):
    f, t = to_iso(from_when), to_iso(to_when)
    d = diff_versions(STORE, direction_id, f, t, include_layout=show_all)
    if d.get("note"):
        return f"<p>{esc(d['note'])}</p>"
    if d["from_version"] == d["to_version"]:
        return f"<p>Both dates fall in the same version ({d['from_version']}): nothing changed.</p>"
    labels = get_labels(STORE, direction_id, d["from_version"], d["to_version"])
    shown, n_fmt = [], 0
    for c in d["changes"]:
        lab = labels.get(c["para_no"]) if c["type"] in ("modified", "renumbered+modified") else None
        if lab and lab["label"] == "formatting":
            n_fmt += 1
            if not show_all:
                continue
        shown.append((c, lab))
    head = (f"<div class='ct-card'>Version <b>{d['from_version']}</b> → <b>{d['to_version']}</b>: "
            f"{len(shown)} changes shown")
    hidden = []
    if d.get("layout_only_hidden"):
        hidden.append(f"{d['layout_only_hidden']} layout-only")
    if n_fmt and not show_all:
        hidden.append(f"{n_fmt} labelled formatting")
    if hidden:
        head += f" ({', '.join(hidden)} hidden)"
    if not labels:
        head += ". No LLM labels for this pair yet: run <code>python -m tracker.cli label</code>"
    out = [head + "</div>"]
    for c, lab in shown:
        no = c["para_no"] or c["old_para_no"]
        if c["type"].startswith("renumbered"):
            no = f"{c['old_para_no']} → {c['para_no']}"
        tag = ""
        if lab:
            cls = "ct-sub" if lab["label"] == "substantive" else "ct-fmt"
            tag = f"<span class='ct-tag {cls}'>{esc(lab['label'])}</span>"
        out.append(f"<div class='ct-card'><div class='ct-head'>para {esc(str(no))}<span class='ct-tag'>"
                   f"{c['type']}</span>{tag}</div>")
        if lab and lab.get("summary"):
            out.append(f"<div><i>{esc(lab['summary'])}</i></div>")
        out.append(f"<div>{render_words(c)}</div>")
        for n in c.get("amendment_notes") or []:
            out.append(f"<div class='ct-note'>RBI note: {esc(n)}</div>")
        out.append("</div>")
    return "".join(out)
 
 
# ---------------- timeline + paragraph history ----------------
def timeline(direction_id, when):
    vs = STORE.versions(direction_id)
    if not vs:
        return "<p>No versions.</p>"
    now = STORE.version_in_force(direction_id, to_iso(when))
    dots = []
    prev = None
    for v in vs:
        n = ""
        if prev:
            d = diff_versions(STORE, direction_id, prev, v["version_date"])
            n = f" · {len(d['changes'])} changes"
        cls = "ct-dot ct-now" if now and now["version_date"] == v["version_date"] else "ct-dot"
        dots.append(f"<span class='{cls}'>{v['version_date']}{n}</span>")
        prev = v["version_date"]
    note = (f"Highlighted: the version in force on {to_iso(when)}." if now
            else f"The direction did not exist on {to_iso(when)}.")
    return f"<div class='ct-tl'>{' → '.join(dots)}</div><p>{note}</p>"
 
 
def para_history(direction_id, para_no):
    para_no = (para_no or "").strip()
    if not para_no:
        raise gr.Error("Type a paragraph number, for example 12.")
    rows = STORE.paragraph_history(direction_id, para_no)
    if not any(r["text"] for r in rows):
        return f"<p>No paragraph {esc(para_no)} in any version.</p>"
    out, prev = [], None
    for r in rows:
        if not r["changed"]:
            out.append(f"<div class='ct-card ct-fmt'><b>{r['version_date']}</b>: unchanged</div>")
            continue
        if r["text"] is None:
            body = "<i>not present in this version</i>"
        elif prev is None:
            body = esc(r["text"])
        else:
            body = render_words({"type": "modified", "before": prev, "after": r["text"]})
        out.append(f"<div class='ct-card'><div class='ct-head'>{r['version_date']}</div>{body}</div>")
        prev = r["text"]
    return "".join(out)
 
 
# ---------------- tax ----------------
def fmt(x):
    """Indian grouping: 18,00,000."""
    sign, x = ("-" if x < 0 else ""), f"{abs(round(x))}"
    head, tail = x[:-3], x[-3:]
    while len(head) > 2:
        tail, head = head[-2:] + "," + tail, head[:-2]
    return f"{sign}₹{head + ',' if head else ''}{tail}"
 
 
def tax(fy, salary_l, other_l, age, d80c, d80d, d80ccd1b, home_int, d80ccd2, hra):
    ded = {k: v * LAKH for k, v in [("80C", d80c), ("80D", d80d), ("80CCD1B", d80ccd1b),
                                    ("home_loan_interest", home_int), ("80CCD2", d80ccd2), ("hra_exempt", hra)] if v}
    r = compare_regimes(TaxInput(fy=fy, salary=salary_l * LAKH, other_income=other_l * LAKH, age=int(age), deductions=ded))
    if "error" in r:
        raise gr.Error(r["error"])
    md = [f"**{r['better'].title()} regime is better** for FY {fy}: you save **{fmt(r['saving'])}**.",
          f"<sub>{esc(r['new']['law'])}</sub>", "", "| Step | New regime | Old regime |", "|---|---:|---:|"]
    new = {s["item"]: s["amount"] for s in r["new"]["steps"]}
    old = {s["item"]: s["amount"] for s in r["old"]["steps"]}
    items = list(old)                       # old regime lists every deduction; add new-only steps before cess
    for k in new:
        if k not in items:
            items.insert(items.index("4% health and education cess"), k)
    for item in items:
        cell = lambda d: fmt(d[item]) if item in d else "–"
        bold = "**" if item == "total tax" else ""
        md.append(f"| {bold}{item}{bold} | {bold}{cell(new)}{bold} | {bold}{cell(old)}{bold} |")
    md.append(f"| effective rate | {r['new']['effective_rate']}% | {r['old']['effective_rate']}% |")
    warns = sorted(set(r["new"]["warnings"] + r["old"]["warnings"]))
    if warns:
        md += ["", "**Notes**"] + [f"- {w}" for w in warns]
    md += ["", "<sub>Learning project, not tax advice. Check with the Income Tax portal before filing.</sub>"]
    return "\n".join(md)
 
 
def itr(total_l, business, presumptive, cap_gains, ltcg_l, houses, nri, foreign, director, unlisted, agri):
    r = which_itr_form(resident=not nri, total_income=total_l * LAKH, has_business=business,
                       presumptive_business=presumptive, has_capital_gains=cap_gains, ltcg_112a=ltcg_l * LAKH,
                       house_properties=int(houses), foreign_assets=foreign, is_director=director,
                       unlisted_shares=unlisted, agri_income=agri)
    return f"### {r['form']}\n" + "\n".join(f"- {x}" for x in r["reasons"])
 
 
# ---------------- UI ----------------
def build():
    dirs = dir_choices()
    first = dirs[0][1]
    versions = STORE.versions(first)
    v_first, v_last = versions[0]["version_date"], versions[-1]["version_date"]
    examples_dir = first
    with gr.Blocks(title="RBI rule change-tracker") as demo:
        gr.Markdown("# RBI rule change-tracker + income tax helper\n"
                    "What did a rule say on a given date, what changed between two dates, and which tax regime "
                    "and ITR form fit you. Every rule, date and number comes from code; Gemini only picks tools and "
                    "writes the answer." + ("\n\n**Demo data:** a synthetic direction (no real RBI database found)." if IS_DEMO else "")
                    + f"\n\n<sub>LLM: {LLM_NAME}. Learning project, not legal or tax advice.</sub>")
        with gr.Tab("Ask"):
            q = gr.Textbox(label="Question", lines=2)
            offline = gr.Checkbox(label="Offline (rules only, no Gemini call)", value=isinstance(LLM, RuleLLM))
            go = gr.Button("Ask", variant="primary")
            out = gr.Markdown()
            with gr.Accordion("Raw result (JSON: tool calls, citations, structured answer)", open=False):
                raw = gr.JSON()
            gr.Examples([[f"What changed in direction {examples_dir} between January and July 2026?"],
                         [f"What did direction {examples_dir} say about the capital conservation buffer in March 2026?"],
                         ["Salary 18 lakh, 80C 1.5 lakh, 80D 25000. Old or new regime for 2025-26?"],
                         ["Which ITR form for salary 12 lakh and one house?"]], inputs=q)
            go.click(ask, [q, offline], [out, raw])
            q.submit(ask, [q, offline], [out, raw])
 
        with gr.Tab("Rule on a date"):
            with gr.Row():
                d1 = gr.Dropdown(dirs, value=first, label="Direction")
                when = gr.Textbox(value=v_last, label="Date (2026-03-15, 'March 2026', ...)")
            query = gr.Textbox(label="Search in that version (optional)", placeholder="capital conservation buffer")
            b1 = gr.Button("Show", variant="primary")
            o1 = gr.HTML()
            b1.click(as_of, [d1, when, query], o1)
 
        with gr.Tab("What changed"):
            with gr.Row():
                d2 = gr.Dropdown(dirs, value=first, label="Direction")
                f2 = gr.Textbox(value=v_first, label="From date")
                t2 = gr.Textbox(value=v_last, label="To date")
            show_all = gr.Checkbox(label="Also show layout-only and formatting changes", value=False)
            b2 = gr.Button("Compare", variant="primary")
            o2 = gr.HTML()
            b2.click(diff_html, [d2, f2, t2, show_all], o2)
 
        with gr.Tab("Timeline"):
            with gr.Row():
                d3 = gr.Dropdown(dirs, value=first, label="Direction")
                w3 = gr.Textbox(value=date.today().isoformat(), label="Highlight version in force on")
            b3 = gr.Button("Show timeline", variant="primary")
            o3 = gr.HTML()
            b3.click(timeline, [d3, w3], o3)
            gr.Markdown("### History of one paragraph")
            p3 = gr.Textbox(label="Paragraph number", placeholder="12")
            b4 = gr.Button("Show history")
            o4 = gr.HTML()
            b4.click(para_history, [d3, p3], o4)
 
        with gr.Tab("Income tax"):
            gr.Markdown("Amounts in **lakh** (1 lakh = ₹1,00,000).")
            with gr.Row():
                fy = gr.Dropdown(sorted(RULES), value="2025-26", label="Financial / tax year")
                sal = gr.Number(12, label="Salary (lakh)")
                oth = gr.Number(0, label="Other income (lakh)")
                age = gr.Number(30, label="Age", precision=0)
            with gr.Row():
                c80 = gr.Number(0, label="80C (lakh)")
                d80 = gr.Number(0, label="80D (lakh)")
                nps = gr.Number(0, label="80CCD(1B) own NPS (lakh)")
            with gr.Row():
                hl = gr.Number(0, label="Home loan interest (lakh)")
                enps = gr.Number(0, label="80CCD(2) employer NPS (lakh)")
                hra = gr.Number(0, label="HRA exempt (lakh)")
            b5 = gr.Button("Compare regimes", variant="primary")
            o5 = gr.Markdown()
            b5.click(tax, [fy, sal, oth, age, c80, d80, nps, hl, enps, hra], o5)
 
            gr.Markdown("### Which ITR form?")
            with gr.Row():
                tot = gr.Number(12, label="Total income (lakh)")
                houses = gr.Number(1, label="House properties", precision=0)
                ltcg = gr.Number(0, label="LTCG u/s 112A (lakh)")
                agri = gr.Number(0, label="Agricultural income (₹)")
            with gr.Row():
                bus = gr.Checkbox(label="Business / profession")
                pres = gr.Checkbox(label="Presumptive (44AD/44ADA)")
                cg = gr.Checkbox(label="Capital gains")
                nri = gr.Checkbox(label="Non-resident")
            with gr.Row():
                fa = gr.Checkbox(label="Foreign assets")
                dirr = gr.Checkbox(label="Company director")
                unl = gr.Checkbox(label="Unlisted shares")
            b6 = gr.Button("Pick form")
            o6 = gr.Markdown()
            b6.click(itr, [tot, bus, pres, cg, ltcg, houses, nri, fa, dirr, unl, agri], o6)
    return demo
 
 
def main():
    global STORE, IS_DEMO, LLM, LLM_NAME
    p = argparse.ArgumentParser()
    p.add_argument("--share", action="store_true", help="public gradio.live link")
    p.add_argument("--offline", action="store_true", help="never call Gemini")
    p.add_argument("--port", type=int, default=7860)
    a = p.parse_args()
    path, IS_DEMO = open_store()
    STORE = ThreadStore(path)
    LLM, LLM_NAME = make_llm(a.offline)
    build().launch(share=a.share, server_port=a.port, css=CSS)
 
 
if __name__ == "__main__":
    main()
 