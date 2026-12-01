# Design Note: 60-Second Solo Local Install (`exculpata up` & `./install --solo`) (Track 2)

- **Tracking issue:** #619
- **Status:** In progress

## Problem

Provisioning Exculpata today centers on a 14-service Docker Compose stack (`compose.yaml`) and a 5,475-line installer (`scripts/exculpata_install.py`). Solo defense practitioners and evaluators (#233, #274) need a fast, zero-Docker native Python path that launches a persistent, loopback-only SQLite workspace in seconds while preserving an explicit, fail-closed upgrade path to multi-user Docker deployments.

## Root Cause

`scripts/demo.py` already demonstrates that `create_workbench_app(...)` runs natively in Python with SQLite and zero external containers, but that path is throwaway-only (tempdir deleted on exit) and not exposed through `exculpata` or `./install`.

## Approach

1. **Solo runtime module (`src/case_intelligence/solo_runtime.py`):**
   - `SoloCapabilities`: models composable capabilities (`docker`, `postgres`, `clamav`, `transcription`, `multi_user`) and fails closed with an explicit error if Docker-only capabilities (`--postgres`, `--clamav`, `--transcription`, `--multi-user`) are requested in native solo mode without `--docker`.
   - `SoloConfig`: enforces loopback-only binding (`127.0.0.1`), valid TCP port (`1..65535`), and explicit auth mode (`preview` or `local`).
   - `initialize_solo_workspace`: creates an owner-only (`0o700`) persistent data directory and writes a content-free `solo-profile.json` record (no secrets or credentials).
   - `build_solo_app` & `run_solo`: builds the native SQLite-only FastAPI workbench via `create_workbench_app(...)` and runs `uvicorn` strictly on `127.0.0.1` (`proxy_headers=False`, `access_log=False`).
2. **CLI entry point (`src/case_intelligence/admin_cli.py`):**
   - Add `exculpata up [--data-dir PATH] [--port 8786] [--auth preview|local] [--dry-run] [--docker] [--postgres] [--clamav] [--transcription] [--multi-user]`.
3. **Installer integration (`scripts/exculpata_install.py`):**
   - Add `--solo`, `--port`, `--docker`, `--postgres`, `--clamav`, `--transcription`, and `--multi-user` flags to `./install`.
   - When `--solo` is selected without `--docker`, bypass Docker/Compose preflight and delegate directly to `solo_runtime.run_solo(...)`. Preserve all existing Compose install, preflight, doctor, backup, restore, update, uninstall, and `test_oss_installer.py` behavior unchanged.

## What Could Break

- Existing installer CLI tests (`tests/test_oss_installer.py`, `tests/test_install_naming.py`, `tests/test_network_contract_filenames.py`).
- Import boundary snapshots (`tests/test_import_boundaries.py`) and `make network-contract`.
- Loopback-only security boundary (`docs/IDEAL.md` L3).

## Proof Test

- New synthetic test suite `tests/test_solo_runtime.py` verifying:
  - Non-loopback hosts are rejected (`ValueError`).
  - Docker-only capabilities (`--postgres`, `--clamav`, `--transcription`, `--multi-user`) fail closed without `--docker`.
  - `initialize_solo_workspace` creates persistent owner-only directory and valid `solo-profile.json` without secrets.
  - `build_solo_app` boots a real SQLite FastAPI app serving HTTP requests with zero Docker/Postgres.
  - `exculpata up --dry-run` and `./install --solo --dry-run` execute cleanly end-to-end.
- `tests/test_import_boundaries.py`, `tests/test_oss_installer.py`, `tests/test_network_contract_filenames.py`, `make compile`, and `make network-contract` pass.
