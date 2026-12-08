import os
import sys
 
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "eval"))
 
from run_evals import generate_cases, main  # noqa: E402
from tracker.demo_data import build_demo  # noqa: E402
from tracker.parse import split_paragraphs  # noqa: E402
from tracker.store import Store  # noqa: E402
 
OLD = """1. Short title
These Directions are called the Demo Directions.
2. Pledged shares
A bank may accept pledged equity shares as collateral subject to a haircut of forty percent.
3. Reporting
Banks report quarterly.
"""
NEW = OLD.replace("A bank may accept pledged equity shares as collateral subject to a haircut of forty percent.",
                  "A bank may accept pledged equity shares and sovereign gold bonds as eligible collateral, "
                  "valued daily, subject to a haircut of fifty percent.")
 
 
def test_offline_eval_passes_on_demo(tmp_path, monkeypatch):
    db = str(tmp_path / "d.db")
    build_demo(Store(db))
    monkeypatch.chdir(tmp_path)
    summary = main(["--offline", "--db", db, "--today", "2026-12-05"])
    assert summary and all(rate == 1.0 for rate, n in summary.values())
 
 
def test_old_and_new_date_cases_expect_different_versions(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    st.add_version(7001, "2026-01-01", split_paragraphs(OLD), title="Demo")
    st.add_version(7001, "2026-04-01", split_paragraphs(NEW), title="Demo")
    cases = [c for c in generate_cases(st, "2026-12-05") if c["kind"] == "asof"]
    by = {c["id"].rsplit("-", 1)[1]: c for c in cases}
    assert by["new"]["expect"]["version"] == "2026-04-01" and by["old"]["expect"]["version"] == "2026-01-01"
    assert "2026-01-" in by["old"]["question"] and "2026-04-" in by["new"]["question"]
    import run_evals
    from tracker.agent import Agent, RuleLLM
    for c in cases:
        r = Agent(st, RuleLLM()).ask(c["question"], "2026-12-05")
        assert run_evals.score(c, r, st)["version_ok"], c["question"]
 
 
def test_judge_sees_every_changed_paragraph_with_old_and_new(tmp_path):
    import run_evals
    st = build_demo(Store(str(tmp_path / "d.db")))
    case = [c for c in generate_cases(st, "2026-12-05") if c["kind"] == "diff"][-1]
    srcs = "\n".join(run_evals.diff_sources(st, case, {"citations": [], "changes": [], "answer": ""}))
    assert "[para 2 | modified]" in srcs and "[para 5 | removed]" in srcs and "was para 7" in srcs
    assert "OLD:" in srcs and "NEW:" in srcs and "[-quarter.]" in srcs and "[+month.]" in srcs
 
 
def test_asof_topic_words_exist_in_both_versions(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    st.add_version(7001, "2026-01-01", split_paragraphs(OLD), title="Demo")
    st.add_version(7001, "2026-04-01", split_paragraphs(NEW), title="Demo")
    old_case = next(c for c in generate_cases(st, "2026-12-05") if c["id"].endswith("-old"))
    topic = old_case["question"].split("say about ")[1].rstrip("?").split()
    assert topic and all(w in OLD.lower() for w in topic)
 