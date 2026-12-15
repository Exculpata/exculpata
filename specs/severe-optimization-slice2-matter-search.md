# Severe Optimization — Slice 2: MatterSearch Single-Pass Extraction, Inverted Literal Index, and Incremental Delta Updates

## Kickoff

- **Goal (restated in our own words):** Accelerate local discovery search (`MatterSearchService` + `matter_search_query`) by 5x–100x across cold index builds, 1-document incremental updates, and warm queries while preserving bit-for-bit identical ranking, exact-anchor matching, honest no-hit gating, and matter isolation boundaries (`docs/IDEAL.md` A1–A3, E1–E3). User-visible outcome: searching a matter after adding or modifying discovery files returns leads in milliseconds instead of stalling for seconds on full-matter rebuilds and repeated regex passes.
- **Expected files to touch:**
  - `src/case_intelligence/matter_search_query.py`
  - `src/case_intelligence/matter_search.py`
  - `tests/test_matter_search_optimization.py`
- **Acceptance check:**
  - Cold index build + query on the 250-doc / 2,300-passage synthetic corpus drops from ~1,726 ms by >= 3x.
  - 1-document delta update + query drops from ~1,259 ms to < 50 ms (>= 25x faster).
  - Warm query median latency drops from ~16.8 ms to < 3 ms (>= 5x faster).
  - Synthetic regression tests verify incremental add/update/delete parity against full rebuild, active-reader snapshot safety (never mutating an in-flight index), and anchor extraction equivalence.
  - `make fixture-check` and `pytest tests/test_evidence_first_search.py tests/test_matter_search_optimization.py tests/test_omega_gauntlet_search.py tests/test_import_boundaries.py tests/test_db_access_ratchet.py` pass.
- **Issue link:** User-directed multi-slice optimization campaign (branch `opt/severe-optimization-campaign`, aligned with `VISION.md` and `docs/IDEAL.md`).

## Problem

Baseline `cProfile` on `main` (commit `b6121ba`, 250 synthetic docs / 2,300 passages):
- Cold build + query: **1,726 ms**
- 1-doc addition + query: **1,259 ms**
- Warm query p50 / p95: **16.8 ms / 34.5 ms**

## Root Cause

1. **Duplicate & unguarded regex scans during indexing:** `_make_passage()` calls `extract_canonical_ids()` (which calls `strip_canonical_dates()` -> `iter_canonical_date_matches()`) AND `extract_canonical_dates()` (which calls `iter_canonical_date_matches()` a second time), running 7 date regexes twice per passage (4,713 calls / 544 ms) plus `Decimal` quantization (153 ms) even when passages contain no digits or delimiters.
2. **Full-matter rebuild on single-document changes:** `MatterSearchService._get_index()` discards the entire FTS5 index, token sets, and extracted `.eml` attachments whenever any single document is added, updated, or removed (1,259 ms).
3. **$O(N)$ linear scan in `literal_term_stats`:** Proper-noun and literal lookups linearly iterate all `self._passage_tokens` on every query term instead of consulting an inverted posting dict.
4. **Redundant per-lead regex and IDF recomputation in warm queries:** `_search_with_index` re-extracts exact IDs, amounts, dates, and times and re-tokenizes `lead_query` inside `short_excerpt` and `default_find_hint` for every single returned lead (25x per query -> 1,684 `iter_canonical_date_matches` calls in 20 queries), and `_score_single_query` invokes `source_idf()` ~16,900 times inside nested loops.

## Approach

1. **Fast-path pre-filtering + single-pass anchor extraction (`matter_search_query.py`):**
   - Short-circuit `iter_canonical_date_matches`, `extract_canonical_amounts`, `extract_canonical_ids`, and `extract_canonical_times` when required trigger characters (digits, `-`, `/`, `:`, or month hint) are absent.
   - Replace `Decimal.quantize` with fast exact integer cents formatting for plain numeric matches, preserving identical `f"{dec:.2f}"` output.
   - Add `extract_canonical_anchors(text)` computing `(amounts, ids, dates, times)` with only one date scan, used by `_make_passage()`.
   - Add optional precomputed `query_terms` / `query_dates` parameters to `short_excerpt()` and `default_find_hint()` (backward compatible).
2. **Inverted literal postings + precomputed per-query IDF + fast top-k semantic filter (`matter_search.py`):**
   - Build `_token_postings: dict[str, set[int]]` once during indexing so `literal_term_stats` is $O(1)$ / $O(|postings|)$ instead of $O(N_{\text{passages}})$.
   - Cache `term_idf` in `_score_single_query`, memoize `lead_query` anchor/term tuples once per unique `lead_query` in `_search_with_index`, and filter semantic candidates above cosine threshold before sorting.
3. **Per-document chunk caching & copy-safe incremental delta updates (`matter_search.py`):**
   - Track full per-document `_doc_signature(store, doc)` (including `version_id`, `state`, `units_file` + `stat()`, `.eml` source `stat()`, `display_name`, `message`, `media_type`, `digest`, `transcript_index_basis`, and inline `doc.units` SHA-256 digest) and pre-extracted `IndexedPassage` + token/bigram/exact-key bundles inside `_MatterSearchIndex`.
   - When the matter fingerprint changes, reuse all unchanged documents' pre-extracted bundles and only extract/parse added or changed documents.
   - If the previous index has zero active readers (`refcount == 0`) and only new documents were added, remove it from `_cache` under lock, apply the FTS5 + posting delta off-lock (retiring on failure), and re-publish under lock; if any reader is active (`refcount > 0`) or documents changed/removed, retire the old index and build a fresh `_MatterSearchIndex` from the reused cached bundles (preserving strict reader snapshot isolation).

## What It Could Break

- **Exact anchor formatting edge cases** (e.g., `$0.00`, `$1,234.5`, leading zeros, negative/malformed numbers, overlapping date formats): verified with differential tests against the original regex rules and full `test_evidence_first_search.py`.
- **Concurrent reader safety during incremental update:** guarded by checking `_refcount == 0` under `_state_lock` while removing from `_cache`, guaranteeing no active reader can ever observe a mutated index.
- **Scoped searches (`document_ids` subset):** cache key retains `scope_tag`, and incremental reuse only reuses chunks for documents present in the requested scope.

## Proof / Test

- Synthetic regression test `tests/test_matter_search_optimization.py` verifying identical results between incremental add/update/remove and cold full rebuild, active-reader isolation, and anchor extraction edge cases.
- Full `tests/test_evidence_first_search.py` and `tests/test_omega_gauntlet_search.py` plus before/after benchmark deltas.
