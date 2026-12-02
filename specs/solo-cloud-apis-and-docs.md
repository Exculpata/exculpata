# Design Note: One-Command Solo Cloud API Harness & Streamlined Docs

## Kickoff

- **Goal (restated in own words):** Make connecting Exculpata Solo (`exculpata up` / `./install --solo`) to hosted OpenAI and other operator-managed HTTPS model APIs a seamless one-command experience without weakening any egress, TLS, consent, or per-matter grant boundary, and streamline `README.md`, `docs/INSTALL.md`, and `docs/MODEL_CONFIGURATION.md` so new users immediately see the 60-second solo install, Split-Pane Evidence Studio, Case Assistant, Brady/Giglio review, and Courtroom Binder capabilities.
- **User-visible outcome:** A solo practitioner or evaluator can run `OPENAI_API_KEY=... exculpata up --external-generator openai --external-generator-model gpt-4o --confirm-remote-generator` (or `./install --solo ...`) in one terminal and immediately use the full tool-using Case Assistant over a loopback-only CONNECT egress relay, while the README and install playbook present clear, current onboarding without legacy-migration clutter or outdated dual launch videos.
- **Expected files to touch:**
  - `specs/solo-cloud-apis-and-docs.md`
  - `deploy/egress-proxy/proxy.py`
  - `src/case_intelligence/solo_runtime.py`
  - `src/case_intelligence/admin_cli.py`
  - `scripts/exculpata_install.py`
  - `tests/test_solo_runtime.py`
  - `README.md`
  - `docs/INSTALL.md`
  - `docs/MODEL_CONFIGURATION.md`
- **Acceptance check:**
  - `pytest -q tests/test_solo_runtime.py tests/test_documentation.py tests/test_branding.py tests/test_pilot_acceptance_docs.py tests/test_compat_contracts.py tests/test_import_boundaries.py tests/test_oss_installer.py`
  - `make check-fast` passes cleanly.
  - Real loopback `SoloEgressRelay` + `build_solo_app` synthetic verification confirms relay binds strictly to `127.0.0.1`, refuses unauthorized hosts, never receives `OPENAI_API_KEY`, and shuts down cleanly.
- **Issue link:** Extends #619 (Track 2: 60-Second Solo Local Install) and #627.

## Problem

1. **Solo + Cloud APIs friction:** Today `exculpata up` and `./install --solo` boot a local SQLite workspace, but connecting OpenAI or any external HTTPS generator requires manually launching `deploy/egress-proxy/proxy.py` (which hardcodes `0.0.0.0:3128`) in a second terminal and exporting eight `CASE_INTELLIGENCE_GENERATOR_*` environment variables.
2. **Outdated front-door docs:** `README.md` and `docs/INSTALL.md` still lead with a 150 GB Ubuntu 24.04 Docker server playbook, legacy `v0.1.0-beta.1` / `recordbench` migration paragraphs, and two back-to-back launch videos of the pre-Split-Pane UI, while omitting `exculpata up`, Split-Pane Evidence Studio, Brady/Giglio disclosure review, direct Bates lookup, and Offline Courtroom Binder export.

## Root Cause

- `solo_runtime.py` was built first for offline SQLite-only operation (`#625`) without wiring the existing external generator flags or managing a loopback-only instance of the bounded CONNECT relay (`deploy/egress-proxy/proxy.py`).
- `README.md` and `docs/INSTALL.md` accrued historical release notes and compatibility caveats at the top instead of organizing around user journeys (Try in 60 seconds -> Connect a model -> Team Docker deployment -> Legacy upgrade reference).

## Approach

1. **Loopback bind option in `deploy/egress-proxy/proxy.py`:**
   - Add bounded `EGRESS_PROXY_BIND_HOST` (`0.0.0.0` default, or `127.0.0.1` only) and `EGRESS_PROXY_BIND_PORT` (`3128` default, `1..65535`). Existing Docker Compose behavior is byte-for-byte unchanged.
2. **`SoloGeneratorConfig` and `SoloEgressRelay` in `src/case_intelligence/solo_runtime.py`:**
   - Support `--external-generator openai|ollama|vllm|llamacpp|lmstudio`, `--external-generator-url` (defaulting to `https://api.openai.com` when `openai` is selected), `--external-generator-model`, `--generator-egress-pins`, `--confirm-remote-generator`, and `--external-generator-api-key-stdin` (plus `OPENAI_API_KEY` / `CASE_INTELLIGENCE_GENERATOR_API_KEY` env fallback) on both `exculpata up` and `./install --solo`.
   - Reuse `validate_generator_url`, `generator_pins`, and `_destination_reason` so HTTPS, `$`-literal rejection, private-IP pins, remote consent, and per-matter UI grants remain strictly enforced.
   - Spawn `deploy/egress-proxy/proxy.py` as an isolated loopback-only child process (`127.0.0.1:<ephemeral_port>`) with a stripped environment containing ONLY `GENERATOR_EGRESS_URL`, `GENERATOR_EGRESS_PINS`, `EGRESS_PROXY_BIND_HOST`, `EGRESS_PROXY_BIND_PORT`, and `PYTHONPATH` — never passing API keys to the relay. Terminate cleanly on exit.
   - Never persist API keys in `solo-profile.json` or logs.
3. **Streamlined documentation (`README.md`, `docs/INSTALL.md`, `docs/MODEL_CONFIGURATION.md`):**
   - Put the 60-second solo quick start (`exculpata up` + `make demo`) and one-command OpenAI/local-LLM setup up front.
   - Highlight the current capabilities (Split-Pane Evidence Studio, `Cmd+K` / `j`/`k` triage, Case Assistant multi-doc reasoning & math receipts, Brady/Giglio disclosure review, Bates lookup, Air-Gapped Courtroom Binder).
   - Remove the outdated dual launch video embeds from the top of `README.md`.
   - Move legacy `recordbench` naming-generation notes out of the opening lines of `docs/INSTALL.md` into an operator compatibility section at the bottom while preserving every documented contract and CI test marker.

## What Could Break

- `tests/test_documentation.py`, `tests/test_branding.py`, `tests/test_pilot_acceptance_docs.py`, `tests/test_compat_contracts.py` (exact markers and markdown anchor links).
- `tests/test_import_boundaries.py` (import layer constraints for `solo_runtime.py`).
- `tests/test_oss_installer.py` and `tests/test_solo_runtime.py`.
- `deploy/egress-proxy/proxy.py` egress contract tests (`tests/test_network_dual_gate.py`, `tests/test_reference_network_boundary.py`).

## Proof Test

- Synthetic unit and integration regressions in `tests/test_solo_runtime.py` proving:
  - `SoloGeneratorConfig` defaults OpenAI URL to `https://api.openai.com`, reads `OPENAI_API_KEY` safely, never writes keys to `solo-profile.json`, and fails closed without `--confirm-remote-generator` (public host) or `--generator-egress-pins` (private host).
  - `SoloEgressRelay` spawns `deploy/egress-proxy/proxy.py` on `127.0.0.1:<ephemeral_port>`, omits `OPENAI_API_KEY` from the relay environment, accepts loopback TCP connections, and shuts down cleanly on exit.
  - `exculpata up --external-generator openai --external-generator-model gpt-4o --confirm-remote-generator --dry-run` and `./install --solo --external-generator openai ... --dry-run` succeed and reject missing consent.
- Full doc/branding/installer/boundary/egress test suites and `make check-fast`.
