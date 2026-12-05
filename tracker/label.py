"""
Label each changed paragraph as substantive (the rule changed) or formatting (PDF extraction, footnote numbers,
table layout), with a one-line summary. Labels are made once per (direction, version pair, paragraph),
stored in SQLite, and reused by the agent and the app, so questions never spend quota on this.
 
    python -m tracker.cli label 13159                       # every consecutive version pair
    python -m tracker.cli label 13159 --from 2026-01-01 --to 2026-07-01
Stops cleanly on a quota error; run the same command again tomorrow to continue.
"""
 
from typing import Literal
 
from pydantic import BaseModel, Field
 
from .diff import diff_versions
 
SCHEMA = """
CREATE TABLE IF NOT EXISTS change_labels (
    direction_id INTEGER, from_version TEXT, to_version TEXT, para_no TEXT,
    label TEXT, summary TEXT, model TEXT,
    PRIMARY KEY (direction_id, from_version, to_version, para_no));
"""
 
PROMPT = """You compare two versions of one paragraph of an RBI Master Direction, extracted from PDFs.
Decide if the RULE changed (substantive) or only the extraction/formatting changed (formatting).
 
formatting = footnote numbers renumbered, words or table cells in a different order, table headers repeated
or moved, spacing/hyphenation, page furniture. The obligations, numbers and scope are the same.
substantive = any number, threshold, date, scope, condition or obligation is added, removed or different,
or text is deleted/inserted by RBI (often marked [Deleted], [***], or with an amendment note).
 
Clues:
- "changed_chunks" shows exactly which words were removed (-) and added (+). Read those, not the whole text.
- A whole new sentence, clause, condition, sub-paragraph (e.g. "34A.") or list item = substantive, even if it
  starts with a footnote number like "1[" or "10".
- "novel_words_added" are words that do not appear anywhere in the old text (and vice versa). Several novel
  content words = new wording = almost always substantive. Words that only moved or repeat = formatting.
- When unsure, answer substantive: hiding a real rule change is worse than showing a formatting one.
 
If substantive, summary = one plain sentence: what it said before and what it says now.
If formatting, summary = "No change to the rule."
 
CHANGE:"""
 
 
class ChangeLabel(BaseModel):
    label: Literal["substantive", "formatting"]
    summary: str = Field(description="one sentence")
 
 
def rule_label(change):
    """No-LLM baseline. Deliberately cautious: anything the diff still shows is called substantive,
    because hiding a real rule change is worse than showing a formatting one."""
    added, removed = change.get("words_added") or [], change.get("words_removed") or []
    if not added and not removed and change.get("type") in ("modified", "renumbered+modified"):
        return ChangeLabel(label="formatting", summary="No change to the rule.")
    return ChangeLabel(label="substantive",
                       summary=f"Words added: {' '.join(added)[:120] or '-'}; removed: {' '.join(removed)[:120] or '-'}.")
 
 
def _ensure(store):
    store.db.executescript(SCHEMA)
 
 
def get_labels(store, direction_id, from_version, to_version):
    _ensure(store)
    rows = store.db.execute("SELECT para_no, label, summary, model FROM change_labels WHERE direction_id=? AND "
                            "from_version=? AND to_version=?", (direction_id, from_version, to_version))
    return {r["para_no"]: dict(r) for r in rows}
 
 
def change_payload(c):
    from .diff import bag
    before, after = c["before"] or "", c["after"] or ""
    chunks, ctx = [], ""
    for op, txt in c.get("words") or []:
        if op == "=":
            ctx = txt
            continue
        chunks.append(f"...{' '.join(ctx.split()[-8:])} [{op}{txt[:600]}]")
    old_b, new_b = bag(before), bag(after)
    return {"para_no": c["para_no"] or c["old_para_no"], "type": c["type"],
            "amendment_notes": c.get("amendment_notes"),
            "changed_chunks": chunks[:30],
            "novel_words_added": sorted(set(new_b) - set(old_b))[:60],
            "novel_words_removed": sorted(set(old_b) - set(new_b))[:60],
            "before_start": before[:600], "after_start": after[:600]}
 
 
def label_pair(store, llm, direction_id, from_date, to_date, model_name=None):
    """Label every changed paragraph between two versions. Returns (n_new, n_cached). Raises QuotaExceeded."""
    import json
    model_name = model_name or getattr(llm, "model", "rules")
    _ensure(store)
    d = diff_versions(store, direction_id, from_date, to_date, include_layout=False)
    if not d.get("to_version"):
        return 0, 0
    have = get_labels(store, direction_id, d["from_version"], d["to_version"])
    new = 0
    for c in d["changes"]:
        if c["type"] not in ("modified", "renumbered+modified") or c["para_no"] == "preamble":
            continue                   # skip preamble (title, date, contents); added/removed are substantive, pure renumbering is not
        para = c["para_no"]
        if para in have:
            continue
        payload = change_payload(c)
        lab = llm.structured(PROMPT + json.dumps(payload, ensure_ascii=False), ChangeLabel)
        store.db.execute("INSERT OR REPLACE INTO change_labels VALUES (?,?,?,?,?,?,?)",
                         (direction_id, d["from_version"], d["to_version"], para, lab.label, lab.summary, model_name))
        store.db.commit()
        new += 1
        print(f"  {d['from_version']} -> {d['to_version']} para {para}: {lab.label}")
    return new, len(have)
 
 
def label_direction(store, llm, direction_id, model_name=None):
    vs = [v["version_date"] for v in store.versions(direction_id)]
    total = 0
    for a, b in zip(vs, vs[1:]):
        n, _ = label_pair(store, llm, direction_id, a, b, model_name)
        total += n
    return total
 