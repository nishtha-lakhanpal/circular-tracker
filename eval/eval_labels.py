"""
How well does the change labeller agree with your own labels?
 
    python eval/eval_labels.py                 # Gemini labels (runs `label` for the gold pairs first; cached)
    python eval/eval_labels.py --offline       # the no-LLM rule baseline, for comparison
    python eval/eval_labels.py --model gemini-3.5-flash   # compare models
Prints accuracy, precision / recall for "substantive" (missing a real change is the costly error),
and Cohen's kappa between the labeller and you. Rows go to eval/label_results_<mode>.csv.
Add rows to eval/change_gold.csv as you label more directions.
"""
 
import argparse
import csv
import os
import sys
 
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
 
from tracker.label import get_labels, label_pair  # noqa: E402
from tracker.llm import QuotaExceeded, get_llm  # noqa: E402
from tracker.store import Store  # noqa: E402
 
 
def cohen_kappa(a, b):
    labels = sorted(set(a) | set(b))
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    pe = sum((a.count(l) / n) * (b.count(l) / n) for l in labels)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)
 
 
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    ap.add_argument("--db", default=os.environ.get("TRACKER_DB", "data/tracker.db"))
    a = ap.parse_args()
    gold = list(csv.DictReader(open(os.path.join(HERE, "change_gold.csv"), encoding="utf-8")))
    mode = "rules" if a.offline else a.model
    # Always label into a throwaway copy, so every model (and the rule baseline) starts from zero labels.
    # Gemini responses are cached on disk, so re-running the same model and prompt costs no calls.
    import shutil
    import tempfile
    db = os.path.join(tempfile.mkdtemp(), "eval.db")
    shutil.copyfile(a.db, db)
    st = Store(db)
    st.db.execute("DROP TABLE IF EXISTS change_labels")
    llm = get_llm(offline=a.offline, model=a.model)
    pairs = sorted({(int(g["direction_id"]), g["from_date"], g["to_date"]) for g in gold})
    try:
        for d, f, t in pairs:
            label_pair(st, llm, d, f, t, mode)
    except QuotaExceeded as e:
        print(f"Quota reached; scoring what is labelled so far. {e}")
 
    rows, y_true, y_pred = [], [], []
    for d, f, t in pairs:
        fv, tv = st.version_in_force(d, f), st.version_in_force(d, t)
        labels = get_labels(st, d, fv["version_date"], tv["version_date"]) if fv and tv else {}
        for g in [g for g in gold if (int(g["direction_id"]), g["from_date"], g["to_date"]) == (d, f, t)]:
            pred = labels.get(g["para_no"], {}).get("label", "formatting (hidden by diff)")
            pred_simple = "substantive" if pred == "substantive" else "formatting"
            rows.append({**g, "pred": pred, "summary": labels.get(g["para_no"], {}).get("summary", ""),
                         "correct": pred_simple == g["gold"]})
            y_true.append(g["gold"])
            y_pred.append(pred_simple)
 
    tp = sum(t == p == "substantive" for t, p in zip(y_true, y_pred))
    fp = sum(t == "formatting" and p == "substantive" for t, p in zip(y_true, y_pred))
    fn = sum(t == "substantive" and p == "formatting" for t, p in zip(y_true, y_pred))
    acc = sum(t == p for t, p in zip(y_true, y_pred)) / len(y_true)
    print(f"\nLabeller: {mode}   cases: {len(y_true)}")
    print(f"accuracy {acc:.2f} | substantive precision {tp / max(tp + fp, 1):.2f} recall {tp / max(tp + fn, 1):.2f}"
          f" | Cohen's kappa vs you {cohen_kappa(y_true, y_pred):.2f}")
    for r in rows:
        if not r["correct"]:
            print(f"  MISS para {r['para_no']}: you said {r['gold']}, labeller said {r['pred']}  ({r['why']})")
    out = os.path.join(HERE, f"label_results_{mode.replace('/', '_')}.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"rows: {out}")
 
 
if __name__ == "__main__":
    main()
 