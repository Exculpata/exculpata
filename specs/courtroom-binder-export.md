# Design Note: Air-Gapped Offline Courtroom Binder Export (Track 4)

- **Tracking issue:** #621
- **Status:** In progress

## Problem

Defense teams frequently work in courtrooms without network connectivity. Standard matter exports (`GET /matters/{slug}/export`) intentionally omit original source files and media (`original_source_files_included: false`). Teams need an explicit, opt-in offline courtroom package that bundles verified work product together with original exhibits, local audio/video playback, and cryptographic SHA-256 integrity verification—built on the same authorization, response-lease, and export-readiness contracts (`docs/EXPORT_READINESS.md`, `docs/IDEAL.md` A3).

## Root Cause

`export_matter_bundle` in `work_product_exports.py` is intentionally scoped to text/work-product archives without original source binaries. No opt-in offline viewer + integrity-manifested exhibit binder existed on top of `prepare_matter_work_product`.

## Approach

1. **Dedicated module (`src/case_intelligence/courtroom_binder.py`):**
   - Keeps `workbench.py` strictly under its `tests/snapshots/source_line_counts.json` ratchet (only 2 lines of route registration added).
   - Registers `GET /matters/{slug}/courtroom-binder` using the exact same `Depends(require_matter_bundle_response_lease)`, `response_lease_matter`, and `download_response` lease transfer as `/export`.
   - Reuses `prepare_matter_work_product(request, slug)` directly so every authorization check, Report validation, and bounded snapshot contract is shared (`docs/IDEAL.md` A3).
   - Refuses `purge_failed` matters (`409`) so quarantined source bytes are never reopened.
   - Builds a self-contained offline ZIP containing:
     - `work-product/...`: all members from the standard prepared work-product bundle.
     - `originals/...`: retained original source files from the matter's `SourceStore` (bounded by `MAX_COURTROOM_BINDER_BYTES`), verified to stay within the matter store root.
     - `index.html`: zero-external-URL, offline-viewable courtroom binder UI with exhibit search/filter, relative links to originals and work product, inline `<audio>`/`<video>` players for local media, and an integrity summary table.
     - The current `manifest.json` uses `exculpata-courtroom-binder-v3` and records `original_source_files_included: true`. It lists the SHA-256 and byte length for every other member, including the viewer. Retain the manifest digest separately as described in the [offline verification guide](../docs/EXPORT_READINESS.md).
2. **Preserve standard `/export` unchanged:** Standard matter bundles retain `original_source_files_included: false`.

## What Could Break

- Response lease handling or cross-matter authorization on the new export route.
- `workbench.py` line-count ratchet (`tests/snapshots/source_line_counts.json`).
- FastAPI route and import-layer snapshots (`tests/test_api_snapshots.py`, `tests/test_import_boundaries.py`).
- Static network contract (`make network-contract`, `tests/test_network_contract_filenames.py`).

## Proof Test

- New synthetic test suite `tests/test_courtroom_binder.py` verifying:
  - Authorized `GET /matters/{slug}/courtroom-binder` returns a valid ZIP with `Cache-Control: no-store`.
  - Every file in the binder matches its recorded `sha256` and `bytes` in `manifest.json`.
  - `originals/` contains original PDF and WAV exhibits; `index.html` has zero `http://`/`https://` URLs and embeds `<audio` playback for local recordings.
  - Standard `/export` remains unchanged (`original_source_files_included: false`).
  - Unauthenticated requests redirect (`303`), and `purge_failed` matters are refused (`409`).
- `tests/test_export_readiness.py`, `tests/test_api_snapshots.py`, `tests/test_import_boundaries.py`, `make compile`, and `make network-contract` pass.
