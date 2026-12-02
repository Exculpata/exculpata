# Design Note: 100X Defense Harness Phase 3 — Grant-Gated Multi-Modal Inspection, Continuous Discovery Triage & Trial-Prep Binder Dossiers

## Kickoff

- **Goal (restated in own words):** Complete the 100X Defense Harness with (1) a digest-verified, scope-enforced `inspect_page_image` read-only tool in `ALLOWED_TOOLS` (`workbench_assistant_vision.py`) for inspecting image files and rendered PDF pages with explicit machine-derived provenance and capped byte budgets, (2) a deterministic, attorney-gated `build_discovery_triage_briefing()` engine (`discovery_triage.py`) that produces cited triage proposals (`discovery_demand`, `investigation_plan`, `disclosure_review`) from production completeness and unreadable/missing-reference audits without mutating confirmed case memory, and (3) structured **Trial-Prep Dossier** tabs/sections (Witness Dossiers, Element Proof Maps, Discovery Demands, Investigation Plans) in the air-gapped `courtroom_binder.py` offline HTML binder.
- **User-visible outcome:** Attorneys can inspect scanned PDF pages and photos through the single Case Assistant with digest-verified provenance, generate one-click attorney-gated triage briefings whenever a new discovery production lands, and export approved Witness Dossiers, Element Proof Maps, and Discovery Demands as organized sections in the Offline Courtroom Binder ZIP.
- **Expected files to touch:**
  - `specs/defense-harness-phase3.md`
  - `src/case_intelligence/workbench_assistant_vision.py`
  - `src/case_intelligence/discovery_triage.py`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/courtroom_binder.py`
  - `tests/snapshots/import_layers.json`
  - `tests/test_defense_harness_phase3.py`
  - `tests/test_case_assistant_tools.py`
- **Acceptance check:**
  - `.venv/bin/pytest -q tests/test_defense_harness_phase3.py tests/test_case_assistant_tools.py tests/test_generator_no_tools.py tests/test_source_size_ratchet.py tests/test_import_boundaries.py tests/test_db_access_ratchet.py`
  - `.venv/bin/ruff check`, `make compile`, `make network-contract`, pre-push publication guard.
- **Issue link:** Phase 3 of 100X Defense Harness (follows #629, #630, #632, #634, #635).

## Problem

1. **No digest-verified visual evidence inspection tool:** Scanned PDFs, handwritten notes, and photographs cannot be inspected visually by `CaseAssistant` beyond pre-extracted text.
2. **No deterministic new-production triage briefing:** When a new discovery production arrives, attorneys must manually combine `inspect_production` and `audit_missing_references` into actionable, attorney-gated review proposals.
3. **Flat notebook listing in Offline Courtroom Binder:** Approved trial-prep dossiers (`witness_dossier`, `element_map`, `discovery_demand`, `investigation_plan`) are mixed into a flat notebook list in `courtroom_binder.py` rather than organized into courtroom-ready trial-prep sections.

## Root Cause

- Phase 1 and Phase 2 built the text/graph/scale investigation loop and multi-provider adapters, leaving multi-modal page inspection, deterministic triage briefing synthesis, and courtroom binder dossier grouping for Phase 3.

## Approach

1. **Grant-Gated `inspect_page_image` (`workbench_assistant_vision.py`, `case_assistant_tools.py`, `workbench_assistant.py`):**
   - Add `"inspect_page_image"` to `ALLOWED_TOOLS`, `TOOL_DEFINITIONS`, and `_dispatch` (enforcing `allowed_document_ids`).
   - Verify file integrity via `store.source_path(document_id, verify_digest=True)`, cap output at 2 MiB, support PNG/JPEG/WebP originals and PDF page rendering (failing closed with structured error metadata when unsupported or out of range), register exact `SourceRef`, and attach `machine_derived_notice`.
2. **Deterministic Discovery Triage Briefing (`discovery_triage.py`):**
   - Build cited, attorney-gated `TriageBriefing` (`discovery_demand`, `investigation_plan`, `disclosure_review` proposals) from production gaps, unavailable/needs-OCR sources, and missing Bates references without mutating case memory.
3. **Structured Trial-Prep Dossier Sections in Offline Courtroom Binder (`courtroom_binder.py`):**
   - Group approved trial-prep notebook items (matching dossier/demand/element-map/plan prefixes or categories) into dedicated courtroom-ready sections in the offline binder HTML while preserving all existing sections and links.

## What Could Break

- `tests/test_case_assistant_tools.py` asserting exact `ALLOWED_TOOLS` set.
- `tests/test_source_size_ratchet.py` (keep `case_assistant_tools.py` and `courtroom_binder.py` strictly under 1,500 lines!).
- `tests/test_import_boundaries.py` (register `workbench_assistant_vision` and `discovery_triage` in `tests/snapshots/import_layers.json`).

## Proof Test

- Synthetic unit and integration tests verifying:
  - `inspect_page_image` enforces document scope, verifies original digest, returns bounded image metadata + `SourceRef` for synthetic PNG originals, and fails closed on missing/disallowed files.
  - `build_discovery_triage_briefing` produces deterministic, cited, attorney-gated proposals from `meridian-ledger` missing Bates (`DEF000011`–`DEF000012`) and unavailable sources without mutating case memory.
  - `courtroom_binder.py` renders organized Trial-Prep Dossier sections in the offline HTML binder.
