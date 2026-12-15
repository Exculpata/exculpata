# Severe Optimization — Slice 3: SQL-in-Loop Batching and ASCII Hot-Loop Acceleration

## Kickoff

- **Goal (restated in our own words):** Eliminate the highest-frequency SQL-in-loop N+1 query patterns in bulk intake receipt recording and DAT/OPT production ingestion, and eliminate character-by-character Python hot loops on large ASCII texts in exact tokenization and entity snippet generation — preserving every conflict, replay, budget, and Unicode invariant (`docs/IDEAL.md` A1–A3, E1–E4). User-visible outcome: confirming large 2,000-file intake selections, loading large DAT/OPT discovery productions, searching long text pages, and browsing entity mentions complete markedly faster with lower database lock hold times.
- **Expected files to touch:**
  - `src/case_intelligence/intake_receipts.py`
  - `src/case_intelligence/modules/discovery_review/production/repository.py`
  - `src/case_intelligence/exact_search.py`
  - `src/case_intelligence/entity_repository.py`
  - `tests/test_hot_loop_batching_optimization.py`
- **Acceptance check:**
  - `IntakeReceipts.append()` executes 1 range `SELECT` instead of $N$ per-ordinal `SELECT`s for a batch of $N$ files (up to 2,000).
  - `ProductionRepository.append_events()` batches existing fingerprint checks and `INSERT`s via `executemany` per table while preserving intra-batch replay detection and `ProductionConflict` semantics.
  - `exact_search.tokenize_text()` uses regex tokenization on ASCII texts of any length (honoring `budget_check`) instead of falling back to a per-character `unicodedata.category` loop above 4,096 chars.
  - `EntityRepository.snippet()` uses a direct ASCII fast path while preserving full Unicode case-folding offset mapping for non-ASCII excerpts.
  - Synthetic regression tests + existing intake/production/exact-search/entity/db-ratchet/fixture-check suites pass.
- **Issue link:** User-directed multi-slice optimization campaign (branch `opt/severe-optimization-campaign`, aligned with `VISION.md` and `docs/IDEAL.md`).

## Problem

Static and runtime audits identified severe per-item overhead inside bulk ingestion and text-processing loops:
1. `IntakeReceipts.append()` runs one `SELECT descriptor_digest` per file inside a loop of up to 2,000 items while holding the workspace write lock and `BEGIN IMMEDIATE`.
2. `ProductionRepository.append_events()` runs one `SELECT raw_fingerprint` + one `INSERT` per event inside a transaction for large DAT/OPT production loads.
3. `exact_search.tokenize_text()` drops out of its `ASCII_WORDS` fast path whenever `len(normalized) > 4096`, running a Python loop calling `unicodedata.category(char)` on every single ASCII character.
4. `EntityRepository.snippet()` builds two Python lists of length `len(text)` character-by-character even for pure ASCII excerpts where `lower()` preserves 1:1 character indices.

## Root Cause

Per-row queries and non-ASCII-only character loops were written for simplicity on small fixtures and scale linearly in SQL round-trips / Python bytecode iterations on realistic discovery collections.

## Approach

1. **`intake_receipts.py`:** Prefetch `SELECT ordinal, descriptor_digest FROM workbench_intake_item WHERE receipt_id=? AND matter_id=? AND ordinal>=? AND ordinal<?` once via `read_rows`, then check `existing_by_ordinal.get(ordinal)` in $O(1)$ per item.
2. **`modules/discovery_review/production/repository.py`:** Validate event `source_format` up front, prefetch existing `(ordinal, raw_fingerprint)` per affected category table with an explicit bounded `ordinal IN (?,?,...)` query (`<= 256` ordinals, safe for sparse batches under `Budget(256, 240)`), track newly accepted ordinals in the same dict for intra-batch replay checks, and flush inserts per table with budget-accounted `self.executemany`.
3. **`exact_search.py`:** For any `normalized.isascii()` string, iterate `ASCII_WORDS.finditer(normalized)` (or `ASCII_WORDS.findall` when `budget_check is None`) with periodic `budget_check()` calls every 1,024 tokens, matching `exact_terms.word_ranges`.
4. **`entity_repository.py`:** Short-circuit `snippet()` when `text.isascii()` using `text.lower().find(needle)` directly, preserving identical `(before, match, after)` slicing.

## What It Could Break

- **Intra-batch duplicate/conflicting ordinals** in `append_events`: preserved by updating `existing_by_table[table][ordinal] = fingerprint` as rows are staged for `executemany`.
- **Budget enforcement in `tokenize_text`**: preserved by calling `budget_check()` at start and every 1,024 tokens for ASCII texts > 4,096 chars.
- **Unicode case-folding (`ß` -> `ss`) in `EntityRepository.snippet()`**: untouched whenever `not text.isascii()`.
- **DB access ratchet (`test_db_access_ratchet.py`)**: zero `.fetchall()` calls introduced; all multi-row reads use `read_rows` / `result_rows`.

## Proof / Test

- Synthetic regression test `tests/test_hot_loop_batching_optimization.py` covering large ASCII `tokenize_text` parity + budget callbacks, ASCII vs Unicode `EntityRepository.snippet` parity, batched `IntakeReceipts.append` idempotent replay + conflict rejection, and batched `ProductionRepository.append_events` replay + conflict rejection.
- Existing suites: `tests/test_intake_receipts.py`, `tests/test_discovery_review_dat_opt.py`, `tests/test_discovery_review_dat_opt_storage.py`, `tests/test_exact_search.py`, `tests/test_entity_workspace.py`, `tests/test_db_access_ratchet.py`.
