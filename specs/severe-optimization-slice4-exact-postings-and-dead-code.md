# Severe Optimization — Slice 4: Exact-Posting Build Fast Path, Key Encoding, and Verified Dead-Code Removal

## Kickoff

- **Goal (restated in our own words):** Speed up verified exact-search posting construction (`Posting.build`) and discovery-review descending sort key encoding (`stored_index/keys.py`), and delete verified zero-reference dead modules and helper functions while updating import-boundary snapshots cleanly (`docs/IDEAL.md` A2, E1–E2). User-visible outcome: faster exact-search indexing and discovery sorting with a leaner, cleaner codebase and zero orphaned modules.
- **Expected files to touch:**
  - `src/case_intelligence/exact_postings.py`
  - `src/case_intelligence/modules/discovery_review/stored_index/keys.py`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/external_generator.py`
  - `src/case_intelligence/repositories.py` (deleted)
  - `src/case_intelligence/slice1_workflow.py` (deleted)
  - `tests/snapshots/import_layers.json`
  - `tests/snapshots/import_graph.json`
- **Acceptance check:**
  - `Posting.build` produces byte-for-byte identical `(state, body, data, seal)` for both ASCII and non-ASCII units while avoiding per-token `canonical()` overhead on ASCII text.
  - `keys.order_key(..., descending=True)` produces identical descending bytes via C-level `bytes.translate(_DESCENDING)`.
  - `test_import_boundaries.py`, `test_exact_index_contract.py`, `test_exact_search_results.py`, `make fixture-check`, `make compile`, `make network-contract`, and `ruff check` all pass cleanly.
- **Issue link:** User-directed multi-slice optimization campaign (branch `opt/severe-optimization-campaign`, aligned with `VISION.md` and `docs/IDEAL.md`).

## Problem

1. `Posting.build` invokes `_positions(text)` -> `word_ranges(text)` -> `canonical(word)` + `StringIO.write` on every token even for ASCII text, where a single C-level `text.lower()` + `ASCII_WORDS.finditer` produces identical offsets and folded words.
2. `stored_index/keys.py:order_key` complements descending key bytes via a Python generator `bytes(255 - byte for byte in complete)` even though the C translation table `_DESCENDING` is already defined in the same module.
3. Whole-repo AST + text verification identified 2 orphaned Slice 1A modules (`repositories.py`, `slice1_workflow.py`) and 3 unreferenced dead functions (`production_key`, `_parse_table_rows`, `destination_block_reason`).

## Root Cause

Incremental feature evolution left behind superseded Slice 1A scaffolds and unoptimized Python loops on ASCII/byte paths.

## Approach

1. Add an ASCII fast path to `Posting.build` using `text.lower()` + `ASCII_WORDS.finditer` and list-join assembly while keeping the exact non-ASCII `_positions` path untouched.
2. Switch `order_key` descending complement to `complete.translate(_DESCENDING)`.
3. Delete `repositories.py`, `slice1_workflow.py`, `production_key`, `_parse_table_rows`, and `destination_block_reason`, and remove the 2 deleted module entries from `tests/snapshots/import_layers.json` and `tests/snapshots/import_graph.json`.

## What It Could Break

- **Exact-search checksum / positional frame parity:** Protected by `test_exact_index_contract.py`, `test_exact_search_results.py`, and `test_exact_search.py`.
- **Import DAG snapshot length:** Protected by updating `import_layers.json` and `import_graph.json` and running `test_import_boundaries.py`.

## Proof / Test

- `pytest tests/test_exact_index_contract.py tests/test_exact_search_results.py tests/test_import_boundaries.py` + before/after `ExactIndex.put_many` benchmark comparison.
