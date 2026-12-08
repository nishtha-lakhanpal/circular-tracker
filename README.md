# Regulation change-tracker: time-aware RAG over RBI Master Directions + income tax tools

![tests](https://github.com/nishtha-lakhanpal/circular-tracker/actions/workflows/tests.yml/badge.svg)

Ask what an Indian banking rule said **on a given date**, and **what changed** between two dates, with
paragraph-level citations. Ask for your income tax under the old and new regime, and which ITR form to file.
The LLM (Gemini) chooses tools and writes the answer; every rule, number and date comes from code.

> Learning project, not legal or tax advice.

![demo](docs/demo.gif)

```text
> What changed in direction 13159 between January and July 2026?
Between January and July 2026, direction 13159 underwent several modifications ...
  - para 12 (modified): introduces quarterly audit or limited review requirements for eligible profit ...
  - para 21 (modified): Investment Fluctuation Reserve removed from Tier 2 capital.
  - para 34 (modified): new paragraph 34A, zero risk weight for exposures guaranteed under ECLGS 5.0.
  - para 194 (modified): maturity threshold for Zone 2 changed from 9.6 to 10.6 years.
  ...
[mode: llm | tools: diff_versions | LLM calls: 8, cache hits: 11 | 1 invalid citations removed]
```

## Why it is interesting
- **Time-aware retrieval.** RBI folded about 9,000 circulars into 244 Master Directions on 28 Nov 2025 and has
  amended them many times since. Each version is stored with the dates it was in force, so "as of March 2026"
  returns the March text, not today's.
- **Version diffs on messy PDFs.** Paragraph-level diff that separates real amendments from PDF extraction
  noise (renumbered footnotes, table cells in a different order, headers moving across paragraphs):
  29 flagged paragraphs down to 14 by rules, then an LLM labeller for the rest.
- **Tool use + structured output.** Gemini function calling over 6 tools; the final answer is a Pydantic
  schema with citations, and citations the tools never returned are removed before the user sees them.
- **Built for a free-tier quota.** Parsing, diffing, retrieval and tax maths are local. Every Gemini response is
  cached on disk; when the daily quota runs out, answers fall back to rule mode and say so.
- **Measured.** A generated end-to-end eval, an LLM judge, and agreement (Cohen's kappa) against human labels.

## Results (8 Dec 2026, gemini-3.1-flash-lite, 31 generated cases, RBI direction 13159, 9 versions)
| Check | Score |
| --- | --- |
| Cites the version in force on the asked date | 1.00 (16/16) |
| Cites the exact changed paragraph | 0.88 (14/16) |
| Lists every substantive change between two versions | 1.00 (8/8) |
| Says "nothing found" before a rule existed | 1.00 (2/2) |
| Tax totals exact, both regimes | 1.00 (5/5) |
| Invented citations reaching the user | 0 |
| Faithfulness (LLM judge, sees old + new text of every change) | 0.74 (17/23) |
| Change labeller vs human labels (14 changes) | accuracy 0.86, recall 1.00, kappa 0.70 (rule baseline: 0.57, 1.00, 0.00) |

Known limits: faithfulness is the weakest score; the judge now sees every changed paragraph, so the remaining
fails are being traced claim by claim. For para 194 the right version is cited but a neighbouring paragraph. The labeller is not always consistent across version pairs (para 118).
Table-heavy paragraphs are the main source of extraction noise.

## How it works
1. **Scrape** (`tracker/scrape_rbi.py`): each Master Direction's "Previous Versions" page lists every
   "Updated as on" date and its PDF. PDFs the server will not hand to a script are listed in `MISSING.txt`
   for a manual browser download, then copied in with `import-pdfs`.
2. **Parse** (`tracker/parse.py`): PDF to numbered paragraphs; RBI's amendment footnotes
   ("Substituted with effect from ... vide ...") are pulled out as notes.
3. **Store** (`tracker/store.py`, SQLite): one row per paragraph per version; a version is in force until the next.
4. **Diff** (`tracker/diff.py`): match by text, then by number and similarity; mark added, removed, modified,
   renumbered; hide layout-only changes, but never one where a number or a word like "not", "shall" or
   "minimum" changed.
5. **Label** (`tracker/label.py`): Gemini marks each remaining change substantive or formatting with a one-line
   summary, once per version pair, stored in SQLite.
6. **Answer** (`tracker/agent.py`): dates parsed in code (`tracker/dates.py`), Gemini picks tools, a final
   structured call writes the `Answer`, citations are checked against what the tools returned.
7. **Tax** (`tracker/tax.py`): slabs by financial year (2024-25, 2025-26, tax year 2026-27 under the
   Income-tax Act, 2025), 87A rebate and surcharge with marginal relief, 4% cess, ITR form picker.

| Tool the LLM can call | Returns |
| --- | --- |
| `search_rules(query, as_of, direction_id?)` | paragraphs in force on that date, with version and source PDF |
| `diff_versions(direction_id, from_date, to_date)` | changed paragraphs, labels, summaries, RBI amendment notes |
| `paragraph_history(direction_id, para_no)` | every version of one paragraph and when it changed |
| `list_directions()` | directions, titles, version dates |
| `compare_tax_regimes(fy, salary, other_income, age, deductions)` | old vs new regime, every step |
| `which_itr_form(...)` | ITR-1 to 4 with reasons |

## Setup (Windows, PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pytest -q                       # 60 tests, no API key needed
python -m tracker.cli demo                # synthetic direction: as-of lookups, diff, history
```
For Gemini, create `.env` with one line `GEMINI_API_KEY=...` (it is git-ignored). `GEMINI_MODEL` pins a model.

## Use it
```powershell
python -m tracker.cli scrape 13159                     # versions + PDFs; see MISSING.txt if any are blocked
python -m tracker.cli import-pdfs $HOME\Downloads      # PDFs saved from the browser
python -m tracker.cli ingest
python -m tracker.cli versions 13159
python -m tracker.cli asof "capital conservation buffer" --date "March 2026" --direction 13159
python -m tracker.cli diff 13159 2026-01-01 2026-07-01
python -m tracker.cli label 13159 --from 2026-01-01 --to 2026-07-01
python -m tracker.cli ask "What changed in direction 13159 between January and July 2026?"
python -m tracker.cli ask "Salary 18 lakh, 80C 1.5 lakh. Old or new regime for 2025-26?"
python -m tracker.cli ask "..." --offline              # same pipeline, rule-based, zero API calls
python -m tracker.cli tax --salary 1500000 --ded 80C=150000 --ded 80D=25000
```

## App (Gradio)
```powershell
python app.py              # http://127.0.0.1:7860
python app.py --share      # public gradio.live link, valid 72 hours while your PC runs it
python app.py --offline    # never calls Gemini
```
Tabs: **Ask** (answer, changes, sources, raw JSON of tool calls), **Rule on a date** (version in force +
search inside it), **What changed** (red/green word diff with LLM labels and RBI amendment notes),
**Timeline** (versions with change counts, history of one paragraph), **Income tax** (old vs new regime step by
step, ITR form picker). Without `data/tracker.db` it starts on the synthetic demo direction.

## Evaluate
```powershell
python eval\eval_labels.py                  # labeller vs eval/change_gold.csv (your labels)
python eval\eval_labels.py --offline        # rule baseline
python eval\run_evals.py --offline          # end-to-end, rule mode (what CI runs)
python eval\run_evals.py --judge            # Gemini + faithfulness judge
python eval\run_evals.py --resume           # continue after a quota stop
python eval\run_evals.py --agreement        # kappa: judge vs your yes/no labels in eval/judge_labels.csv
```
Test cases are generated from the version store: the same question at an old and a new date must cite
different versions; a date before the direction existed must get "nothing found"; "what changed" answers must
list every substantive change; tax answers must contain both exact totals.

## Roadmap
- More directions, and SEBI master circulars as version chains
- Table-aware PDF parsing to remove the remaining extraction noise

## Stack
Python, SQLite, PyMuPDF, rapidfuzz, BM25, Gemini (google-genai) function calling and JSON schema output,
Pydantic, Gradio, pytest, GitHub Actions.
