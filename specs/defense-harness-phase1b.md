# Design Note: 100X Defense Harness Phase 1B — Structured Trial-Prep Proposals & Multi-Provider Cloud API Adapters

## Kickoff

- **Goal (restated in own words):** Extend the single `CaseAssistant` with (1) three structured, attorney-gated trial-prep proposal categories (`discovery_demand`, `witness_dossier`, `element_map`) in `case_assistant_proposals.py` that flow directly into case memory, `report_compilation.py`, and `courtroom_binder.py`, and (2) native `AnthropicAssistantClient` (`/v1/messages` with ephemeral prompt caching) and `GeminiAssistantClient` (`/v1beta/models/{model}:generateContent` with strict final-turn JSON schema) routed through the exact same `SoloEgressRelay`, `generator_transport.py`, `validate_assistant_tool_payload`, and per-matter grant gate.
- **User-visible outcome:** Attorneys can connect Exculpata Solo or Docker to **Anthropic Claude** (`--external-generator anthropic`) or **Google Gemini** (`--external-generator gemini`) in one command alongside OpenAI and local models, and the single Case Assistant can propose cited, attorney-gated **Discovery Deficiency Demands**, **Witness Cross-Examination Dossiers**, and **Element-by-Element Proof Maps** that save into case memory and export into reports and the Offline Courtroom Binder without adding any UI modes.
- **Expected files to touch:**
  - `specs/defense-harness-phase1b.md`
  - `src/case_intelligence/case_assistant_proposals.py`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/generator_config.py`
  - `src/case_intelligence/solo_runtime.py`
  - `config/egress-allowlist.toml`
  - `tests/test_defense_harness_phase1b.py`
- **Acceptance check:**
  - `.venv/bin/pytest -q tests/test_defense_harness_phase1b.py tests/test_defense_harness_phase1.py tests/test_case_assistant.py tests/test_case_assistant_tools.py tests/test_solo_runtime.py tests/test_import_boundaries.py tests/test_db_access_ratchet.py`
  - `.venv/bin/ruff check`, `make compile`, `make network-contract`, pre-push publication guard.
- **Issue link:** Phase 1B of 100X Defense Harness (follows #629, #630, #632).

## Problem

1. **Flat proposal categories limit trial-prep work product:** `case_assistant_proposals.py` only accepts `case_theory`, `contradiction`, `timeline_event`, and `disclosure_review`. When an attorney asks the assistant to audit missing discovery, prepare a witness cross-examination dossier, or map elements of a charge/defense, the resulting proposals cannot be typed as `discovery_demand`, `witness_dossier`, or `element_map`.
2. **Cloud API support is OpenAI-only:** `case_assistant.py` only implements `OpenAIAssistantClient` and `OllamaAssistantClient`, and `solo_runtime.py` / `generator_config.py` do not accept `anthropic` or `gemini` cloud APIs even though many defense teams hold Anthropic or Google AI API credits.

## Root Cause

- `PROPOSAL_CATEGORIES` had not been extended for structured trial-prep work product, and the assistant client layer had no native adapters for the Anthropic Messages API or Google Gemini `generateContent` API.

## Approach

1. **Structured Trial-Prep Proposals (`case_assistant_proposals.py`, `case_assistant.py`):**
   - Add `discovery_demand` (`"Discovery deficiency demand candidate"`, storage `("issue", "needs_review")`), `witness_dossier` (`"Witness cross-examination dossier candidate"`, storage `("note", "suggested")`), and `element_map` (`"Element proof map candidate"`, storage `("issue", "needs_review")`) to `PROPOSAL_CATEGORIES`, `CATEGORY_LABELS`, and `CATEGORY_STORAGE`.
   - Enforce identical strict original-span citation + `CalculationReceipt` grounding and prohibited-disclosure wording checks.
   - Mention the trial-prep proposal categories in `_SYSTEM_PROMPT`.
2. **Multi-Provider Cloud Adapters (`case_assistant.py`, `workbench_assistant.py`, `generator_config.py`, `solo_runtime.py`, `config/egress-allowlist.toml`):**
   - Add `AnthropicAssistantClient` (`/v1/messages`, `x-api-key`, `anthropic-version: 2023-06-01`, `cache_control: {"type": "ephemeral"}` on system prompt and last tool definition, translating tool definitions, `tool_use` / `tool_result` blocks, and validating allowlisted tools via `validate_assistant_tool_payload` before egress).
   - Add `GeminiAssistantClient` (`/v1beta/models/{model}:generateContent`, `x-goog-api-key`, translating tool definitions to `functionDeclarations`, `functionCall` / `functionResponse`, attaching `responseMimeType: "application/json"` on the final `tools=()` synthesis turn, and validating allowlisted tools before egress).
   - Wire `"anthropic"` and `"gemini"` in `generator_config.py`, `solo_runtime.py` (default origins `https://api.anthropic.com` and `https://generativelanguage.googleapis.com`, env keys `ANTHROPIC_API_KEY` / `GEMINI_API_KEY`), `workbench_assistant.py` (`assistant_max_turns` = 18 for cloud providers `openai`/`anthropic`/`gemini`, client factory dispatch), and reviewed AST entries in `config/egress-allowlist.toml`.

## What Could Break

- Existing tests asserting exact `OPENAI_SERVERS` or `PROPOSAL_CATEGORIES` sets.
- `make network-contract` for the new `api.anthropic.com` and `generativelanguage.googleapis.com` literals.
- `tests/test_import_boundaries.py` and `tests/test_db_access_ratchet.py`.

## Proof Test

- Synthetic unit and integration tests verifying:
  - `build_verified_proposals` accepts cited `discovery_demand`, `witness_dossier`, and `element_map` proposals (including `calculation_ids`), drops uncited ones, and maps them to reviewer-gated storage types.
  - `AnthropicAssistantClient` and `GeminiAssistantClient` serialize tools/history/results cleanly, send prompt-caching / JSON synthesis directives, refuse non-allowlisted tools via `validate_assistant_tool_payload`, and parse tool-call + final JSON turns.
  - `SoloGeneratorConfig` validates `--external-generator anthropic` and `--external-generator gemini` with required `--confirm-remote-generator` and API key checks.
