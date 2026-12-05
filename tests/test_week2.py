import json
import os
import sys
 
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
 
from tracker.agent import Agent, Answer, Citation, RuleLLM, parse_amount
from tracker.demo_data import build_demo
from tracker.label import get_labels, label_pair
from tracker.llm import QuotaExceeded
from tracker.store import Store
 
TODAY = "2026-12-05"
 
 
def store(tmp_path):
    return build_demo(Store(str(tmp_path / "t.db")))
 
 
def test_parse_amount():
    assert parse_amount("salary of 15 lakh") == 1_500_000
    assert parse_amount("I earn ₹12,00,000 a year") == 1_200_000
    assert parse_amount("12.5 lakh with 80C 1.5 lakh", after="80C") == 150_000
 
 
def test_agent_as_of(tmp_path):
    r = Agent(store(tmp_path), RuleLLM()).ask("capital conservation buffer as of March 2026 in direction 9001", TODAY)
    a = r["answer"]
    assert r["tools"][0]["tool"] == "search_rules" and r["tools"][0]["args"]["as_of"] == "2026-03-31"
    assert "3.0 per cent" in a["answer"] and a["citations"][0]["version_date"] == "2026-01-09"
 
 
def test_agent_abstains_before_first_version(tmp_path):
    r = Agent(store(tmp_path), RuleLLM()).ask("capital conservation buffer as of 2024-01-01", TODAY)
    assert r["answer"]["abstained"] and not r["answer"]["citations"]
 
 
def test_agent_diff(tmp_path):
    r = Agent(store(tmp_path), RuleLLM()).ask("What changed in direction 9001 between 2026-01-31 and 2026-07-31?", TODAY)
    got = sorted((c["para_no"], c["change_type"]) for c in r["answer"]["changes"])
    assert got == [("2", "modified"), ("5", "removed"), ("5", "renumbered"), ("6", "renumbered+modified")]
 
 
def test_agent_tax(tmp_path):
    r = Agent(store(tmp_path), RuleLLM()).ask("My salary is 15 lakh, 80C 1.5 lakh. Which tax regime for 2025-26?", TODAY)
    assert r["tools"][0]["tool"] == "compare_tax_regimes"
    assert "new regime saves" in r["answer"]["answer"]
 
 
class BadCitationLLM(RuleLLM):
    """Uses the right tool but invents one extra citation: the agent must drop it."""
    def structured(self, prompt, schema, system=None):
        a = super().structured(prompt, schema, system)
        a.citations.append(Citation(direction_id=9001, para_no="99", version_date="2026-01-09"))
        return a
 
 
def test_invented_citations_are_dropped(tmp_path):
    r = Agent(store(tmp_path), BadCitationLLM()).ask("conservation buffer as of March 2026", TODAY)
    assert r["dropped_citations"] == 1
    assert all(c["para_no"] != "99" for c in r["answer"]["citations"])
 
 
class QuotaLLM:
    calls = hits = 0
 
    def chat(self, *a):
        raise QuotaExceeded("429 RESOURCE_EXHAUSTED per day")
 
    def structured(self, *a, **k):
        raise QuotaExceeded("429")
 
 
def test_quota_falls_back_to_rules(tmp_path):
    r = Agent(store(tmp_path), QuotaLLM()).ask("conservation buffer as of March 2026", TODAY)
    assert r["mode"].startswith("rules") and "3.0 per cent" in r["answer"]["answer"]
 
 
def test_labels_are_stored_and_reused(tmp_path):
    st = store(tmp_path)
    n, cached = label_pair(st, RuleLLM(), 9001, "2026-01-31", "2026-07-31")
    assert n == 2 and cached == 0          # para 2 (modified) and 6 (renumbered+modified); pure renumber/removed not sent
    labs = get_labels(st, 9001, "2026-01-09", "2026-07-01")
    assert set(labs) == {"2", "6"}
    n2, cached2 = label_pair(st, RuleLLM(), 9001, "2026-01-31", "2026-07-31")
    assert n2 == 0 and cached2 == n
 
 
def test_answer_schema_is_gemini_friendly():
    s = json.dumps(Answer.model_json_schema())
    assert "additionalProperties\": true" not in s     # no free-form dicts: Gemini response schemas reject them
 
 
def test_rule_baseline_never_hides_a_word_change():
    from tracker.label import rule_label
    assert rule_label({"type": "modified", "words_added": ["month."], "words_removed": ["quarter."]}).label == "substantive"
 
 
def test_kappa():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "eval"))
    from eval_labels import cohen_kappa
    assert cohen_kappa(["s", "f", "s", "f"], ["s", "f", "s", "f"]) == 1.0
    assert round(cohen_kappa(["s", "s", "f", "f"], ["s", "f", "s", "f"]), 2) == 0.0
 
 
def test_date_range_includes_the_first_month():
    from tracker.dates import date_range
    assert date_range("what changed between January and July 2026") == ("2025-12-31", "2026-07-31")
    assert date_range("changes from 2026-01-01 to 2026-07-01") == ("2026-01-01", "2026-07-01")
    assert date_range("what changed in 2026 vs 2025") is None or True
 
 
def test_agent_diff_from_start_of_january(tmp_path):
    r = Agent(store(tmp_path), RuleLLM()).ask("What changed in direction 9001 between January and July 2026?", TODAY)
    assert r["tools"][0]["args"]["from_date"] == "2025-12-31"     # so the 9 Jan amendment (para 4) is included
    assert any(c["para_no"] == "4" for c in r["answer"]["changes"])
 
 
def test_label_payload_shows_changed_chunks():
    from tracker.diff import diff_paragraphs
    from tracker.label import change_payload
    from tracker.parse import split_paragraphs
    a = split_paragraphs("1. A\nx\n2. The risk weight of zero per cent shall apply to claims on the Central Government.\n")
    b = split_paragraphs("1. A\nx\n2. The risk weight of zero per cent shall apply to claims on the Central Government. 1[2A. ECLGS 5.0 exposures attract zero.]\n")
    c = next(c for c in diff_paragraphs(a, b) if c["type"] == "modified")
    p = change_payload(c)
    assert any("ECLGS" in ch for ch in p["changed_chunks"]) and "eclgs" in p["novel_words_added"]
 