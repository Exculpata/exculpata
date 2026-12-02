# Design Note: 100X Defense Harness Phase 2 — Progressive Context Compaction, Scale Tools & Coverage Accounting

## Kickoff

- **Goal (restated in own words):** Scale the single `CaseAssistant` for 1,000+ document discovery productions by adding (1) deterministic progressive context-window compaction (`_compact_tool_messages`) and higher cloud turn/call budgets (`assistant_max_turns` = 24, `assistant_max_calls` = 80), (2) two new scale-ready read-only tools (`cross_reference_entity` and `read_full_text_findings`), (3) 5,000-row auditable table receipts (`MAX_CALC_INPUTS = 5_000`), (4) checkable `investigation_plan` proposals in `case_assistant_proposals.py`, and (5) follow-up `#633` coverage-completeness refinements in `audit_missing_references` and `list_witness_inconsistencies`.
- **User-visible outcome:** Cloud and local investigations over large discovery productions no longer overflow context windows or hit 500-row ledger caps, can cross-reference an entity + all saved aliases in one paginated tool call, can read checkpointed whole-collection review findings, can propose attorney-gated `investigation_plan` checkpoints across sessions, and report exact omission/unreadable-source counts without adding any UI modes.
- **Expected files to touch:**
  - `specs/defense-harness-phase2.md`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/case_assistant_proposals.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/workbench_assistant_investigations.py`
  - `tests/test_defense_harness_phase2.py`
  - `tests/test_case_assistant_tools.py`
- **Acceptance check:**
  - `.venv/bin/pytest -q tests/test_defense_harness_phase2.py tests/test_defense_harness_phase1b.py tests/test_defense_harness_phase1.py tests/test_case_assistant.py tests/test_case_assistant_tools.py tests/test_source_size_ratchet.py tests/test_import_boundaries.py tests/test_db_access_ratchet.py`
  - `.venv/bin/ruff check`, `make compile`, `make network-contract`, pre-push publication guard.
- **Issue link:** Phase 2 of 100X Defense Harness (follows #629, #630, #632, #634; closes #633).

## Problem

1. **Unbounded tool-turn context growth:** `CaseAssistant.investigate()` appends every raw `json.dumps(result)` to `messages` with zero compaction, overflowing provider context windows on deep multi-document investigations.
2. **Large-ledger & large-corpus bottlenecks:** `MAX_CALC_INPUTS = 500` rejects multi-thousand-row financial ledgers; cross-referencing an entity + all aliases requires many manual `search_sources` calls; whole-collection review checkpoints (`full_text_review.py`) are not readable by the assistant; and `#633` identified 3 coverage-completeness gaps in `audit_missing_references` and `list_witness_inconsistencies`.

## Root Cause

- `CaseAssistant` had no progressive tool-message compactor, `ALLOWED_TOOLS` lacked entity cross-reference and full-text-findings tools, and `MAX_CALC_INPUTS` was capped at 500.

## Approach

1. **Deterministic Context Compaction (`case_assistant.py`, `workbench_assistant.py`):**
   - Keep `system`, `user`, and the last 4 `role="tool"` turns verbatim in `messages`; when total character volume exceeds a configurable `compaction_char_budget` (default 120,000 chars), deterministically replace older `role="tool"` payloads with compact JSON evidence stubs preserving `document_id`, `source_name`, `location`, `bates`, `receipt_id`, `count`/`total`/`has_more`, while keeping full `inspected_texts`, `inspected_refs`, and `receipts` in Python memory for exact verification.
   - Add `assistant_max_calls(client)` (80 default for cloud `openai`/`anthropic`/`gemini`, 40 for local) and raise `assistant_max_turns(client)` default to 24 for cloud (12 for local).
2. **Scale Tools & 5,000-Row Receipts (`case_assistant_tools.py`, `workbench_assistant_investigations.py`, `workbench_assistant.py`):**
   - Lift `MAX_CALC_INPUTS` to `5_000`.
   - Add `cross_reference_entity` (entity + alias paginated sweep across `search_sources` with `SourceRef`s, document-scope enforcement, and explicit `total`/`omitted`/`has_more`).
   - Add `read_full_text_findings` (reads saved whole-collection review records / coverage counts for the matter with document-scope enforcement).
   - Resolve `#633`: count all non-ready sources in `audit_missing_references`, distinguish out-of-scope admitted Bates references from genuinely unproduced material under document scope, and expose `not_shown`/`omitted`/`total` in `list_witness_inconsistencies`.
3. **Checkable `investigation_plan` Proposal Category (`case_assistant_proposals.py`):**
   - Add `"investigation_plan": ("note", "suggested")` (`"Case investigation plan candidate"`).

## What Could Break

- Existing tests asserting exact `ALLOWED_TOOLS` set (`tests/test_case_assistant_tools.py`) or `assistant_max_turns` default (18 vs 24 in `tests/test_solo_runtime.py` / `tests/test_defense_harness_phase1b.py`).
- `tests/test_source_size_ratchet.py` (keep every file under 1,500 lines!).

## Proof Test

- Synthetic unit and integration tests verifying:
  - `_compact_tool_messages` compacts older tool turns while preserving the last 4 verbatim and keeping `verify_assistant_answer()` 100% grounded on earlier-turn `inspected_texts`.
  - `calculate` handles > 500 inputs (e.g., 1,200 inputs) deterministically.
  - `cross_reference_entity` sweeps entity + aliases across `meridian-ledger` with scope isolation and pagination.
  - `read_full_text_findings` returns structured coverage data safely.
  - `#633` regressions: `needs_ocr` counted in `unavailable_count`, out-of-scope admitted Bates distinguished from missing, and `list_witness_inconsistencies` exposes `omitted` / `not_shown`.
  - `investigation_plan` proposals verify and map to `("note", "suggested")`.
