"""Gradio app handlers on the synthetic demo direction (no network, no API key)."""
import app
from tracker.demo_data import build_demo
from tracker.store import Store
 
 
def setup(tmp_path):
    path = str(tmp_path / "demo.db")
    build_demo(Store(path))
    app.STORE, app.IS_DEMO = app.ThreadStore(path), True
    app.LLM, app.LLM_NAME = app.make_llm(offline=True)
 
 
def test_indian_number_format():
    assert app.fmt(1800000) == "₹18,00,000"
    assert app.fmt(-75000) == "-₹75,000"
    assert app.fmt(999) == "₹999"
 
 
def test_diff_marks_old_and_new_words(tmp_path):
    setup(tmp_path)
    h = app.diff_html(9001, "2025-11-28", "2026-07-01", False)
    assert "<del class='ct-del'>2.5</del>" in h and "<ins class='ct-ins'>3.0</ins>" in h
 
 
def test_as_of_before_the_direction_existed(tmp_path):
    setup(tmp_path)
    assert "did not exist" in app.as_of(9001, "2025-01-01", "")
 
 
def test_timeline_highlights_version_in_force(tmp_path):
    setup(tmp_path)
    assert "ct-now'>2026-01-09" in app.timeline(9001, "March 2026")
 
 
def test_tax_tab_picks_new_regime_at_12_lakh():
    md = app.tax("2025-26", 12, 0, 30, 0, 0, 0, 0, 0, 0)
    assert "New regime is better" in md and "**₹0**" in md
 
 
def test_html_is_escaped(tmp_path):
    setup(tmp_path)
    assert "<script>" not in app.as_of(9001, "2026-07-01", "<script>alert(1)</script>")
 