# Design Note: Visual Evidence Studio 2.0, True Local-First Defender & Unified Analytical Assistant

## Kickoff

- **Goal (restated in own words):** Deliver a cohesive set of user-visible breakthroughs across visual evidence verification, true local-first operation, unified assistant reasoning, and offline courtroom readiness:
  1. **Visual Evidence Studio 2.0 (Bet A):** Render digest-verified PDF pages, multi-page TIFF frames, and photos natively in the slide-over Support Drawer (`Original page` | `Extracted text` toggle + zoom + graceful fallback), on Source Review (including registered-folder PDFs/images and multi-page TIFFs), and in a new Side-by-Side Impeachment Comparator (`/matters/{slug}/compare`) with dual-cited note creation; allow same-matter citation links across all pages to open the Evidence Studio drawer without navigating away; and fix both critical media review blockers (keep `<video>`/`<audio>` permanently visible above `Summary`/`Clips`/`Export` tabs with speed/skip controls and editable `MM:SS` boundaries, and swap transcript pages in-place via `/transcript-segments` without interrupting playback).
  2. **True Local-First Defender & Unwired Defense Engines (Bet B):** Add cross-platform binary resolution (`local_tools.py`), unblock explicit opt-in local loopback LLMs (`--local-llm ollama|llamacpp|lmstudio`) in Solo mode while keeping Docker/HTTPS/egress guarantees unchanged, prefer `.venv/bin/python` in `./install`, unlock owner-password-only PDFs (`decrypt("")`), add `POST /sources/{token}/re-ocr` for `ready` mixed/Bates-stamped PDFs, default Solo OCR to `expanded` when local tools exist, and wire deterministic `discovery_triage.py` + `witness_inconsistency.py` + narrative missing-evidence reference detection into `/matters/{slug}/triage`.
  3. **Unified Analytical Assistant & Live Progress (Bet C lean):** Fix Ollama vision forwarding (`images`), `num_ctx`, structured JSON `format`, and adaptive compaction budget; route `search_discovery(mode="hybrid")` through `matter_search.py` (FTS5 + canonical amounts/dates/IDs + email attachments); expose email attachment manifests in `read_email_thread` and attachment reading in `read_source`; preserve `source_refs` in `read_full_text_findings`; stop dropping valid inspected numbers from `competing_accounts`/`gaps` and display them prominently above the collapsed work trace; add currency/accounting-negative parsing and `minutes_between`/`seconds_between` timestamp math; and stream live job progress via `/answer-jobs/{job_id}/events` SSE while showing live tool messages in the Assistant Dock.
  4. **Visual Offline Courtroom Binder 2.0:** Upgrade `courtroom_binder.py`'s air-gapped `index.html` into a split-pane offline exhibit previewer with inline PDF/image/media rendering, TIFF PNG previews, bounded FFmpeg-trimmed `clips/`, hyperlinked dossiers/triage gaps, and optional `?scope=cited` selection.
- **User-visible outcome:** A defense team can drop discovery locally (even with no cloud account or GPU cluster), immediately see a deterministic triage briefing of missing Bates/narrative references and witness inconsistencies, verify any citation or compare two exhibits side-by-side against the actual rendered PDF/TIFF pages, scrub multi-hour BWC footage and mark clips without the video disappearing or reloading, use an optional local Ollama vision/tool model or cloud API with live progress streaming, and export a genuinely visual, offline courtroom binder.
- **Expected files to touch:**
  - `specs/visual-evidence-studio-and-local-first.md`
  - `install`
  - `src/case_intelligence/local_tools.py`
  - `src/case_intelligence/visual_evidence.py`
  - `src/case_intelligence/evidence_studio_routes.py`
  - `src/case_intelligence/workbench.py`
  - `src/case_intelligence/pilot_uploads.py`
  - `src/case_intelligence/extended_extract.py`
  - `src/case_intelligence/pdf_extract_helper.py`
  - `src/case_intelligence/review_bench_v2.py`
  - `src/case_intelligence/media_evidence.py`
  - `src/case_intelligence/media_preflight.py`
  - `src/case_intelligence/generator_config.py`
  - `src/case_intelligence/external_model_grants.py`
  - `src/case_intelligence/solo_runtime.py`
  - `src/case_intelligence/admin_cli.py`
  - `scripts/exculpata_install.py`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/case_assistant_table_ops.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/workbench_assistant_search.py`
  - `src/case_intelligence/workbench_assistant_vision.py`
  - `src/case_intelligence/discovery_triage.py`
  - `src/case_intelligence/courtroom_binder.py`
  - Templates: `workbench_support_pane.html`, `workbench_source_review.html`, `workbench_media_review.html`, `workbench_source_note.html`, `workbench_matter_home.html`, `workbench_assistant_trace.html`, `workbench_compare.html`, `workbench_triage.html`, `workbench_transcript_segments_partial.html`
  - Static: `evidence-studio.js`, `evidence-studio.css`, `case-intelligence.js`, `case-intelligence.css`
  - Snapshots & Tests: `tests/snapshots/import_layers.json`, `tests/snapshots/workbench_routes*.json`, `tests/test_visual_evidence_studio.py`, `tests/test_local_first_defender.py`, `tests/test_assistant_unified_upgrades.py`
- **Acceptance check:**
  - `.venv/bin/ruff check src tests scripts`
  - `make compile`
  - `make network-contract`
  - `.venv/bin/python scripts/publication-check.py`
  - Targeted suites (`test_visual_evidence_studio.py`, `test_local_first_defender.py`, `test_assistant_unified_upgrades.py`, `test_evidence_studio.py`, `test_courtroom_binder.py`, `test_solo_runtime.py`, `test_case_assistant_tools.py`, `test_workbench_assistant.py`, `test_defense_harness_phase3.py`, `test_evidence_first_search.py`, `test_api_snapshots.py`, `test_import_boundaries.py`, `test_source_size_ratchet.py`, `test_db_access_ratchet.py`, `test_exculpata_theme_contrast.py`, `test_static_asset_versioning.py`, `test_network_contract_filenames.py`, `test_documentation.py`) and `make test-fast` pass 100%.
  - Live HTTP verification of rendered PNG pages, compare/triage routes, SSE stream, and extracted offline Courtroom Binder ZIP.
- **Issue link:** Advances Operation Exculpata 2.0 tracks `#619` (Solo local install), `#620` (Split-Pane Evidence Studio), `#621` (Offline Courtroom Binder), `#622` (Trial-prep quality), and `VISION.md`.

## Problem

1. **Text-only citation & document inspection:** Clicking any citation shows raw extracted OCR text only; registered-folder PDFs/images and TIFFs have no visual preview; there is no side-by-side comparison workspace; and clicking citations in the Assistant Dock while reading a PDF navigates away from the PDF.
2. **Media review interruptions:** Playing a video across 200-segment boundaries forces a full page reload, and opening the `Clips` tab hides the `<video>`/`<audio>` player while leaving Start/End timestamps read-only.
3. **Local-first Solo barriers:** Local loopback Ollama/llama.cpp/LM Studio endpoints are rejected by the HTTPS/non-loopback policy even on `127.0.0.1` Solo nodes; Ollama assistant turns silently drop `inspect_page_image` images and omit `num_ctx`/`format`; hardcoded `/usr/bin/*` paths break non-Linux setups; owner-locked PDFs and mixed Bates-stamped PDFs lack unlock/re-OCR; and deterministic triage/inconsistency engines (`discovery_triage.py`, `witness_inconsistency.py`) lack a direct UI route.
4. **Assistant retrieval & presentation gaps:** `CaseAssistant`'s `search_discovery(mode="hybrid")` calls legacy search instead of `matter_search.py`, misses email attachments, discards `read_full_text_findings` source refs, strips valid inspected numbers from `competing_accounts`/`gaps`, hides contradictions inside collapsed `<details>`, lacks currency/timestamp math helpers, and stalls UI polling behind static stage labels.
5. **Basic offline binder:** `courtroom_binder.py` outputs a flat exhibit link list without inline preview panes, TIFF previews, or trimmed media clips.

## Root Cause

- Visual PDF/TIFF rendering lived in isolated assistant/production helpers (`workbench_assistant_vision.py`, `tiff_preview.py`) rather than a shared authorized studio rendering boundary.
- `solo_runtime.py` reused container-focused remote endpoint validation (`validate_generator_url`) without an explicit, loopback-only Solo profile, and `./install` bypassed `.venv/bin/python`.
- `CaseAssistant` evolution landed in stacked slices (`#585`–`#655`) leaving `search_discovery(mode="hybrid")` on legacy `bench.search`, `evidence-studio.js` scoped to `/matters/{slug}` only, and `discovery_triage.py` unwired in the web router.

## Approach

- Extract focused modules (`local_tools.py`, `visual_evidence.py`, `workbench_assistant_search.py`, `case_assistant_table_ops.py`) to respect all source line-count ratchets (`tests/snapshots/source_line_counts.json`, 1,500-line ceiling) and import-layer boundaries (`tests/snapshots/import_layers.json`).
- Keep 100% server-side authorization (`authorized_matter`), SHA-256 post-read original verification (`E1`), zero-egress defaults (`L1`/`L3`), explicit local loopback opt-in isolated to Solo (`CASE_INTELLIGENCE_SOLO_LOCAL_LOOPBACK=1` + numeric loopback address check), and `--x-*` tokenized CSS with zero hex literals.

## What Could Break

- `tests/test_network_contract_filenames.py` and `make network-contract` if any bare host/IP literals are introduced outside allowed patterns.
- `tests/test_source_size_ratchet.py` on tight modules (`workbench.py`, `case_assistant_tools.py`, `workbench_assistant.py`, `pilot_uploads.py`, `generation.py`).
- `tests/test_evidence_studio.py`, `tests/test_review_usability_repairs.py`, `tests/test_courtroom_binder.py`, `tests/test_case_assistant_tools.py`, and `tests/test_api_snapshots.py`.

## Proof Test

- Dedicated synthetic test suites (`tests/test_visual_evidence_studio.py`, `tests/test_local_first_defender.py`, `tests/test_assistant_unified_upgrades.py`) plus full `make check-fast` / `make test-fast`, publication checks, and live HTTP artifact verification.
