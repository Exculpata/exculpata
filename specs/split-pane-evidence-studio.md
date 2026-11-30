# Design Note: Zero-Build-Step Split-Pane Evidence Studio (Track 3)

- **Tracking issue:** #620
- **Status:** In progress

## Problem

Clicking any citation (`?support=<token>`) in the Case Assistant, exact search, reports, or review pages currently triggers a full-page reload of `/matters/{slug}` to display `#support-pane`. In addition, keyboard-heavy reviewers have no global `⌘K`/`Ctrl+K` command palette or `j`/`k` list triage navigation.

## Root Cause

`#support-pane` markup is inlined inside `workbench_workspace.html` and only served as part of the full matter workspace HTML response.

## Approach

1. **Reusable partial template:** Extract `<aside class="support-pane" ...>` from `workbench_workspace.html` into `src/case_intelligence/templates/workbench_support_pane.html`, included verbatim by `workbench_workspace.html` so no-JS navigation and direct `?support=` links continue working identically.
2. **Authorized HTML partial route:** Add `src/case_intelligence/evidence_studio_routes.py` registering `GET /matters/{slug}/support/{support_token}` (`conversation`, `play`, `entity_return_to` query params). It reuses `authorized_matter`, `bench.support(...)`, and `audit(..., "support.open", ...)`, returning `workbench_support_pane.html` with `Cache-Control: no-store`. Server authority (`docs/IDEAL.md` A1) is preserved completely.
3. **Zero-build-step frontend (`evidence-studio.js` + `evidence-studio.css`):**
   - Intercept unmodified left-clicks on `a[href*="support="]` to fetch `/matters/{slug}/support/{token}`, render into the right-hand Evidence Studio drawer (`[data-evidence-studio-drawer]`), wire media seeking (`data-start-ms` / `data-autoplay` / `[data-support-play]`), and move focus to `#support-heading` without a full page reload.
   - Add a native `<dialog>` `⌘K` / `Ctrl+K` Command Palette in `workbench_base.html` for instant matter switching, section navigation, and exact-search jumps.
   - Add `j` / `k` / `Enter` / `Escape` keyboard triage navigation for list items (ignored inside form inputs).
   - Use `--x-*` design tokens exclusively in `evidence-studio.css` (zero hex literals), preserving WCAG AA contrast and responsive reflow across all 6 themes.

## What Could Break

- Cross-matter authorization or `Cache-Control` headers on the new partial endpoint.
- Existing `workbench_workspace.html` `#support-pane` rendering or no-JS citation links.
- FastAPI route and import-layer snapshots (`tests/test_api_snapshots.py`, `tests/test_import_boundaries.py`).
- Static asset versioning (`tests/test_static_asset_versioning.py`) and theme contrast tests (`tests/test_exculpata_theme_contrast.py`).

## Proof Test

- New synthetic test suite `tests/test_evidence_studio.py` verifying:
  - Authorized `GET /matters/{slug}/support/{token}` renders cited source/highlight markup with `Cache-Control: no-store`.
  - Cross-matter and unauthenticated requests are denied (`403`/`404`/`303`).
  - Unknown support tokens return `404`.
  - `evidence-studio.js` passes `node --check`.
  - `evidence-studio.css` contains zero hardcoded hex colors (`#...`).
  - `workbench_base.html` loads `evidence-studio.css` and `evidence-studio.js` via `asset_url(...)` and renders the `<dialog>` command palette and studio drawer shell.
- `tests/test_api_snapshots.py`, `tests/test_import_boundaries.py`, `tests/test_exculpata_theme_contrast.py`, `tests/test_compact_matter_navigation.py`, and `tests/test_static_asset_versioning.py` pass.
