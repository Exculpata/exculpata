# Design Note: 100X Defense Harness Phase 1 — Strict Final-Turn Schema, Prompt Caching & Defense Investigation Tools

## Kickoff

- **Goal (restated in own words):** Upgrade the single `CaseAssistant` with (1) strict JSON schema enforcement on the final synthesis turn (`tools=()`) and privacy-safe OpenAI prompt caching (`prompt_cache_key` keyed on SHA-256 of `matter_id`), and (2) three new read-only defense investigation tools (`get_evidence_graph`, `list_witness_inconsistencies`, `audit_missing_references`) plus `get_case_knowledge(section="purpose")` so cloud and local models can traverse entity/assertion graphs, surface saved witness contradictions, and audit missing Bates/attachment/exhibit references in a single verified loop.
- **User-visible outcome:** Multi-turn cloud investigations (OpenAI `gpt-4o`, `gpt-5`, `o3`, etc.) and local models stop failing on unparseable final-turn JSON, benefit from prompt caching across turns, and can autonomously call `get_evidence_graph`, `list_witness_inconsistencies`, and `audit_missing_references` (with exact `SourceRef`s and deterministic `CalculationReceipt`s) without adding any UI modes.
- **Expected files to touch:**
  - `specs/defense-harness-phase1.md`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/case_assistant_tools.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `tests/test_case_assistant.py`
  - `tests/test_case_assistant_tools.py`
- **Acceptance check:**
  - `pytest -q tests/test_case_assistant.py tests/test_case_assistant_tools.py tests/test_solo_runtime.py tests/test_import_boundaries.py tests/test_db_access_ratchet.py`
  - `ruff check`, `make compile`, `make network-contract`, pre-push publication guard.
- **Issue link:** Phase 1 of 100X Defense Harness (follows #629 and #630).

## Problem

1. **Fragile final synthesis & uncached multi-turn prompts:** `OpenAIAssistantClient.complete_turn()` does not send `response_format` when `tools=()` on the final synthesis turn, so a model can spend 15+ turns investigating and still return prose or malformed JSON that triggers abstention. It also omits `prompt_cache_key`, re-paying full prompt-prefix cost on every tool turn.
2. **Existing defense modules unreachable from `CaseAssistant`:** `EvidenceGraphService` (`evidence_graph.py`), `WitnessInconsistencyService` (`witness_inconsistency.py`), and `matter_purpose` are already built and tested in Exculpata, yet `ALLOWED_TOOLS` cannot call them, and there is no deterministic tool to audit missing/unproduced Bates or attachment references across inspected sources.

## Root Cause

- `OpenAIAssistantClient` treated tool-calling turns and the final `tools=()` synthesis turn identically, and `ALLOWED_TOOLS` only exposed basic document/table/email/transcript reads.

## Approach

1. **Strict final-turn JSON schema & privacy-safe prompt caching (`case_assistant.py`):**
   - Define `ASSISTANT_FINAL_SCHEMA` matching the exact verified JSON contract (`answerable`, `summary`, `findings`, `gaps`, `competing_accounts`, `proposals`).
   - When `tools` is empty (`not tools`) in `OpenAIAssistantClient.complete_turn()`, attach `response_format = openai_response_format("case_assistant_answer", ASSISTANT_FINAL_SCHEMA, server=self.schema_server)` so both OpenAI cloud and local vLLM/llama.cpp servers enforce valid JSON on the synthesis turn.
   - Accept optional `prompt_cache_key` (derived from `hashlib.sha256(matter_id)` — never raw matter title or text) for `schema_server == "openai"` to enable OpenAI prompt caching across multi-turn investigations.
2. **New read-only tools in `ALLOWED_TOOLS` (`case_assistant_tools.py`, `workbench_assistant.py`):**
   - `get_evidence_graph`: look up an entity by `entity_id` or `name_query` and return its paginated `EvidenceGraphService.neighborhood(...)` (aliases, roles, supporting and competing accounts, with `SourceRef`s).
   - `list_witness_inconsistencies`: call `WitnessInconsistencyService.find(matter_id, actor_id)` to return deterministic time/place/quantity conflicts across attributed accounts with verified `SourceRef`s and review state.
   - `audit_missing_references`: deterministic audit combining failed/unreadable sources, Bates gaps from `inspect_production`, email attachments not present as ready sources, and explicit Bates labels cited in text that do not resolve to any admitted source, returning a `CalculationReceipt` (`operation="reference_audit"`).
   - Wire `section="purpose"` in `WorkbenchToolBackend.get_case_knowledge(...)`.

## What Could Break

- Existing `test_case_assistant.py` and `test_case_assistant_tools.py` asserting exact `ALLOWED_TOOLS` set or payload keys on `complete_turn`.
- `tests/test_import_boundaries.py` and `tests/test_db_access_ratchet.py`.

## Proof Test

- Synthetic unit and integration tests verifying:
  - `OpenAIAssistantClient.complete_turn(..., tools=())` attaches strict `response_format` and hashed `prompt_cache_key` (no raw matter name), while tool-calling turns omit `response_format`.
  - `get_evidence_graph`, `list_witness_inconsistencies`, and `audit_missing_references` enforce matter authorization, return structured verified results + `CalculationReceipt`, and surface missing Bates (`DEF000011`–`DEF000012`) on `meridian-ledger`.
