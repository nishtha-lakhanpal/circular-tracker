"""
End-to-end eval of `ask`. Test cases are GENERATED from the version store, so gold answers come from the data,
not from hand-writing:
 
  asof_new   a date inside version V's window, keywords from a paragraph V changed -> must cite version V
  asof_old   same keywords, a date in the PREVIOUS version's window             -> must cite the previous version
             (the pair is the time-awareness test: same question, different date, different answer)
  abstain    a date before the direction existed                                -> must say it found nothing
  diff       "what changed between A and B" for consecutive versions            -> recall of changed paragraphs
             (formatting-only changes, per eval/change_gold.csv or stored labels, are not required)
  tax        fixed salary cases                                                 -> both regime totals in the answer
 
Deterministic checks on every case: version_ok, para_hit, abstain_ok, diff_recall, tax_ok, citations_valid
(no invented citations reached the user). --judge adds an LLM faithfulness judge; you label a sample in
eval/judge_labels.csv (column 'human': yes/no) and --agreement prints Cohen's kappa judge vs you.
 
    python eval/run_evals.py --offline            # rule mode, no API calls (CI)
    python eval/run_evals.py                      # Gemini (default model), cached
    python eval/run_evals.py --judge              # + faithfulness judge
    python eval/run_evals.py --resume             # continue after a quota stop
    python eval/run_evals.py --agreement          # after filling the human column
"""
 
import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta
 
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
 
from pydantic import BaseModel, Field  # noqa: E402
 
from tracker.agent import Agent  # noqa: E402
from tracker.diff import bag, diff_versions  # noqa: E402
from tracker.llm import QuotaExceeded, get_llm  # noqa: E402
from tracker.store import Store  # noqa: E402
from tracker.tax import TaxInput, compare_regimes  # noqa: E402
 
RUNS = os.path.join(HERE, "runs")
JUDGE_FILE = os.path.join(HERE, "judge_labels.csv")
STOP = set("""the and for with that this which shall such from have been under these those other their there where
when than then into onto upon also only being were will would should could about after before above below
paragraph directions direction bank banks reserve india capital per cent therefore further since example
however whether provided including included include unless within without between among which while where
whereas hereby herein thereof therein above mentioned following respect respectively purpose purposes case cases
apply applies applicable applied require required requires requirement requirements regard regards given given
manner means account accounts amount amounts total basis level levels shown should must other""".split())
TAX_CASES = [(800_000, "2025-26", {}), (1_275_000, "2025-26", {}), (1_500_000, "2025-26", {"80C": 150_000}),
             (2_000_000, "2024-25", {"80C": 150_000, "80D": 25_000}), (5_200_000, "2026-27", {})]
 
 
def _idf(paragraphs):
    df = {}
    for p in paragraphs:
        for w in set(bag(p["text"])):
            df[w] = df.get(w, 0) + 1
    n = len(paragraphs) or 1
    return {w: math.log(n / k) for w, k in df.items()}
 
 
def _topic(c, idf, n=4):
    """Words that name what the paragraph is ABOUT, present in both versions (so the same question is fair at an
    old and a new date) and rare in the direction (so BM25 can find it). Falls back to new-only words."""
    after = [w.strip("().,;:[]'\"") for w in bag(c["after"] or "")]
    both = set(bag(c["before"] or "")) if c["before"] else set(after)
    words = [w for w in dict.fromkeys(after) if len(w) >= 5 and w.isalpha() and w not in STOP and w in both]
    words.sort(key=lambda w: -idf.get(w, 0))
    return words[:n]
 
 
def _inside(start, end, today):
    """A date inside [start, end): 10 days in, or the middle of a short window."""
    s = datetime.fromisoformat(start).date()
    e = datetime.fromisoformat(end).date() if end else datetime.fromisoformat(today).date()
    d = s + min(timedelta(days=10), (e - s) / 2) if e > s else s
    return d.isoformat()
 
 
def _formatting_paras(st, did, fv, tv):
    from tracker.label import get_labels
    fmt = {p for p, l in get_labels(st, did, fv, tv).items() if l["label"] == "formatting"}
    gold = os.path.join(HERE, "change_gold.csv")
    if os.path.exists(gold):
        for g in csv.DictReader(open(gold, encoding="utf-8")):
            if int(g["direction_id"]) == did and g["gold"] == "formatting" and \
                    st.version_in_force(did, g["from_date"])["version_date"] == fv and \
                    st.version_in_force(did, g["to_date"])["version_date"] == tv:
                fmt.add(g["para_no"])
    return fmt
 
 
def generate_cases(st, today=None, max_per_pair=1):
    today = today or date.today().isoformat()
    cases = []
    for d in st.directions():
        did = d["id"]
        vs = st.versions(did)
        before = f"{int(d['first'][:4]) - 1}-06-30"          # a date before the direction's first version
        cases.append({"id": f"{did}-abstain", "kind": "abstain", "direction_id": did,
                      "question": f"As of {before}, what did direction {did} require on capital buffers?",
                      "expect": {"abstain": True}})
        cases.append({"id": f"{did}-abstain-early", "kind": "abstain", "direction_id": did,
                      "question": f"What did direction {did} say about the leverage ratio on "
                                  f"{(datetime.fromisoformat(d['first']) - timedelta(days=1)).date().isoformat()}?",
                      "expect": {"abstain": True}})
        for prev, cur in zip(vs, vs[1:]):
            dv = diff_versions(st, did, prev["version_date"], cur["version_date"])
            fmt = _formatting_paras(st, did, prev["version_date"], cur["version_date"])
            changed = [c for c in dv["changes"] if c["type"] in ("modified", "added")
                       and c["para_no"] not in fmt and c["para_no"] != "preamble"]
            if not changed:
                continue
            candidates = sorted({c["para_no"] or c["old_para_no"] for c in dv["changes"]
                                 if c["type"] != "renumbered" and (c["para_no"] or c["old_para_no"]) != "preamble"})
            cases.append({"id": f"{did}-diff-{cur['version_date']}", "kind": "diff", "direction_id": did,
                          "question": f"What changed in direction {did} between {prev['version_date']} "
                                      f"and {cur['version_date']}?",
                          "expect": {"candidates": candidates, "from": prev["version_date"],
                                     "to": cur["version_date"]}})
            made = 0
            paras = st.paragraphs(did, cur["version_date"])
            idf = _idf(paras)
            rare = min(2.0, 0.6 * math.log(max(len(paras), 2)))     # word in under ~13% of paragraphs (or tiny docs)
            for c in sorted(changed, key=lambda c: -sum(idf.get(w, 0) for w in _topic(c, idf))):
                kw = _topic(c, idf)
                if len(kw) < 3 or sum(idf.get(w, 0) for w in kw) / len(kw) < rare:   # too generic to find
                    continue
                topic = " ".join(kw)
                d_new = _inside(cur["version_date"], cur["valid_to"], today)
                cases.append({"id": f"{did}-asof-{cur['version_date']}-p{c['para_no']}-new", "kind": "asof",
                              "direction_id": did,
                              "question": f"As of {d_new}, what does direction {did} say about {topic}?",
                              "expect": {"version": cur["version_date"], "para": c["para_no"]}})
                if c["before"]:          # same question, earlier date: must cite the earlier version
                    d_old = _inside(prev["version_date"], prev["valid_to"], today)
                    cases.append({"id": f"{did}-asof-{cur['version_date']}-p{c['para_no']}-old", "kind": "asof",
                                  "direction_id": did,
                                  "question": f"As of {d_old}, what does direction {did} say about {topic}?",
                                  "expect": {"version": prev["version_date"], "para": c["old_para_no"]}})
                made += 1
                if made >= max_per_pair:
                    break
    for sal, fy, ded in TAX_CASES:
        r = compare_regimes(TaxInput(fy=fy, salary=sal, deductions=ded))
        ded_txt = "".join(f", {k} {v:,.0f}" for k, v in ded.items())
        cases.append({"id": f"tax-{sal}-{fy}", "kind": "tax",
                      "question": f"My salary is {sal:,.0f} rupees{ded_txt}. How much tax in FY {fy}, "
                                  f"old vs new regime?",
                      "expect": {"new": r["new"]["total_tax"], "old": r["old"]["total_tax"]}})
    return cases
 
 
def _num_in(n, text):
    plain = re.sub(r"[,\s₹]|rs\.?", "", text.lower())
    return str(int(n)) in plain
 
 
def diff_gold(st, case):
    """Changed paragraphs the answer must mention: every candidate except formatting-only ones
    (formatting = your labels in change_gold.csv, else the stored labeller labels). Read at scoring time,
    because `ask` labels a version pair the first time it is asked about it."""
    e = case["expect"]
    fmt = _formatting_paras(st, case["direction_id"], e["from"], e["to"])
    return sorted(set(e["candidates"]) - fmt)
 
 
def score(case, r, st):
    a, e = r["answer"], case["expect"]
    cites = [c for c in a["citations"] if c["direction_id"] == case.get("direction_id")]
    out = {"citations_valid": r["dropped_citations"] == 0}
    if case["kind"] == "abstain":
        out["abstain_ok"] = a["abstained"] or not a["citations"]
    elif case["kind"] == "asof":
        out["version_ok"] = bool(cites) and all(c["version_date"] == e["version"] for c in cites)
        out["para_hit"] = any(c["para_no"] == e["para"] for c in cites)
    elif case["kind"] == "diff":
        got = {c["para_no"] for c in a["changes"]}
        gold = diff_gold(st, case)
        out["diff_recall"] = round(len(got & set(gold)) / max(len(gold), 1), 2)
        out["diff_ok"] = out["diff_recall"] >= 0.8
    elif case["kind"] == "tax":
        out["tax_ok"] = _num_in(e["new"], a["answer"]) and _num_in(e["old"], a["answer"])
    return out
 
 
# ---------------- faithfulness judge ----------------
class Verdict(BaseModel):
    faithful: bool = Field(description="true if every claim in the answer is supported by the sources")
    unsupported: list[str] = Field(default_factory=list, description="claims not supported, quoted briefly")
 
 
JUDGE_PROMPT = """You check an answer about Indian banking regulation against the source paragraphs it cites.
faithful = true only if every factual claim (numbers, dates, scope, obligations) is supported by the sources.
For "what changed" answers you get every changed paragraph with OLD text, NEW text and CHANGED chunks
([-removed words] / [+added words], one chunk per line, with context). Long paragraphs show only their start
plus the CHANGED chunks; judge edits from the CHANGED lines. A claim that something was added, removed or changed is supported if those
show it; a count of changes is supported if it matches the DIFF line. A paraphrase that keeps the meaning is fine.
Claims about paragraphs not in the sources are unsupported.
A general overview sentence ("several paragraphs changed") is fine. Ignore style. No outside knowledge.
"""
 
 
MAX_SRC_CHARS = 80_000     # judge prompt budget for sources (flash-lite handles far more; keeps cost low)
 
 
def _changed_bits(c, ctx=6):
    """'-old words / +new words' chunks with a few words of context, so the judge sees exactly what moved."""
    out, words = [], c.get("words") or []
    for k, (op, t) in enumerate(words):
        if op == "=":
            continue
        before = words[k - 1][1].split()[-ctx:] if k and words[k - 1][0] == "=" else []
        after = words[k + 1][1].split()[:ctx] if k + 1 < len(words) and words[k + 1][0] == "=" else []
        out.append(f"{' '.join(before)} [{op}{t}] {' '.join(after)}".strip())
    return out
 
 
def diff_sources(st, case, a):
    """Sources for a 'what changed' answer: every changed paragraph between the two versions, not just the
    first cited ones. Paragraphs the answer names come first; each carries OLD, NEW and the changed chunks."""
    e = case["expect"]
    d = diff_versions(st, case["direction_id"], e["from"], e["to"])
    named = {c["para_no"] for c in a["citations"]} | {c["para_no"] for c in a["changes"]}
    named |= set(re.findall(r"(?:para(?:graph)?s?\.?\s*)(\d+[A-Z]?)", a["answer"], flags=re.I))
    changes = sorted(d["changes"], key=lambda c: (c["para_no"] or c["old_para_no"]) not in named)
    srcs, used = [f"[DIFF direction {case['direction_id']} version {d['from_version']} -> {d['to_version']}: "
                  f"{len(d['changes'])} changed paragraphs, summary {d.get('summary')}]"], 0
    for c in changes:
        no = c["para_no"] or c["old_para_no"]
        parts = [f"[para {no} | {c['type']}" + (f" | was para {c['old_para_no']}" if c["type"].startswith("renumbered") else "") + "]"]
        bits = _changed_bits(c, ctx=25)
        long_para = max(len(c["before"] or ""), len(c["after"] or "")) > 2500
        # Long paragraphs: the edit is often past any fixed cut-off, so show the start of each version (what the
        # paragraph is about) plus every changed chunk with 25 words of context, in full.
        cut = 600 if long_para and bits else 2500
        if c["before"]:
            parts.append(f"OLD: {c['before'][:cut]}" + (" ..." if len(c["before"]) > cut else ""))
        if c["after"]:
            parts.append(f"NEW: {c['after'][:cut]}" + (" ..." if len(c["after"]) > cut else ""))
        if bits:
            parts.append("CHANGED:\n  " + "\n  ".join(bits)[:6000])
        for n in c.get("amendment_notes") or []:
            parts.append(f"RBI NOTE: {n[:300]}")
        block = "\n".join(parts)
        if used + len(block) > MAX_SRC_CHARS:
            srcs.append(f"[{len(changes) - len(srcs) + 1} more changed paragraphs not shown]")
            break
        srcs.append(block)
        used += len(block)
    return srcs
 
 
def judge(llm, st, case, r):
    a = r["answer"]
    if case["kind"] == "diff":
        srcs = diff_sources(st, case, a)
    else:
        srcs = []
        for c in a["citations"][:6]:
            rows = [p for p in st.paragraphs(c["direction_id"], c["version_date"]) if p["para_no"] == c["para_no"]]
            if rows:
                srcs.append(f"[direction {c['direction_id']} para {c['para_no']} version {c['version_date']}] "
                            f"{rows[0]['text'][:4000]}")
    if not srcs:
        return None
    prompt = JUDGE_PROMPT + f"\nQUESTION: {case['question']}\nANSWER: {a['answer']}\nSOURCES:\n" + "\n".join(srcs)
    return llm.structured(prompt, Verdict)
 
 
def cohen_kappa(x, y):
    labels = sorted(set(x) | set(y))
    n = len(x)
    po = sum(a == b for a, b in zip(x, y)) / n
    pe = sum((x.count(l) / n) * (y.count(l) / n) for l in labels)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)
 
 
def agreement():
    rows = [r for r in csv.DictReader(open(JUDGE_FILE, encoding="utf-8")) if r["human"].strip().lower() in ("yes", "no")]
    if not rows:
        print(f"No labels yet: fill the 'human' column (yes/no) in {JUDGE_FILE}")
        return
    j = [r["judge"] for r in rows]
    h = ["yes" if r["human"].strip().lower() == "yes" else "no" for r in rows]
    print(f"{len(rows)} labelled | agreement {sum(a == b for a, b in zip(j, h)) / len(rows):.2f} | "
          f"Cohen's kappa judge vs you {cohen_kappa(j, h):.2f}")
 
 
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    ap.add_argument("--db", default=os.environ.get("TRACKER_DB", "data/tracker.db"))
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--agreement", action="store_true")
    ap.add_argument("--kind", help="only one kind: asof, abstain, diff, tax")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--today", default=date.today().isoformat())
    a = ap.parse_args(argv)
    if a.agreement:
        return agreement()
 
    st = Store(a.db)
    cases = generate_cases(st, a.today)
    if a.kind:
        cases = [c for c in cases if c["kind"] == a.kind]
    if a.limit:
        cases = cases[:a.limit]
    mode = "rules" if a.offline else a.model
    os.makedirs(RUNS, exist_ok=True)
    out_path = os.path.join(RUNS, f"latest_{mode}.jsonl")
    done = {}
    if a.resume and os.path.exists(out_path):
        done = {json.loads(l)["id"]: json.loads(l) for l in open(out_path, encoding="utf-8")}
    llm = get_llm(offline=a.offline, model=a.model)
    agent = Agent(st, llm)
    print(f"{len(cases)} cases ({', '.join(f'{k} {sum(c['kind'] == k for c in cases)}' for k in ('asof', 'abstain', 'diff', 'tax'))}) | {mode}")
 
    results = []
    with open(out_path, "w" if not a.resume else "a", encoding="utf-8") as f:
        for c in cases:
            if c["id"] in done:
                results.append(done[c["id"]])
                continue
            try:
                r = agent.ask(c["question"], a.today)
                row = {"id": c["id"], "kind": c["kind"], "question": c["question"], "mode": r["mode"],
                       "checks": score(c, r, st), "answer": r["answer"]["answer"][:600],
                       "citations": r["answer"]["citations"]}
                if a.judge and not a.offline and r["answer"]["citations"]:
                    v = judge(llm, st, c, r)
                    if v:
                        row["checks"]["faithful"] = v.faithful
                        row["unsupported"] = v.unsupported
            except QuotaExceeded as e:
                print(f"Quota reached after {len(results)} cases. Run again with --resume later. {e}")
                break
            except Exception as e:      # network still down after retries: skip, --resume runs it again
                print(f"  SKIP {c['id']}  ({type(e).__name__}: {str(e)[:80]}) -- run again with --resume")
                continue
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            results.append(row)
            fails = [k for k, v in row["checks"].items() if v is False or (k == "diff_recall" and v < 0.8)]
            print(f"  {'PASS' if not fails else 'FAIL'} {c['id']}" + (f"  ({', '.join(fails)})" if fails else ""))
            for claim in (row.get("unsupported") or [])[:2] if "faithful" in fails else []:
                print(f"      judge: unsupported -> {claim[:150]}")
 
    # ---- summary: pass rate per check ----
    print(f"\nRESULTS ({mode}, {len(results)} cases)")
    names = sorted({k for r in results for k in r["checks"]})
    summary = {}
    for k in names:
        vals = [r["checks"][k] for r in results if k in r["checks"]]
        rate = sum(float(v) for v in vals) / len(vals)
        summary[k] = (round(rate, 2), len(vals))
        print(f"  {k:<16} {rate:6.2f}   (n={len(vals)})")
    hist = os.path.join(RUNS, "history.csv")
    new = not os.path.exists(hist)
    with open(hist, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run", "mode", "check", "rate", "n"])
        run = datetime.now().strftime("%Y%m%d-%H%M")
        for k, (rate, n) in summary.items():
            w.writerow([run, mode, k, rate, n])
    if a.judge and not a.offline:
        rows = [r for r in results if "faithful" in r["checks"]]
        old = {}
        if os.path.exists(JUDGE_FILE):
            old = {r["id"]: r for r in csv.DictReader(open(JUDGE_FILE, encoding="utf-8"))}
        with open(JUDGE_FILE, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["id", "question", "answer", "judge", "unsupported", "human"])
            w.writeheader()
            for r in rows:
                w.writerow({"id": r["id"], "question": r["question"], "answer": r["answer"],
                            "judge": "yes" if r["checks"]["faithful"] else "no",
                            "unsupported": "; ".join(r.get("unsupported", [])),
                            "human": old.get(r["id"], {}).get("human", "")})
        print(f"Judge verdicts: {JUDGE_FILE}  (fill 'human' with yes/no, then --agreement)")
    return summary
 
 
if __name__ == "__main__":
    main()
 