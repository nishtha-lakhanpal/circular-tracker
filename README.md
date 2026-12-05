# Regulation change-tracker (RBI, SEBI, income tax)

Time-aware RAG over Indian regulations. Ask what a rule said **on a date**, and **what changed** between two dates,
with paragraph-level citations. Includes an income tax calculator (old vs new regime, by financial year) and an
ITR form picker that an LLM calls as tools. Learning project, not legal or tax advice.

## Status: week 2 (week 1 verified on RBI direction 13159: 9 versions, 275 paragraphs)
- `tracker/scrape_rbi.py`  downloads every version of an RBI Master Direction (previous-versions page -> PDFs)
- `tracker/parse.py`       PDF -> numbered paragraphs (filters page numbers, amounts, years, running headers)
- `tracker/store.py`       SQLite version store; each version is in force until the next one
- `tracker/diff.py`        paragraph diff: modified / added / removed / renumbered, with word-level changes
- `tracker/dates.py`       "as of March 2026" -> 2026-03-31, deterministic, before any LLM call
- `tracker/search.py`      BM25 over the paragraphs in force on a date (embeddings come in week 2)
- `tracker/tax.py`         tax calculator, regime comparison, ITR form picker (FY 2024-25, 2025-26, 2026-27)
- `tracker/llm.py`         Gemini wrapper: pinned model, disk cache, quota detection; rule-based fallback
- `tracker/agent.py`       Gemini function calling over 6 tools, Pydantic `Answer` schema, citation check
- `tracker/label.py`       labels each changed paragraph substantive / formatting once, stored in SQLite
- `eval/eval_labels.py`    labeller vs your labels: accuracy, precision / recall, Cohen's kappa
- 49 tests, no API key needed (CI runs them on every push)

## Setup (Windows, PowerShell)
```powershell
cd circular_tracker
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest -q                      # 49 passed
python -m tracker.cli demo               # synthetic direction: as-of lookups, diff, history
python -m tracker.cli tax --salary 1500000 --ded 80C=150000 --ded 80D=25000
```

## Get real RBI data
```powershell
python -m tracker.cli scrape 13159       # capital adequacy direction: lists versions, downloads what it can
# If RBI's PDF server answers with a "verify you are human" page, the scraper saves nothing for that
# version and writes the links to data\raw\13159\MISSING.txt. Open them in your browser, save the PDFs
# (keep RBI's file names), then:
python -m tracker.cli import-pdfs $HOME\Downloads
python -m tracker.cli ingest             # parse data/raw/* into data/tracker.db
python -m tracker.cli list
python -m tracker.cli versions 13159
python -m tracker.cli asof "capital conservation buffer" --date "March 2026" --direction 13159
python -m tracker.cli diff 13159 2026-01-01 2026-07-01
python -m tracker.cli history 13159 5
```
Direction ids are the `id=` number in RBI Master Direction URLs. Pick 10 to 15 with the most versions.

## Week 2: Gemini
Create `.env` in the project folder with one line: `GEMINI_API_KEY=your-key` (never commit it).
```powershell
python -m tracker.cli label 13159 --from 2026-01-01 --to 2026-07-01   # ~14 calls, once; cached
python eval/eval_labels.py                 # Gemini labeller vs eval/change_gold.csv
python eval/eval_labels.py --offline       # no-LLM baseline for comparison
python -m tracker.cli diff 13159 2026-01-01 2026-07-01     # formatting-only changes now hidden
python -m tracker.cli ask "What was the capital conservation buffer as of March 2026 in direction 13159?"
python -m tracker.cli ask "What changed in direction 13159 between January and July 2026?"
python -m tracker.cli ask "Salary 18 lakh, 80C 1.5 lakh. Old or new regime for 2025-26?"
python -m tracker.cli ask "..." --offline  # same pipeline, rule-based, zero API calls
```
Set `GEMINI_MODEL` to pin another model. If the daily quota runs out, `ask` answers in rule mode and says so,
and `label` stops cleanly: run it again later and it continues where it stopped.

## Design notes
- The unit of storage is a numbered paragraph at a version date. Diffs, as-of retrieval and citations all follow from that.
- Everything except the final written answer is local and deterministic, so the Gemini free-tier quota only limits the answer step.
- Tax rules are data with a validity window, the same idea as RBI versions. The LLM never does arithmetic.
