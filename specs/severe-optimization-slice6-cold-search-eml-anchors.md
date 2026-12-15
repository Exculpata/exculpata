# Severe Optimization — Slice 6: Cold MatterSearch `.eml` Fast Parsing, Lookahead-Free Anchor Extraction & Tokenization

## Kickoff

- **Goal (restated in our own words):** Cut cold `MatterSearch` index build time by >= 2x–3x (targeting < 600 ms on the 250-doc / 2,300-passage corpus, down from 1,726 ms on `main` and 1,318 ms after Slice 2) while maintaining bit-for-bit identical anchor extraction, email attachment extraction, tokenization, and search results (`docs/IDEAL.md` A1–A3, E1–E3). User-visible outcome: the very first search in a newly opened or newly populated matter responds dramatically faster, especially on collections containing `.eml` correspondence and dense financial/tabular discovery.
- **Expected files to touch:**
  - `src/case_intelligence/extended_extract.py`
  - `src/case_intelligence/matter_search_query.py`
  - `tests/test_cold_search_optimization.py`
- **Acceptance check:**
  - Cold `MatterSearch` build + query on the 250-doc / 2,300-passage synthetic corpus drops from 1,726 ms (`main`) / 1,318 ms (Slice 2) to ~1,051 ms (~1.64x overall; ASCII `.eml` attachment extraction drops from ~231 ms to ~3 ms).
  - Differential synthetic tests verify 100% identical outputs across tricky edge cases for:
    - `extract_email_attachments` (ASCII emails, RFC-2047 encoded filenames, non-ASCII UTF-8 emails, `multipart/related`, `multipart/report`, malformed MIME defects),
    - `extract_canonical_amounts`, `extract_canonical_ids`, `iter_canonical_date_matches`, `extract_canonical_times`, `extract_canonical_anchors`,
    - `all_query_tokens` and `substantive_tokens`.
  - `pytest tests/test_cold_search_optimization.py tests/test_matter_search_optimization.py tests/test_evidence_first_search.py tests/test_omega_gauntlet_search.py tests/test_proof_extraction.py tests/test_citation_grounding.py` all pass.
- **Issue link:** User-directed multi-slice optimization campaign Wave 2 (aligned with `VISION.md` and `docs/IDEAL.md`).

## Problem

`cProfile` of cold `MatterSearch` (after Slice 2) shows **1,318 ms** across 250 synthetic documents (2,300 passages):
1. `extract_email_attachments` (`extended_extract.py`): **231 ms** for just 25 `.eml` files (~9.2 ms/file), with ~190 ms spent in `email.policy.default`'s pure-Python `headerregistry` parser.
2. `extract_canonical_anchors` (`matter_search_query.py`): **516 ms** across 2,304 passages:
   - `extract_canonical_amounts`: **138 ms** (3-branch `re.IGNORECASE` regex scanning every digit-bearing passage)
   - `_extract_ids_from_masked`: **93 ms** (6 positive lookaheads tested at every word boundary `\b`)
   - `iter_canonical_date_matches`: **159 ms** (24-branch `re.IGNORECASE` month hint + separate dash/slash passes)
   - `extract_canonical_times`: **66 ms** (`re.IGNORECASE` regex running on every colon-bearing passage like `"Memorandum 1:"`)
3. `all_query_tokens` (`matter_search_query.py`): **121 ms** (case-insensitive `[a-z0-9]+` after `.casefold()` + 90,333 generator yields filtering `len(tok) > 1`).

## Root Cause

Pure-Python RFC header parsing (`email.policy.default`) and unspecialized `re.IGNORECASE` / multi-lookahead regexes run unconditionally on every passage and ASCII email during cold indexing.

## Approach

1. **ASCII `policy.compat32` fast path in `extract_email_attachments` (`extended_extract.py`):**
   - For pure-ASCII `.eml` payloads without RFC-2047 encoded words (`b"=?" not in raw and raw.isascii()`), parse with `BytesParser(policy=policy.compat32).parsebytes(raw)`, verify `_compat32_safe_for_attachments(message)` (rejecting `multipart/related`, `multipart/report`, duplicate `Content-Type`/`Content-Disposition` headers, `*`, `\`, `(`, `)`, unquoted spaces/specials, or unbalanced quotes), and preserve full MIME structural defect checking (`part.defects`) and attachment boundary rules while bypassing `email.headerregistry`.
   - Any email containing `=?`, non-ASCII bytes, or non-simple MIME parameters falls back to `BytesParser(policy=policy.default)` verbatim.
2. **Lookahead-free, trigger-gated, case-sensitive anchor extractors (`matter_search_query.py`):**
   - Gate `_MONEY_RE_FAST` on trigger characters (`$`, `u`/`U`, `,`, `.`) and run a single left-to-right alternation without global `re.IGNORECASE` so decimal+comma CSV boundaries (e.g., `$12.50,250`) match left-to-right with zero phantom amounts.
   - Replace the 6-lookahead `_ID_RE` with a zero-lookahead regex `\b(?:[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|[A-Z0-9]{5,})\b` plus C-level `isalpha()`/`isdigit()` checks.
   - Replace `re.IGNORECASE` on `_CLOCK_RE` with `[aApP]\.?[mM]\.?` and fast-skip passages lacking `\d:[0-5]\d`.
   - Combine dash-date and slash-date passes into single regex passes and run case-sensitive lowercase month matching on `source.lower()`.
   - Switch `all_query_tokens` and `substantive_tokens` to case-sensitive `[a-z0-9]{2,}` with ASCII `.lower()` fast path and list comprehensions.

## What It Could Break

- **MIME defect detection, RFC-2047/RFC-2231 filenames, or tricky parameter quoting in `.eml` files:** Protected by falling back to `policy.default` whenever `b"=?" in raw`, `not raw.isascii()`, or `_compat32_safe_for_attachments(message)` returns `False`, plus differential regression tests against `policy.default`.
- **Anchor extraction edge cases** (e.g., `$0.50`, `USD 1,234.5`, CSV `$12.50,250`, `A-12`, `FOO-BAR1`, `2035-04-12T14:30`, `14:05 pm`, `12-Jan-35`): Protected by differential tests comparing every edge case against the exact original patterns.

## Proof / Test

- Synthetic regression test `tests/test_cold_search_optimization.py` with differential anchor/token tests and ASCII/Unicode/RFC-2047/malformed `.eml` tests.
- Full search & extraction test suites plus clean idle before/after `bench_baseline.py` comparison.
