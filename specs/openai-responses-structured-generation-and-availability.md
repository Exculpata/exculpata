# OpenAI Responses Support for Structured Generation, Schema Probing, Availability, and Focused Reports

## Kickoff

- **Goal (user-visible outcome):** Allow operators using hosted OpenAI Responses models (e.g., `api.openai.com` with `--external-generator openai`) to pass startup schema checks and run focused Report compilation, cited Q&A, source classification, and question drafting over stateless `POST /v1/responses`—while surfacing sanitized availability diagnostics at the Report compilation guard and distinguishing transport/tunnel/timeout/schema-refused causes without weakening fail-closed checks or leaking secrets, hosts, or case text.
- **Expected files to touch:**
  - `specs/openai-responses-structured-generation-and-availability.md`
  - `src/case_intelligence/generator_responses.py` (new `modules.answers` helper)
  - `src/case_intelligence/generator_schema.py`
  - `src/case_intelligence/generation_errors.py`
  - `src/case_intelligence/generation.py`
  - `src/case_intelligence/generator_completion.py`
  - `src/case_intelligence/report_compilation.py`
  - `src/case_intelligence/question_generation.py`
  - `tests/snapshots/import_layers.json`
  - `tests/test_openai_responses_structured_generation.py` (new synthetic regression suite)
- **Acceptance check:**
  1. Synthetic regressions fail on `ff312b1` and pass after this change:
     - `probe_schema_enforcement` routes `openai` Responses mode (`api.openai.com` or `CASE_INTELLIGENCE_OPENAI_ASSISTANT_API=responses`) to stateless `POST /v1/responses` (`store=false`, `text.format`), verifying strict schema enforcement instead of falsely latching `status="refused"` against `/v1/chat/completions`.
     - `OpenAICompatibleGenerator.generate()`, `OpenAICompatibleGenerator.classify_source()`, and `question_generation.generate_question_draft()` route Responses mode to stateless `POST /v1/responses` (`store=false`, `text.format`, `refuse_tool_request` enforcing tool-free + `store!=True`) while preserving local Draft 2020-12 schema validation and keeping `vllm`/`llamacpp`/`lmstudio`/`ollama` and custom hosts on `/v1/chat/completions` / `/api/chat`.
     - `generator_available()` logs sanitized diagnostics on every failure path (including `schema_refused` and `model_unavailable`), classifies transport errors into closed-vocabulary detail codes (`timeout`, `tunnel_rejected`, `tls_error`, `destination_rejected`, `network_error`) without leaking raw exception strings, and supports bounded `GET /v1/models/{model}` verification in Responses mode when `/v1/models` omits an alias or exceeds response bounds.
     - `compile_report()` logs and surfaces the sanitized `_last_availability_diagnostic` summary when `focused` multi-item compilation stops at `generator.available`, and succeeds end-to-end against a mocked Responses-only OpenAI server.
  2. Existing `test_openai_standard_dialect.py`, `test_openai_responses_assistant.py`, `test_walkthrough_live_fixes.py`, `test_report_compilation.py`, `test_generation.py`, `test_source_size_ratchet.py`, `test_import_boundaries.py`, and `network-contract.py` pass cleanly.
- **Issue link:** Track 2 follow-up to live walkthrough findings on `ff312b1` (open issue / PR to be linked on push).

## Problem

On `ff312b1`, Case Assistant tool jobs succeeded on hosted OpenAI (`api.openai.com`) via `OpenAIResponsesAssistantClient` (`/v1/responses`), yet compiling a focused multi-item Report failed at `report_compilation.py:303-317` with `"Topic relevance could not be checked."`, while process logs recorded `"Generator availability failed: category=gateway_transport status=- request_id=-"` with no detail distinguishing tunnel/timeout/policy failure, and `report_compilation.py` discarded `generator.client._last_availability_diagnostic`.

## Root cause

1. `#644`/`#647`/`#648` migrated only `CaseAssistant` to `/v1/responses`. All non-assistant structured-generation paths—`probe_schema_enforcement()`, `OpenAICompatibleGenerator.generate()` (used by focused Report compilation), `OpenAICompatibleGenerator.classify_source()`, and `generate_question_draft()`—still hardcoded `/v1/chat/completions`.
2. On a Responses-only OpenAI model, startup `probe_schema_enforcement` received HTTP 400/404 from `/v1/chat/completions`, swallowed the error as `{}` in `_urllib_transport`, and latched `schema_mode="refused"`, causing `generator.available` to return `False` before any report classification call ran (without logging a sanitized availability warning).
3. `report_compilation.py` raised `"Topic relevance could not be checked."` without inspecting or surfacing `generator.client._last_availability_diagnostic`, and `GeneratorFailureDiagnostic` collapsed all non-HTTP transport errors (`TimeoutError`, `SSLError`, proxy 503/403 tunnel failure, `DestinationRejected`) into bare `category=gateway_transport status=-`.
4. `generator_available()` only checked `GET /v1/models` list membership, without checking `GET /v1/models/{model}` in Responses mode when an alias is omitted or the list exceeds `MAX_RESPONSE_BYTES`.

## Approach

1. **Unify Responses routing across structured generation and schema probing:**
   - Extend `schema_chat_request()` and `probe_schema_enforcement()` in `generator_schema.py` to accept `endpoint` and route Responses mode (`openai_assistant_api(...) == "responses"`) to stateless `POST /v1/responses` (`store=False`, `text=openai_responses_text_format(...)`, `max_output_tokens=...`), parsing Responses `output`/`output_text` in `_message_content()`.
   - Extend `refuse_tool_request()` in `generator_schema.py` to also refuse `store is True` and Responses `input` items of type `function_call` / `function_call_output`.
   - Extract `src/case_intelligence/generator_responses.py` (`modules.answers`) to build and parse stateless `/v1/responses` structured-generation payloads for `OpenAICompatibleGenerator.generate()`, `classify_source()`, and `question_generation.generate_question_draft()`, keeping `generation.py` <= 1,500 lines.
2. **Enrich sanitized availability diagnostics without weakening fail-closed checks:**
   - Add an optional closed-vocabulary `detail_code` field to `GeneratorFailureDiagnostic` (`timeout`, `tunnel_rejected`, `tls_error`, `destination_rejected`, `network_error`, `schema_refused`, `model_not_listed`) and classify transport exceptions cleanly inside `_bounded_json_get` and `_bounded_json_request` without reading response bodies or logging raw exception messages.
   - Log sanitized availability warnings in `generator_available()` for `schema_refused` and `model_unavailable` as well as HTTP/transport failures, and add bounded `GET /v1/models/{model}` fallback strictly in Responses mode when `/v1/models` returns 200 without a match or exceeds `MAX_RESPONSE_BYTES`.
   - In `report_compilation.py`, inspect `generator.client._last_availability_diagnostic` when `focused and not model_available and len(selected_work) > 1`, emit a sanitized log line, and append `diag.summary()` to the `CompilationProblem` message.

## What it could break

- Existing tests mocking `/v1/chat/completions` on loopback (`test_openai_standard_dialect.py`, `test_generation.py`, `test_generator_thinking.py`)—mitigated because `openai_assistant_api()` selects `"responses"` only for `server="openai"` on `api.openai.com` or when `CASE_INTELLIGENCE_OPENAI_ASSISTANT_API=responses` is explicitly set.
- Existing tests asserting exact `GeneratorFailureDiagnostic.summary()` wording (`test_walkthrough_live_fixes.py`)—mitigated by keeping `detail_code` optional (`""` default) and appending `(detail_code)` only when present on non-HTTP/specific failures.
- Source-size ratchet (`generation.py` is at 1,496 lines)—mitigated by placing Responses payload/response helpers in `src/case_intelligence/generator_responses.py` and registering it in `tests/snapshots/import_layers.json`.

## Proof

- Failing-first synthetic suite `tests/test_openai_responses_structured_generation.py` exercising a Responses-only server (rejecting `/v1/chat/completions` with HTTP 404):
  1. `probe_schema_enforcement` passes over `/v1/responses` (`store=False`, `text.format`).
  2. `OpenAICompatibleGenerator.generate()`, `classify_source()`, and `draft_questions()` succeed over `/v1/responses`, enforce local Draft 2020-12 schema rejection, and refuse `store=True` / tool payloads via `refuse_tool_request`.
  3. Focused `compile_report(kind="topic", ...)` with multiple saved items succeeds end-to-end against the Responses-only server.
  4. When unavailable, `compile_report` surfaces the sanitized `_last_availability_diagnostic` (including closed-vocabulary transport detail codes like `tunnel_rejected` and `timeout`) without leaking secrets, URLs, or case text.
  5. `GET /v1/models/{model}` fallback works in Responses mode when `/v1/models` omits an alias, while HTTP 404 still fails closed as `model_unavailable`.
