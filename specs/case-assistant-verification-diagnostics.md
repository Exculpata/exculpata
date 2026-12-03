# Case Assistant Verification Diagnostics, Citation/Calculation Contract, and Meridian-Ledger Regressions

## Kickoff

- **Goal (user-visible outcome):** Make Case Assistant investigations on discovery ledgers, corporate minutes, and email threads reliably produce verified findings with grounded calculation receipts and clickable citations—while adding sanitized, split per-reason diagnostics so any omitted finding or dropped receipt can be diagnosed immediately without weakening verification or logging source text, prompts, or raw model responses.
- **Expected files to touch:**
  - `specs/case-assistant-verification-diagnostics.md`
  - `src/case_intelligence/case_assistant_verification.py` (new `modules.answers` helper)
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `tests/snapshots/import_layers.json`
  - `tests/test_case_assistant_verification_diagnostics.py` (new synthetic regression suite)
- **Acceptance check:**
  1. Synthetic regressions fail on `ff312b1` and pass after this change:
     - `calculate` tool schema declares explicit `source_refs` object properties (`document_id`, `source_name`, `location`, `source_version_id`).
     - `MatterToolRuntime.invoke("calculate", ...)` validates supplied `source_refs` against inspected spans at call time, returning an actionable error (listing only inspected location metadata, never source text) instead of returning `"ok"` with a receipt that will later be dropped silently.
     - `read_source`, `query_table`, and `read_email_thread` return canonical, copyable `source_ref` metadata, and `read_email_thread` exposes inspected `"Email headers"` spans alongside body spans so email dates/subjects/headers are verifiable.
     - Core verifier (`case_assistant.py`) and Workbench citation projection (`workbench_assistant.py`) report split, sanitized, per-reason drop counters for both findings and receipts (`verification_diagnostics`) and log only counts and fixed reason keys (never source text, prompts, numbers, or raw model output).
     - Lossless calendar-date equivalence (ISO `YYYY-MM-DD` <-> prose month-day-year) and exact `HH:MM:SS` -> `HH:MM` clock-time grounding pass without licensing wrong dates, wrong minutes, or ungrounded quantities.
     - End-to-end synthetic `meridian-ledger` tests prove Vale's `9.60%` and Sable Crest's `11.20%` ownership calculations, wire impeachment findings, and disclosure review findings survive verification with grounded `CalculationReceipt`s and clickable `WorkbenchCitation`s.
  2. All existing assistant, ratchet (`test_source_size_ratchet.py`, `test_import_boundaries.py`, `test_db_access_ratchet.py`), fixture-write policy, and publication checks pass.
- **Issue link:** Track 1 follow-up to live walkthrough findings on `ff312b1` (open issue / PR to be linked on push).

## Problem

Live walkthrough runs on `demo_data/meridian-ledger/` at commit `ff312b1` completed all three Case Assistant jobs (`ownership`, `wire`, `disclosure`) with `model_called=true`, `answerable=false`, zero verified claims, and `6`, `9`, and `7` omitted findings respectively:

1. Four early `calculate` calls failed with `"Source reference requires document_id, source_name, and location."` Later `calculate` calls returned `"ok"`, yet the final saved answer retained only `production_summary` and `reference_audit` receipts and dropped Vale's `9.60%` and Sable Crest's `11.20%`.
2. Wire and disclosure work traces surfaced Maren Holt's contradictory statements and the Bates gap, yet every model finding was omitted (leaving only one deterministically detected memo-based disclosure candidate).
3. Saved output collapsed core verifier omissions and Workbench citation-projection omissions into a single integer (`omitted_findings`), with no per-reason breakdown or receipt-drop visibility.

## Root cause

Code inspection at `ff312b1` revealed four compounding defects:

1. **Underspecified `calculate` tool schema and late-only ref validation:** `TOOL_DEFINITIONS` declared `calculate.inputs[].source_refs.items` as a bare `{"type": "object"}` with no properties. Moreover, `MatterToolRuntime._dispatch("calculate", ...)` accepted arbitrary non-empty `source_refs` as `"ok"` without checking `self._inspected`, causing `_grounded_receipts()` to drop those receipts silently at the end—which then cascaded and rejected every finding citing those `calculation_ids`.
2. **Unenforced final citation schema on normal completion:** `_SYSTEM_PROMPT` did not specify the `{document_id, source_name, location, source_version_id}` citation object shape, and `CaseAssistant.investigate()` skipped the strict-schema `tools=()` pass whenever the model emitted *any* JSON object (`_has_json_object`), even if its `citations` were strings or missing required keys.
3. **Exact-location and lossless-format traps on real discovery fixtures:**
   - Text units use a Unicode en-dash (`Lines 1–27`), whereas models routinely write ASCII hyphens (`Lines 1-27`).
   - `read_email_thread` excluded `"Email headers"`, so email `Date:` and `Subject:` metadata never entered `inspected_refs` or `inspected_texts`.
   - `_NUMBER_RE` tokenized ISO dates (`2035-02-18`, `2035-03-14`) and `HH:MM:SS` timestamps (`16:42:11`, `16:48:00`) as single opaque strings, rejecting faithful prose restatements (`February 18, 2035`, `March 14, 2035`, `16:42`, `16:48`) even when citing the exact source.
4. **No split, sanitized per-reason diagnostics:** Core verifier omissions, dropped receipts, and Workbench citation-projection omissions were collapsed into one count without per-reason attribution.

## Approach

1. **Extract `src/case_intelligence/case_assistant_verification.py` (`modules.answers`)** to keep `case_assistant.py`, `case_assistant_tools.py`, and `workbench_assistant.py` under the 1,500-line ratchet while centralizing:
   - Fixed, content-free reason constants and sanitized warning logging (integer counts and reason keys only—never source text, filenames, prompts, numbers, or raw model responses).
   - Canonical inspected-reference indexing and resolution (`resolve_inspected_ref`), including fail-closed dash normalization (`-` <-> `–`) only when resolving uniquely to an already-inspected canonical `SourceRef` for the same `document_id`.
   - Lossless calendar-date matching (`YYYY-MM-DD` <-> `Month D, YYYY` <-> `D Mon YYYY`) and exact `HH:MM:SS` -> `HH:MM` clock-time grounding that scrub only exact-matched date/time spans before strict numeric subset checking (never leaking individual day/year/minute digits into `allowed_nums`).
2. **Enforce `calculate` contracts at tool call time and expose copyable `source_ref`s:**
   - Declare explicit `source_refs` item properties in `TOOL_DEFINITIONS` for `calculate`.
   - Attach canonical `source_ref` objects on `read_source` pages, `query_table` results, and `read_email_thread` spans.
   - Validate supplied `calculate` `source_refs` against `self._inspected` in `MatterToolRuntime._dispatch` (after authorization/scope checks) and canonicalize resolved refs on the stored `CalculationReceipt`.
3. **Preserve email header provenance in `read_email_thread`:**
   - Keep `msg["location"]` and `msg["body"]` pointed at the primary body span (preserving existing behavior), while also returning `msg["header_span"]` (when present) and registering its `WorkbenchCitation`, `SourceRef`, and `inspected_texts`.
4. **Harden final JSON formatting and split diagnostics:**
   - Document `{document_id, source_name, location, source_version_id}` in `_SYSTEM_PROMPT`.
   - Trigger the single strict-schema `tools=()` formatting turn when a normal-turn JSON response contains findings with non-object citations or citations missing `document_id`/`location`.
   - Record split per-reason counters on `AssistantInvestigationResult` (`omitted_by_reason`, `receipts_dropped_by_reason`) and in `_result_to_answer` (`payload["case_assistant"]["verification_diagnostics"]` separating `verifier_*` from `workbench_*`).

## What it could break

- Existing tests asserting `read_email_thread` cites the body span (not `"Email headers"`) on `msg["location"]`—mitigated by keeping `msg["location"]` / `msg["body"]` on the body span and adding `header_span` separately.
- Existing tests calling `MatterToolRuntime.invoke("calculate", ...)` without `source_refs` or with out-of-scope document IDs—mitigated by running document-scope checks first and validating `source_refs` only when provided.
- Existing scripted model tests omitting `"proposals"` or `"source_version_id"`—mitigated by triggering the strict-schema repair pass only when findings have structurally unusable citations (non-mapping or missing `document_id`/`location`).
- Source-size and import-layer ratchets—mitigated by extracting `case_assistant_verification.py` and registering it in `tests/snapshots/import_layers.json`.

## Proof

- Failing-first synthetic test suite `tests/test_case_assistant_verification_diagnostics.py` covering:
  1. `calculate` tool schema structure and early uninspected/mismatched `source_refs` rejection.
  2. Split core-verifier vs. Workbench-projection drop counters (both findings and receipts) and sanitized logging assertions (verifying zero leakage of synthetic secret/source text, prompts, or raw model content).
  3. Lossless calendar-date and `HH:MM:SS` -> `HH:MM` grounding plus negative tests proving wrong dates, wrong minutes, and standalone day/year numbers still fail closed.
  4. Malformed-citation JSON triggering the strict-schema `tools=()` formatting turn.
  5. End-to-end synthetic `meridian-ledger` runs (ownership with Vale `9.60%` and Sable Crest `11.20%`, wire impeachment with `read_email_thread` headers + bank confirmation, and disclosure review) proving `answerable=True`, `omitted_findings=0`, grounded `CalculationReceipt`s, and clickable `WorkbenchCitation`s.
