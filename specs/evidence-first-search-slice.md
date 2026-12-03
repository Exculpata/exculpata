# Evidence-First Discovery Search Slice & Bounded Answer Persistence

## Kickoff

- **Goal (user-visible outcome):** Deliver one attorney-facing, local-first discovery search flow that returns ranked short excerpts with one-click links to the exact original message, email attachment, page, or spreadsheet row before asking any model for a conclusion; preserve visible coverage (searched, unreadable/unsearched, and cut-off limits) and honest no-hit reporting; keep retrieved leads visible and persisted across reload when a model is off, abstains, times out, fails verification, or produces oversized synthesis; and fix `WorkspaceStore.finish_answer_job` 100,000-character payload overflows without raising the cap.
- **Expected files to touch:**
  - `specs/evidence-first-search-slice.md`
  - `src/case_intelligence/extended_extract.py`
  - `src/case_intelligence/matter_search.py`
  - `src/case_intelligence/answer_payload_budget.py`
  - `src/case_intelligence/review_bench_v2.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/workbench.py`
  - `src/case_intelligence/workspace_store.py`
  - `src/case_intelligence/templates/workbench_workspace.html`
  - `src/case_intelligence/templates/workbench_assistant.html`
  - `src/case_intelligence/templates/workbench_source_review.html`
  - `tests/snapshots/import_layers.json`
  - `tests/test_evidence_first_search.py`
  - `tests/test_answer_payload_budget.py`
- **Acceptance check:**
  1. Synthetic regressions fail on base commit `b16801a` and pass after the fix:
     - buried named MIME attachment inside an `.eml` is extracted, indexed as a distinct attachment record, ranked, and one-click openable without leaking into parent email body text;
     - buried spreadsheet row past row 100 is indexed with column headers and exact row location (`Sheet, Row N` / `Delimited table, Row N`);
     - exact dollar amount (`$185,000.00` vs `185000.00`) and exact identifier match precisely while rejecting near-matches;
     - genuine no-hit query returns zero fabricated hits with explicit `"No hits in the searched material"` + unsearched-source disclosure;
     - retrieved leads remain visible and labeled as leads (never findings) when the model is off, abstains, times out, or fails verification;
     - forced oversized synthesis (>100,000 chars) compacts/falls back cleanly within the unchanged 100,000-char limit in `WorkspaceStore.finish_answer_job`, logs section character counts only (no evidence, prompts, or keys), and reloading the conversation page still renders the saved search excerpts and working source links.
  2. Blind synthetic benchmark (77 files, 10 held-out queries across paraphrase, exact wire amount with near matches, buried attachment contradiction, buried table row, unreadable item, genuine no-hit, identifier lookup, date precision, complex multi-hop, and jargon paraphrase) reports per-query top-10/top-25 hits, ranks, distractors, time to first usable evidence, model-on/off behavior, and every miss by stage (`intake`, `retrieval`, `ranking`, `display`) comparing baseline `b16801a`, FTS5+exact, local semantic-only (`ibm-granite/granite-embedding-english-r2` rev `47ea694b257b703fee9253d75c2b1f2985180498`, offline), and hybrid.
  3. Meridian Coastal Holdings smoke test and existing repository test suites (`test_email_attachment_coverage.py`, `test_saved_answer_payload_budget.py`, `test_derived_text_workflows.py`, `test_review_bench_v2.py`, `test_workbench_assistant.py`, `test_import_boundaries.py`, `test_db_access_ratchet.py`, `test_documentation.py`, ruff, publication check) remain green.
- **Issue link:** Milestone reset request (base commit `b16801a`, following #650 and #651).

## Problem and root cause

Baseline measurement on `b16801a` (both the live Mac Solo walkthrough and an independently authored 77-file blind synthetic corpus with 10 held-out queries / 18 must-find passages) exposed four concrete defects across intake, retrieval/display, evidence-first flow, and answer persistence:

1. **Intake and location granularity gaps:**
   - `extended_extract.extract_email` intentionally keeps MIME attachments out of the parent message body (`Attachment contents were not processed or searched`), leaving named `.txt`/`.csv`/`.tsv`/`.pdf`/`.docx`/`.xlsx` email attachments completely invisible to search (`Q03 / P03A`: `intake` miss across all 4 retrievers).
   - `extract_email` omits `In-Reply-To` and `References` thread headers from extracted header text.
   - `extract_delimited` and `extract_xlsx` group 100 rows into one coarse chunk (`Delimited table, rows 101–200`) without repeating column header names on each row, blurring dense vectors (`semantic_only` ranked buried table rows at #36 and #65) and preventing one-click navigation to an exact row.
   - `Candidate.citation` (`review_bench_v2.py`) and `bench.support()` (`workbench.py`) ignore `location_label`, displaying `"Page 1"` for emails and spreadsheets.
2. **Solo retrieval and no-hit dishonesty:**
   - Without PostgreSQL, `WorkbenchService._retriever()` falls back to `InMemoryHybridBackend` (unweighted alphanumeric token overlap that strips `$`/`,`/`.` so `$185,000` fails to match `185000.00`, plus a bag-of-words hash embedder) and `DeterministicReranker` (pure word overlap), capped at 12 displayed hits. On the blind corpus, `baseline_b16801a` scored `13/18` top-10, `16/18` top-25, with 5 misses (1 intake, 1 paraphrase ranking miss, 3 display misses) and returned 25 false positives on the genuine no-hit query (`Q06`).
   - Naive local semantic-only retrieval (`granite-embedding-english-r2` rev `47ea694b...` on coarse 100-row units) scored worse (`8/18` top-10, `13/18` top-25) and took 63 seconds to index 129 coarse units on CPU; equal-weight RRF over coarse units dragged exact table matches down (`13/18` top-10 vs `14/18` for FTS5+exact at `2.04 ms/query`).
3. **Model-first flow hides evidence:**
   - `Ask` waits for generation/verification before showing passages; when the verifier withholds findings or the model abstains/times out, retrieved leads are dropped or reduced to bare links without excerpts, sub-search visibility, or unreadable-source accounting.
4. **100,000-character answer persistence overflow:**
   - `workbench_assistant._result_to_answer` duplicates full citation dicts across claims, receipts, and proposals, copies up to 5,000 per-input `source_refs` inside `receipts[*].inputs`, and stores unbounded tool traces. Broad wire/disclosure runs exceed the 100,000-character cap in `WorkspaceStore.finish_answer_job`, failing the job and losing all retrieved leads.

## Approach

1. **Preserve structure without adding a new database (`extended_extract.py`, `matter_search.py`, `review_bench_v2.py`, `workbench.py`):**
   - Keep `extract_email` parent-body isolation untouched (preserving `test_email_attachment_coverage.py`) while adding `In-Reply-To`/`References` to email headers and adding bounded `extract_email_attachments(path)` to extract named text/CSV/TSV/PDF/DOCX/XLSX attachments into distinct searchable attachment sections (`Attachment: <name> · <location>`) while explicitly listing unsupported/corrupt attachments in coverage.
   - Index individual spreadsheet rows (with column header names and exact `Sheet, Row N` / `Delimited table, Row N` locators) and paragraph-sized windows for long text/PDF pages inside an in-memory per-matter SQLite FTS5 + exact-key cache keyed by `(matter_id, source_fingerprint)` — no new persistent database or schema migration.
   - Honor `location_label` in `Candidate.citation` and `bench.support()`, and support opening email attachments (`?attachment=...`) and exact spreadsheet rows (`?unit=...&q=...`) directly from search results in one click.
   - Combine canonical exact matching (exact normalized dollar amounts, identifiers, dates/clocks), FTS5 BM25 with IDF coverage scoring, calibrated no-hit gating, optional local offline `granite-embedding-english-r2` semantic scoring (with z-score/margin calibration so flat no-hit distributions abstain cleanly), and bounded multi-query decomposition (`max_subqueries=4`, finite budget) for complex questions.
2. **Evidence-first attorney search flow (`workbench.py`, `workbench_assistant.py`, templates):**
   - Upgrade `/matters/{slug}?mode=search&q=...` (and `/matters/{slug}/search` JSON/HTML) to return ranked short excerpts (up to 25) labeled explicitly as **Search leads (for direct review — not verified findings)** with one-click links to the exact original message, attachment, page, or row, visible sub-searches and budget, searched/unsearched/unreadable/cut-off coverage, and honest `"No hits in the searched material"` wording.
   - Run the same deterministic search before synthesis in `Ask`/Case Assistant and persist deduplicated `search_leads` + `search_coverage` + `search_subqueries` onto the saved assistant message so leads remain visible across reload if the model abstains, times out, fails verification, or overflows synthesis.
3. **Bounded payload persistence (`answer_payload_budget.py`, `workbench_assistant.py`, `workbench.py`, `workspace_store.py`):**
   - Keep the existing 100,000-character limit and exact signature of `WorkspaceStore.finish_answer_job`.
   - Measure serialized character counts per payload section and log counts only (never evidence, prompts, keys, or filenames).
   - Deduplicate repeated excerpts, bound `receipts[*].inputs` and `trace`, progressively trim optional sections (`inputs`, `trace`, `proposals`, excess `gaps`/`competing_accounts`), and fall back to saving the bounded `search_leads` + `source_matches` + coverage if synthesis exceeds limits.

## Vision check

Directly advances [VISION.md](../VISION.md) and [IDEAL.md](../docs/IDEAL.md): improves the single workspace search and assistant pipeline without inventing a single-use mode, weakening access/isolation/egress/verification guards, or raising storage limits.

## What it could break

- `tests/test_email_attachment_coverage.py`: parent `extract_email` must continue excluding attachments from parent body text, and `message/*` / `multipart/related` / unnamed binary attachments must remain unextracted with `EMAIL_COVERAGE_NOTICE` preserved.
- `tests/test_xlsx_shared_strings.py`: `extract_xlsx` output format (`Row 1: A1: ...`) must remain unchanged.
- `tests/test_derived_text_workflows.py` and `tests/snapshots/workspace_store_api.json`: `WorkspaceStore.finish_answer_job` signature and 100,000-character limit must remain unchanged.
- `tests/test_milestone_a_workbench.py`: `UnavailableGenerator` preflight failure behavior on `/ask` must remain unchanged.
- `tests/test_import_boundaries.py` and `tests/test_db_access_ratchet.py`: new modules must be registered in `tests/snapshots/import_layers.json`, introduce zero import cycles or forbidden edges, and contain zero raw `.fetchall()` calls.

## Verification scorecard and recommendation

### 1. First blind 77-file synthetic corpus (10 held-out queries, 18 must-find passages)

Authored independently from the implementation without revealing needle wording or distractors (`75` ready files + `2` unreadable files: `SYN-000031_damaged_vault_inspection_scan.pdf`, `SYN-000076_corrupted_scalehouse_export.txt`). All retrieval ran 100% locally offline (`ibm-granite/granite-embedding-english-r2`, rev `47ea694b257b703fee9253d75c2b1f2985180498`, CPU).

| Mode | Corpus units | Index build | Avg query ms | Exact passages Top-10 | Exact passages Top-25 | Misses (exact passage <=25) | Honest no-hit (`Q06`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Baseline `b16801a` (coarse) | 129 | — | 123.1 ms | 13 / 18 | 16 / 18 *(12 displayed)* | 5 (1 intake, 1 ranking, 3 display) | No (25 false hits) |
| Coarse FTS5 + exact (`b16801a` units) | 129 | 131 ms | 2.0 ms | 14 / 18 | 17 / 18 | 1 (intake) | No (25 false hits) |
| Coarse Granite semantic-only | 129 | 63.3 s (CPU) | 116.1 ms | 8 / 18 | 13 / 18 | 5 (1 intake, 4 ranking) | No (25 false hits) |
| Coarse Hybrid RRF | 129 | 63.3 s (CPU) | 152.6 ms | 13 / 18 | 17 / 18 | 1 (intake) | No (25 false hits) |
| **New structured `exact_fts` (default)** | **1,223** | **484 ms** | **8.9 ms** | **15 / 18** | **16 / 18** | **2** (`Q01/P01` ranking; `Q05/P05B` retrieval) | **Yes (0 hits)** |
| New structured Granite `semantic` | 1,223 | 329.1 s (CPU) | 3,127 ms (cold CPU) | 11 / 18 | 11 / 18 | 7 | Yes (0 hits) |
| New structured `hybrid` (opt-in) | 1,223 | 329.1 s (CPU) | ~1.4–3.1 s cold / 11.2 ms warm | 16 / 18 | 16 / 18 | 2 (`Q01/P01`, `Q05/P05B`) | Yes (0 hits) |

- **Exact passages retrieved vs. opened larger unit (kept strictly separate):** On `exact_fts`, **16/18** exact passages were directly retrieved (`Q05/P05B` was a passage-level retrieval miss); **17/18** became visible only after opening the larger parent text unit (`Lines 1–18`) via Lead #2.

### 2. Fresh sealed 96-file synthetic corpus on frozen branch `1c059aa` (10 held-out queries, 18 must-find passages)

Authored independently as a completely disjoint sealed set (`93` ready + `3` unreadable files, `6` buried named MIME attachments across `.csv`/`.txt`/`.pdf`, `8` CSVs up to 340 rows, `6` multi-sheet XLSXs, `6,451` indexed structured passages, `6,241` table rows) and run unmodified against frozen `1c059aa` (`exact_fts`, index build `2.71 s`, avg query `15.4 ms`):
- **Exact passages retrieved:** **15 / 18 in top-10, 15 / 18 in top-25** (`S01` 1/1 #5; `S02` 2/2 #1 Row 185 & #2 Page 4, 0 distractors; `S03` 2/2 #1 & #4 buried CSV attachment Row 49; `S04` 2/2 #1 & #2 `Core_Credit_Ledger, Row 187`, 0 distractors; `S05` 1/1 #1 + 3/3 unreadable files disclosed; `S07` 2/2 #1 & #2 Row 212, 0 distractors; `S09` 4/4 all top-6 across email, buried PDF attachment, CSV Row 239, and memo).
- **Misses called out explicitly:** `S08/S08-P1` (`date_precision`, retrieval miss), `S10/S10-P1` & `S10-P2` (`paraphrase_jargon`, retrieval misses), and `S06` (`genuine_no_hit`, `no_hit_honest=False` — returned 25 false hits across a 2-subquery decomposition).

### 3. Real browser check (generation OFF) & Model-ON reload verification

- **Real browser click-through (`UnavailableGenerator`, local HTTP):** Verified clicking `Open attachment` into `Attachment: gate_badge_override_log.csv · Delimited table, Row 9` (`BADGE-7741`, `Vault-4`, `03:12 UTC`), clicking `Open exact row` into `wire_ledger.csv` Row 166 (`$185,000.00` beating near-matches `184950.00`/`185050.00`) and `subcontractor_audit.xlsx` `Audit_Log, Row 135` (`REV-8821`), and honest zero-hit + unreadable-PDF disclosure on a genuine no-hit query.
- **Model-ON (`/matters/{slug}/ask`, blind corpus `Q02`):** `model_abstention` (`39,947` chars), `model_timeout` (`39,231` chars), and forced `>100,000`-char `model_oversized_synthesis` (`29,181` chars, `synthesis_fallback=true`) all succeeded under the 100,000-char cap, survived reload with `2/2` must-find links opening cleanly, and emitted count-only budget logs with zero leaked evidence.

### 4. Recommendation and scope boundary

1. **Ship structured SQLite FTS5 + exact canonical matching (`exact_fts`) as the default local-first discovery search path ahead of further synthesis work.** Keep local CPU Granite-r2 `hybrid` opt-in (`CASE_INTELLIGENCE_SEARCH_MODE=hybrid` / `?retrieval_mode=hybrid`) until hardware acceleration or prose-only semantic indexing earns its keep.
2. **Scope boundary:** The 77-file and 96-file synthetic tests earn this search slice a larger realistic trial; they do **not** claim readiness for a 100 GB production case (in-memory per-matter FTS5 build time scales with indexed row count — `484 ms` for 1,223 passages vs. `2.71 s` for 6,451 passages — and genuine no-hit gating on multi-subquery decompositions still needs hardening as exposed by `S06`).

