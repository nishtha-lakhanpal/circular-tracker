"""
The question-answering agent.
 
1. Dates in the question are parsed deterministically (dates.py) and handed to the model as facts.
2. Gemini picks tools by function calling (up to MAX_STEPS rounds). Tools are plain Python over the version store
   and the tax calculator, so every number in an answer comes from code, not from the model.
3. A final call returns an Answer (Pydantic schema, JSON mode) built only from the tool results.
4. Citations are checked against the store; any that don't exist in that version are dropped and counted.
If the quota runs out at any step, RuleLLM finishes the job from the same tool results (answer says so).
"""
 
import json
import re
from datetime import date
from typing import List, Optional
 
from pydantic import BaseModel, Field
 
from .dates import date_range, find_dates, parse_as_of
from .diff import diff_versions
from .search import search_as_of
from .tax import TaxInput, calculate_tax, compare_regimes, which_itr_form
 
MAX_STEPS = 4
LABELLED = ("modified", "renumbered+modified")   # change types the labeller looks at
LAKH = 100_000
 
 
# ---------------- answer schema (structured output) ----------------
class Citation(BaseModel):
    direction_id: int
    para_no: str
    version_date: str = Field(description="YYYY-MM-DD of the version the paragraph comes from")
 
 
class ChangeItem(BaseModel):
    para_no: str
    change_type: str = Field(description="added, removed, modified, renumbered")
    summary: str = Field(description="one sentence: what the rule said before and what it says now")
 
 
class Answer(BaseModel):
    answer: str = Field(description="2-6 sentences, plain English, only facts from the tool results")
    as_of: Optional[str] = Field(None, description="the date the answer applies to, YYYY-MM-DD")
    citations: List[Citation] = []
    changes: List[ChangeItem] = []
    abstained: bool = Field(False, description="true if the tools returned nothing that answers the question")
 
 
# ---------------- tools ----------------
TOOLS = [
    {"name": "search_rules",
     "description": "Search regulation paragraphs that were in force on a date. Returns paragraph text, "
                    "direction id, paragraph number, version date and source URL.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "keywords, e.g. 'capital conservation buffer'"},
         "as_of": {"type": "string", "description": "YYYY-MM-DD; today if the user gave no date"},
         "direction_id": {"type": "integer", "description": "optional, limit to one direction"}},
         "required": ["query", "as_of"]}},
    {"name": "diff_versions",
     "description": "What changed in one direction between the versions in force on two dates: "
                    "added / removed / modified paragraphs with the words that changed and RBI's amendment notes.",
     "parameters": {"type": "object", "properties": {
         "direction_id": {"type": "integer"}, "from_date": {"type": "string"}, "to_date": {"type": "string"}},
         "required": ["direction_id", "from_date", "to_date"]}},
    {"name": "paragraph_history",
     "description": "Every version of one paragraph and the dates it changed.",
     "parameters": {"type": "object", "properties": {
         "direction_id": {"type": "integer"}, "para_no": {"type": "string"}},
         "required": ["direction_id", "para_no"]}},
    {"name": "list_directions",
     "description": "All directions in the database with their ids, titles and version dates.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "compare_tax_regimes",
     "description": "Indian income tax for an individual under the old and new regime for a financial year, "
                    "with each step (deductions, rebate, surcharge, cess). Amounts in rupees.",
     "parameters": {"type": "object", "properties": {
         "fy": {"type": "string", "description": "financial year like 2025-26; 2026-27 is tax year 2026-27"},
         "salary": {"type": "number"}, "other_income": {"type": "number"}, "age": {"type": "integer"},
         "deductions": {"type": "object", "description": "e.g. {\"80C\": 150000, \"80D\": 25000}",
                        "additionalProperties": {"type": "number"}}},
         "required": ["salary"]}},
    {"name": "which_itr_form",
     "description": "Which ITR form an individual should file, with reasons.",
     "parameters": {"type": "object", "properties": {
         "total_income": {"type": "number"}, "resident": {"type": "boolean"}, "has_business": {"type": "boolean"},
         "presumptive_business": {"type": "boolean"}, "has_capital_gains": {"type": "boolean"},
         "ltcg_112a": {"type": "number"}, "house_properties": {"type": "integer"},
         "foreign_assets": {"type": "boolean"}, "is_director": {"type": "boolean"}},
         "required": ["total_income"]}},
]
 
SYSTEM = """You answer questions about Indian regulations (RBI Master Directions) and individual income tax.
Rules:
- Use the tools. Never state a rule, number or date that is not in a tool result.
- For "as of" questions, call search_rules with that date. For "what changed" questions, call diff_versions.
- For tax, call compare_tax_regimes; never do tax arithmetic yourself.
- If the tools return nothing relevant, say you could not find it. Do not guess.
- This is a learning project, not legal or tax advice."""
 
 
def _short(t, n=700):
    return t if len(t or "") <= n else t[:n] + " ..."
 
 
class Toolbox:
    def __init__(self, store, llm=None):
        self.store, self.llm = store, llm
        self.seen = {}     # (direction_id, para_no, version_date) -> True: what the model was shown (for citation checks)
 
    def run(self, name, args):
        try:
            return getattr(self, name)(**args)
        except TypeError as e:
            return {"error": f"bad arguments for {name}: {e}"}
 
    def search_rules(self, query, as_of=None, direction_id=None, k=5):
        as_of = as_of or date.today().isoformat()
        hits = search_as_of(self.store, query, as_of, direction_id, k)
        for h in hits:
            self.seen[(h["direction_id"], h["para_no"], h["version_date"])] = True
        if not hits:
            return {"as_of": as_of, "results": [], "note": "no paragraph in force on that date matches"}
        return {"as_of": as_of, "results": [
            {"direction_id": h["direction_id"], "title": h["title"], "para_no": h["para_no"],
             "version_date": h["version_date"], "in_force_until": h["valid_to"] or "now",
             "source": h["pdf_url"], "text": _short(h["text"])} for h in hits]}
 
    def diff_versions(self, direction_id, from_date, to_date):
        from .label import get_labels, label_pair
        from .llm import QuotaExceeded
        if self.llm is not None and not isinstance(self.llm, RuleLLM):
            try:   # label this version pair once (stored; later questions reuse it at no cost)
                label_pair(self.store, self.llm, int(direction_id), from_date, to_date, getattr(self.llm, "model", "?"))
            except QuotaExceeded:
                pass
        d = diff_versions(self.store, int(direction_id), from_date, to_date)
        labels = get_labels(self.store, int(direction_id), d.get("from_version"), d.get("to_version")) \
            if d.get("to_version") else {}
        out = []
        for c in d["changes"]:
            para = c["para_no"] or c["old_para_no"]
            lab = labels.get(para, {}) if c["type"] in LABELLED else {}
            if lab.get("label") == "formatting" or para == "preamble":
                continue
            if c["para_no"]:
                self.seen[(int(direction_id), c["para_no"], d["to_version"])] = True
            if c["old_para_no"]:
                self.seen[(int(direction_id), c["old_para_no"], d["from_version"])] = True
            out.append({"para_no": para, "type": c["type"], "summary": lab.get("summary"),
                        "words_added": " ".join(c.get("added_words", []))[:300] or None,
                        "words_removed": " ".join(c.get("removed_words", []))[:300] or None,
                        "amendment_notes": c.get("amendment_notes"),
                        "before": _short(c["before"], 400) if not lab.get("summary") else None,
                        "after": _short(c["after"], 400) if not lab.get("summary") else None})
        return {"direction_id": int(direction_id), "from_version": d.get("from_version"),
                "to_version": d.get("to_version"), "note": d.get("note"), "changes": out[:25]}
 
    def paragraph_history(self, direction_id, para_no):
        rows = self.store.paragraph_history(int(direction_id), str(para_no))
        for r in rows:
            if r["text"]:
                self.seen[(int(direction_id), str(para_no), r["version_date"])] = True
        return {"direction_id": int(direction_id), "para_no": str(para_no), "versions": [
            {"version_date": r["version_date"], "changed": r["changed"], "text": _short(r["text"] or "(absent)", 300)}
            for r in rows]}
 
    def list_directions(self):
        return {"directions": [{k: d[k] for k in ("id", "title", "n_versions", "first", "last")}
                               for d in self.store.directions()]}
 
    def compare_tax_regimes(self, salary, fy="2025-26", other_income=0, age=30, deductions=None):
        return compare_regimes(TaxInput(fy=fy, salary=salary, other_income=other_income or 0, age=age or 30,
                                        deductions=deductions or {}))
 
    def which_itr_form(self, total_income, **kw):
        return which_itr_form(total_income=total_income, **kw)
 
 
# ---------------- rule-based LLM (offline, CI, quota fallback) ----------------
AMOUNT_RX = re.compile(r"(?:rs\.?|₹|inr)?\s*(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|l\b|crore|cr\b|k\b)?", re.I)
 
 
def parse_amount(text, after=None):
    """First money amount in text (optionally after a keyword): '15 lakh' -> 1500000, '12,00,000' -> 1200000."""
    if after:
        m = re.search(after, text, re.I)
        text = text[m.end():] if m else ""
    for m in AMOUNT_RX.finditer(text):
        n = float(m[1].replace(",", ""))
        unit = (m[2] or "").lower()
        n *= {"lakh": LAKH, "lac": LAKH, "l": LAKH, "crore": 100 * LAKH, "cr": 100 * LAKH, "k": 1000}.get(unit, 1)
        if n >= 10_000 or unit:
            return n
    return None
 
 
class RuleLLM:
    """Deterministic stand-in for Gemini. Picks one tool by keywords and writes a plain answer from its result.
    Good enough to keep the app useful when the quota is gone, and to test everything without an API key."""
    calls = hits = 0
 
    def chat(self, system, messages, tools):
        q = next(m["text"] for m in messages if m["role"] == "user").split("Question:", 1)[-1]
        if any(m["role"] == "tool" for m in messages):
            return {"text": "done"}
        ql = q.lower()
        dates = find_dates(q)
        today = date.today().isoformat()
        did = re.search(r"\b(?:direction|id)\s*(\d{3,6})\b", ql) or re.search(r"\b(\d{4,5})\b(?!-)", ql)
        did = int(did[1]) if did and not re.fullmatch(r"20\d\d", did[1]) else None
        if re.search(r"\b(tax|itr|regime|80c|salary)\b", ql):
            if "itr" in ql and "tax" not in ql:
                return {"tool_calls": [{"name": "which_itr_form",
                                        "args": {"total_income": parse_amount(q) or 0,
                                                 "has_capital_gains": "capital gain" in ql,
                                                 "has_business": "business" in ql}}]}
            fy = re.search(r"(20\d\d)-(\d\d)", q)
            ded = {}
            for sec in ("80C", "80D", "80CCD1B"):
                v = parse_amount(q, sec)
                if v:
                    ded[sec] = v
            return {"tool_calls": [{"name": "compare_tax_regimes", "args": {
                "salary": parse_amount(q) or 0, "fy": fy[0] if fy else "2025-26", "deductions": ded}}]}
        if re.search(r"\b(change|changed|changes|differ|difference|amend|amended|between)\b", ql) and did:
            frm, to = date_range(q) or ((dates or [today])[0], today)
            return {"tool_calls": [{"name": "diff_versions",
                                    "args": {"direction_id": did, "from_date": frm, "to_date": to}}]}
        para = re.search(r"\bpara(?:graph)?\s*(\d+(?:\.\d+)*)", ql)
        if para and did and "history" in ql:
            return {"tool_calls": [{"name": "paragraph_history", "args": {"direction_id": did, "para_no": para[1]}}]}
        query = re.sub(r"\b(what|was|is|the|as of|as on|on|in|of|rule|for|\d{4}-\d\d-\d\d|" +
                       r"january|february|march|april|may|june|july|august|september|october|november|december|20\d\d)\b",
                       " ", ql)
        args = {"query": query.strip() or q, "as_of": parse_as_of(q) or today}
        if did:
            args["direction_id"] = did
        return {"tool_calls": [{"name": "search_rules", "args": args}]}
 
    def structured(self, prompt, schema, system=None):
        if schema is Answer:
            return answer_from_tools(json.loads(prompt.split("TOOL RESULTS:", 1)[1]))
        from .label import ChangeLabel, rule_label
        if schema is ChangeLabel:
            return rule_label(json.loads(prompt.split("CHANGE:", 1)[1]))
        raise ValueError(f"RuleLLM can't produce {schema.__name__}")
 
 
def answer_from_tools(results):
    """Plain answer straight from tool results (no LLM)."""
    for r in results:
        name, res = r["name"], r["result"]
        if name == "search_rules":
            if not res.get("results"):
                return Answer(answer=f"No rule in force on {res.get('as_of')} matches the question.",
                              as_of=res.get("as_of"), abstained=True)
            top = res["results"][0]
            return Answer(answer=f"As of {res['as_of']}, paragraph {top['para_no']} of direction {top['direction_id']} "
                                 f"(version dated {top['version_date']}) says: {_short(top['text'], 400)}",
                          as_of=res["as_of"],
                          citations=[Citation(direction_id=x["direction_id"], para_no=x["para_no"],
                                              version_date=x["version_date"]) for x in res["results"][:3]])
        if name == "diff_versions":
            ch = res.get("changes", [])
            if not ch:
                return Answer(answer=res.get("note") or "No changes found between those dates.", abstained=True)
            def summ(c):
                if c.get("summary"):
                    return c["summary"]
                if c["type"] in ("added", "removed"):
                    return f"Paragraph {c['type']}: {_short(c.get('after') or c.get('before') or '', 160)}"
                if c["type"] == "renumbered":
                    return "Same text, new paragraph number."
                return f"words added: {c.get('words_added') or '-'}; removed: {c.get('words_removed') or '-'}"
            items = [ChangeItem(para_no=c["para_no"], change_type=c["type"], summary=summ(c)) for c in ch]
            return Answer(answer=f"{len(ch)} paragraphs changed between the version of {res['from_version']} and "
                                 f"the version of {res['to_version']} of direction {res['direction_id']}.",
                          as_of=res["to_version"], changes=items,
                          citations=[Citation(direction_id=res["direction_id"], para_no=c["para_no"],
                                              version_date=res["to_version"]) for c in ch if c["type"] != "removed"])
        if name == "paragraph_history":
            changed = [v["version_date"] for v in res["versions"] if v["changed"]]
            return Answer(answer=f"Paragraph {res['para_no']} changed in the versions dated {', '.join(changed)}.",
                          citations=[Citation(direction_id=res["direction_id"], para_no=res["para_no"],
                                              version_date=d) for d in changed])
        if name == "compare_tax_regimes":
            if "error" in res:
                return Answer(answer=res["error"], abstained=True)
            n, o = res["new"], res["old"]
            return Answer(answer=f"FY {n['fy']}: tax is Rs {n['total_tax']:,} under the new regime and "
                                 f"Rs {o['total_tax']:,} under the old regime, so the {res['better']} regime saves "
                                 f"Rs {res['saving']:,}. This is not tax advice.")
        if name == "which_itr_form":
            return Answer(answer=f"{res['form']}: {'; '.join(res['reasons'])}. Check incometax.gov.in before filing.")
    return Answer(answer="I could not find anything that answers this.", abstained=True)
 
 
# ---------------- the agent ----------------
class Agent:
    def __init__(self, store, llm, fallback=None):
        self.store, self.llm = store, llm
        self.fallback = fallback or RuleLLM()
 
    def ask(self, question, today=None):
        from .llm import QuotaExceeded
        today = today or date.today().isoformat()
        tools = Toolbox(self.store, self.llm)
        dates = find_dates(question)
        rng = date_range(question)
        user = (f"Today is {today}. Dates in the question (already parsed): {dates or 'none'}."
                + (f" For a 'what changed' question use from_date={rng[0]}, to_date={rng[1]}." if rng else "")
                + f"\nQuestion: {question}")
        messages, results, trace = [{"role": "user", "text": user}], [], []
        mode = "rules (offline)" if isinstance(self.llm, RuleLLM) else "llm"
        llm = self.llm
        for _ in range(MAX_STEPS):
            try:
                step = llm.chat(SYSTEM, messages, TOOLS)
            except QuotaExceeded:
                llm, mode = self.fallback, "rules (LLM quota reached)"
                step = llm.chat(SYSTEM, messages, TOOLS)
            if not step.get("tool_calls"):
                break
            messages.append({"role": "model", "tool_calls": step["tool_calls"], "raw": step.get("raw")})
            out = []
            for c in step["tool_calls"]:
                res = tools.run(c["name"], c["args"])
                trace.append({"tool": c["name"], "args": c["args"]})
                out.append({"name": c["name"], "result": res})
            results += out
            messages.append({"role": "tool", "results": out})
 
        prompt = (f"{user}\n\nWrite the answer using only these tool results. Cite every paragraph you rely on "
                  f"with its direction_id, para_no and version_date exactly as given.\n"
                  f"TOOL RESULTS:{json.dumps(results, ensure_ascii=False, default=str)}")
        try:
            ans = llm.structured(prompt, Answer, system=SYSTEM)
        except QuotaExceeded:
            ans, mode = self.fallback.structured(prompt, Answer), "rules (LLM quota reached)"
 
        diffs = [r for r in results if r["name"] == "diff_versions" and r["result"].get("changes")]
        if diffs:   # the change list comes from the tools (labels + summaries), not from the model's retelling
            ans.changes = answer_from_tools(diffs).changes
 
        valid, dropped = [], 0                  # citation check: must be a paragraph the tools actually returned
        for c in ans.citations:
            if (c.direction_id, c.para_no, c.version_date) in tools.seen:
                valid.append(c)
            else:
                dropped += 1
        ans.citations = valid
        return {"answer": ans.model_dump(), "mode": mode, "tools": trace, "dropped_citations": dropped,
                "llm_calls": getattr(llm, "calls", 0), "cache_hits": getattr(llm, "hits", 0)}
 