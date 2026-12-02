# Design Note: Cloud-API Defense Harness & Meridian Ledger Walkthrough Demo

## Kickoff

- **Goal (restated in own words):** Level up the single Case Assistant into a deeper criminal-defense investigative harness (especially effective on cloud APIs like OpenAI while benefiting local models too) and add a rich, wholly synthetic white-collar defense walkthrough corpus (`demo_data/meridian-ledger/`) that can be preloaded in one command via `exculpata up --demo meridian-ledger` for long-form demos.
- **User-visible outcome:** Running `OPENAI_API_KEY=... .venv/bin/exculpata up --demo meridian-ledger --external-generator openai --external-generator-model gpt-4o --confirm-remote-generator` boots a preloaded synthetic matter featuring the `VISION.md` 10% ownership test case, witness impeachment contradictions, a Brady/Giglio disclosure candidate, missing Bates gaps, and an unreadable file, driven by a deeper multi-turn defense-investigator assistant (up to 18 turns default on cloud APIs, configurable via `CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS`) and documented in `docs/WALKTHROUGH_DEMO.md`.
- **Expected files to touch:**
  - `specs/defense-harness-and-walkthrough.md`
  - `src/case_intelligence/case_assistant.py`
  - `src/case_intelligence/workbench_assistant.py`
  - `src/case_intelligence/solo_runtime.py`
  - `src/case_intelligence/admin_cli.py`
  - `demo_data/meridian-ledger/*`
  - `docs/WALKTHROUGH_DEMO.md`
  - `tests/test_case_assistant.py`
  - `tests/test_solo_runtime.py`
- **Acceptance check:**
  - `pytest -q tests/test_case_assistant.py tests/test_solo_runtime.py tests/test_documentation.py tests/test_publication_wording_gate.py`
  - `make compile`, `make network-contract`, `make publication-check`, `ruff check`.
  - Real `build_solo_app` + `seed_solo_demo_matter("meridian-ledger")` ingests all synthetic records cleanly, preserves the deliberately damaged file as unreadable, and leaves no stray temp files or secrets.
- **Issue link:** Extends #619 and #627 (builds on PR #629).

## Problem

1. **Assistant turn budget & investigator posture:** `workbench_assistant.py` hardcodes `max_turns=12` and 8 turns of history regardless of whether the operator is running a local small model or a large-context cloud API (`openai`), and `_SYSTEM_PROMPT` does not systematically direct the assistant to separate direct observation from secondhand accounts, cross-check witness impeachment contradictions, audit missing Bates ranges/attachments, or surface reviewer-gated disclosure candidates.
2. **Demo corpus depth:** `demo_data/harbor-street/` is a small synthetic parcel-transfer set suited for quick offline checks, not a rich long-form defense walkthrough showcasing the `VISION.md` 10% ownership calculation across a share dilution, wire-authorization impeachment, Brady/Giglio disclosure review, missing Bates gaps, and Offline Courtroom Binder export.

## Root Cause

- `assistant_max_turns` was never parameterized by dialect or operator environment, and `exculpata up` had no `--demo` preloader to seed a persistent Solo workspace with a walkthrough matter.

## Approach

1. **Defense Harness upgrades (`src/case_intelligence/case_assistant.py`, `src/case_intelligence/workbench_assistant.py`):**
   - Keep one assistant with zero modes (`VISION.md`).
   - Strengthen `_SYSTEM_PROMPT` with explicit criminal-defense investigative discipline: check matter inventory and production completeness, read originals rather than stopping at snippets, compute all arithmetic/ownership percentages/running balances/date intervals via `query_table` and `calculate`, separate direct observation from secondhand/estimates, surface witness contradictions in `competing_accounts`, flag missing Bates ranges/attachments/unreadable files in `gaps`, and propose reviewer-gated `proposals` (including `category="disclosure"` candidates when supported by inspected originals).
   - Add `assistant_max_turns(client)` in `workbench_assistant.py`: defaults to `18` for `schema_server == "openai"` and `12` for local servers, overridable via `CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS` (clamped `4..32`), and increase conversation history window to 12 messages.
2. **Rich Synthetic Walkthrough Corpus (`demo_data/meridian-ledger/`) + Solo `--demo` loader (`src/case_intelligence/solo_runtime.py`, `src/case_intelligence/admin_cli.py`):**
   - Create 13 wholly synthetic records (DAT load file, charging summary, board minutes with a 1,000,000 -> 1,250,000 share dilution, shareholder ledger CSV, wire ledger CSV, bank confirmation, 3-message `@example.test` email thread, two conflicting witness statements, investigator forensic-accounting Brady/Giglio note, timestamped interview transcript, and one deliberately damaged file) with an intentional missing Bates gap (`DEF-000011`–`DEF-000012`).
   - Add `--demo meridian-ledger|harbor-street` to `exculpata up`, seeding the matter once into the persistent Solo workspace if no matters exist yet (never overwriting existing user matters).
   - Document the end-to-end recording script in `docs/WALKTHROUGH_DEMO.md`.

## What Could Break

- Existing Case Assistant tests asserting prompt or loop behavior (`tests/test_case_assistant.py`).
- Publication gate (`scripts/publication-check.py`) scanning `demo_data/meridian-ledger/` (must be 100% synthetic, `example.test` emails, no real identifiers or private IPs).
- Documentation link checker (`tests/test_documentation.py`) and `make network-contract`.

## Proof Test

- Unit tests verifying `assistant_max_turns` defaults (18 for `openai`, 12 for local), env override clamping (`4..32`), and enhanced investigator prompt guidance.
- Integration test verifying `seed_solo_demo_matter` ingests `demo_data/meridian-ledger/` into a real SQLite Solo workbench, leaves the damaged file visible as unreadable, and is idempotent when a matter already exists.
- Full `make publication-check`, `make network-contract`, `tests/test_documentation.py`, and `tests/test_case_assistant.py`.
