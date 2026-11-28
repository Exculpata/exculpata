# Bates-number direct lookup in Case Assistant (`read_source` and `list_sources`)

## Kickoff

- **Goal restated (user-visible outcome):** Allow attorneys and the single Case Assistant to look up and read discovery directly by produced Bates number, Bates range, or Team ID (`read_source(bates=...)` and `list_sources(bates=...)` / interior Bates range matching in `list_sources(query=...)`), resolving exact 1-to-1 page offsets when a produced Bates span matches the document's recorded page count and failing closed on missing, out-of-scope, reversed, mixed-prefix, or multi-document ambiguous ranges.
- **Expected files:**
  - `specs/case-assistant-bates-lookup.md`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/case_assistant.py`
  - `docs/CASE_ASSISTANT.md`
  - `tests/test_case_assistant_bates_lookup.py`
- **Acceptance check:**
  1. Synthetic tests prove `list_sources(query="PROD0002")` and `list_sources(bates="PROD0002")` match a multi-page PDF labeled `PROD0001–PROD0003` (interior Bates number), and `list_sources(bates="PROD0002-PROD0004")` returns every overlapping authorized source while respecting `allowed_document_ids` and live authorization.
  2. Synthetic tests prove `read_source(bates="PROD0002")` resolves directly to page 2 of a 3-page PDF produced as `PROD0001–PROD0003` (`bates_page_mapping="exact_page_range"`), `read_source(bates="PROD0002-PROD0003")` reads pages 2–3, `read_source(bates="TEAM0009")` resolves a Team ID directly, and non-page-aligned Bates spans return honest `bates_page_mapping="document_level"` with an explicit `bates_note` rather than guessing page offsets.
  3. Fail-closed checks prove reversed ranges, mixed-prefix ranges, multi-document spanning ranges, ambiguous duplicate Bates labels, `document_id`+`bates` mismatches, out-of-scope `allowed_document_ids` sources, and unauthorized actors all fail closed cleanly.
  4. End-to-end `CaseAssistant` loop proves the assistant can invoke `read_source(bates=...)` directly and produce verified source-cited findings.
  5. New tests fail on `17814bf` and pass after implementation; `test_case_assistant_bates_lookup.py`, `test_case_assistant_production_tools.py`, `test_case_assistant_tools.py`, `test_case_assistant.py`, `test_generator_no_tools.py`, `test_import_boundaries.py`, `test_db_access_ratchet.py`, `test_source_size_ratchet.py`, `ruff`, and `publication-check.py --skip-history` pass.
- **Issue link:** Not applicable (new product capability aligned with [VISION.md](../VISION.md) and [PRODUCT_NORTH_STAR.md](../docs/PRODUCT_NORTH_STAR.md)).

## Problem and root cause

PRs #598 and #599 propagated produced Bates ranges and Team IDs into citations and `list_sources`, and added `inspect_production`. However:

1. `list_sources(query=...)` only checks substring membership in `display_name + relative_path + bates`. Searching for an interior Bates number such as `PROD0002` inside a multi-page document labeled `PROD0001–PROD0005` returns zero matches, and range queries such as `PROD0002-PROD0004` are unsupported.
2. `read_source` requires an internal `document_id` plus numeric `start_page`/`end_page`. When an attorney asks *"What is on DEF-000142?"* or *"Read PROD0002 through PROD0003"*, the assistant cannot resolve the Bates number directly to the authorized document and page(s).

## Approach

1. **Pure stdlib Bates parsing & matching (`src/case_intelligence/case_assistant_tools.py`):**
   - Add `parse_bates_token`, `parse_bates_query`, and `match_bates_span` supporting single Bates/Team IDs (`DEF-000142`, `PROD0002`, `TEAM0009`) and ranges (`PROD0001–PROD0003`, `PROD0001-PROD0003`, `DEF-000142-DEF-000145`, `DEF-000142 to DEF-000145`, `DEF-000142..DEF-000145`).
   - Fail closed (`AssistantToolError`) on malformed, reversed (`start > end`), or mixed-prefix ranges.
   - Compute exact 1-based page bounds `(start_page, end_page)` **only** when the document's produced Bates span shares the same prefix and `doc_end - doc_begin + 1 == total_pages` (and the caller did not pass explicit `start_page`/`end_page`). Otherwise read at document level with `bates_page_mapping="document_level"` and an explicit `bates_note` rather than guessing.
2. **`list_sources` & `read_source` tool contracts (`case_assistant_tools.py`, `workbench_assistant.py`, `case_assistant.py`):**
   - Add optional `bates` parameter to both `list_sources` and `read_source` in `TOOL_DEFINITIONS` (preserving full backward compatibility for existing `document_id`-only callers).
   - Update `WorkbenchToolBackend.list_sources` so `query` matches interior Bates numbers and overlapping Bates ranges in addition to filename/path/display substring matching.
   - Update `MatterToolRuntime._dispatch("read_source", ...)` to accept `document_id` or `bates` (or both, verifying they agree), enforce live authorization and `allowed_document_ids` scope, reject zero matches with `AssistantAccessError` (never leaking out-of-scope existence), and reject multi-document/ambiguous matches with an actionable `AssistantToolError` listing the authorized matches so nothing is silently dropped.
   - Update `_SYSTEM_PROMPT` in `case_assistant.py` and the tool table in `docs/CASE_ASSISTANT.md`.

## Vision check

Directly advances [VISION.md](../VISION.md) (*"Never add a 'mode' or a single-use feature. Make the one assistant better instead."*) and [docs/IDEAL.md](../docs/IDEAL.md) (`A1`, `A2`, `A3`, `E1`, `E2`, `E3`): zero new modes or tools, strict live authorization and `allowed_document_ids` enforcement, and honest page-mapping disclosure whenever a produced Bates span does not align 1-to-1 with `total_pages`.

## What it could break

- `tests/test_generator_no_tools.py`: validates `ALLOWED_TOOLS` and `TOOL_DEFINITIONS` schemas; `read_source` and `list_sources` remain strictly read-only with zero dynamic execution.
- `tests/test_case_assistant_tools.py` & `tests/test_case_assistant_production_tools.py`: existing `read_source(document_id=...)` and `list_sources(...)` callers must stay 100% backward-compatible.
- `tests/test_import_boundaries.py` & `tests/test_source_size_ratchet.py`: `case_assistant_tools.py` stays stdlib-only and under 1,500 lines; `workbench_assistant.py` stays under 1,500 lines.

## Proving test

`tests/test_case_assistant_bates_lookup.py` exercises Bates token/range parsing, interior Bates and range filtering in `list_sources`, direct `read_source(bates=...)` exact page mapping, Team ID lookup, non-page-aligned honest fallback, fail-closed error paths (missing, out-of-scope, unauthorized, reversed, mixed-prefix, multi-document range, `document_id` mismatch), and end-to-end `CaseAssistant` citation-verified investigation.
