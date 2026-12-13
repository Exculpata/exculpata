# Unified matter workspace integration on current main

## Kickoff

- **Goal and user-visible outcome:** Bring the calm, unified single-matter workspace design from PR #661 onto current `main` (`2c860fd`) without losing any capability landed in #657, #658, and #660. Opening a matter lands on one editorial workspace with a 4-item top navigation bar (`Workspace · Discovery · Case File · Settings`), one always-available Ask/Search composer, quiet progressive-disclosure provenance and coverage controls, inline discovery drop/upload, and clean side-by-side citation comparison and Case File / Offline Courtroom Binder workflows—while cutting ~8,000+ lines of accumulated stylesheet and template weight and fixing the full-text citation write-lock inversion from commit `f99d4c2`.
- **Expected files to touch:**
  - `specs/unified-workspace-integration.md`
  - `src/case_intelligence/full_text_review.py`
  - `src/case_intelligence/answer_presentation.py`
  - `src/case_intelligence/one_box_routes.py`
  - `src/case_intelligence/matter_management_routes.py`
  - `src/case_intelligence/workbench.py`
  - `src/case_intelligence/static/case-intelligence.css`
  - `src/case_intelligence/static/workspace-layout.css`
  - `src/case_intelligence/static/case-intelligence.js`
  - `src/case_intelligence/static/evidence-studio.css`
  - `src/case_intelligence/static/one-box.css` (removed)
  - `src/case_intelligence/templates/engraving.html`
  - `src/case_intelligence/templates/workbench_base.html`
  - `src/case_intelligence/templates/workbench_matter_tabs.html`
  - `src/case_intelligence/templates/workbench_matter_home.html`
  - `src/case_intelligence/templates/workbench_workspace.html`
  - `src/case_intelligence/templates/workbench_answer.html`
  - `src/case_intelligence/templates/workbench_assistant.html`
  - `src/case_intelligence/templates/workbench_upload.html`
  - `src/case_intelligence/templates/workbench_setup.html`
  - `src/case_intelligence/templates/workbench_work_product.html`
  - `src/case_intelligence/templates/workbench_exact_search.html`
  - `src/case_intelligence/templates/workbench_login.html`
  - `src/case_intelligence/templates/workbench_new_matter.html`
  - `src/case_intelligence/templates/workbench_full_review.html`
  - `src/case_intelligence/templates/workbench_research.html`
  - `src/case_intelligence/templates/workbench_one_box_route.html`
  - Obsolete templates removed: `workbench_review_modes.html`, `workbench_processing_status.html`, `workbench_retention_notice.html`, `workbench_work_product_tabs.html`, `workbench_matter_purpose.html`
  - Associated tests and snapshots under `tests/`
- **Acceptance check:**
  - Synthetic regression for the `full_text_review.py` write-lock inversion fails on baseline `2c860fd` and passes after the fix.
  - Full automated gates pass (`compile`, `network-contract`, `publication-check`, `node --check`, `test-fast`, `test-transcription`, theme contrast/WCAG AA checks, Visual Evidence Studio, proof-carrying trial prep, and courtroom binder tests).
  - Live rendered app visually inspected in headless Chromium across desktop (1440px) and mobile (390px) viewports in both dark and light themes on realistic synthetic discovery, exercising Ask/Search, split-pane citation drawer, side-by-side comparison, Case File, and Offline Courtroom Binder export.
  - Significant net LOC reduction across `src/` with zero weakened authorization, egress, privacy, or evidence-integrity checks.
- **Issue / PR link:** Integrates PR #661 onto `main` (`2c860fd`); advances #618 and #620.

## Problem and root cause

PR #661 dramatically improved Exculpata's look, feel, and frontend simplicity (collapsing `case-intelligence.css` from 8,386 lines to 367 lines, unifying the top bar and home composer, and replacing inline disclaimer walls with progressive-disclosure provenance). However, PR #661 branched from `c2b9cbe`—112 commits behind `main` (`2c860fd`)—before PRs #657, #658, and #660 broke up `workbench.py` and `workspace_store.py` and landed Visual Evidence Studio, proof-carrying Case Assistant replay, Trial Review, Review Dossier, and the WebCrypto-verifiable Offline Courtroom Binder.

Naively merging PR #661 would conflict across 31 files and introduce duplicate backend modules (`evidence_drawer.py`, `binder_verifier.py`, parallel `store/*` splits) alongside `main`'s authoritative routes.

## Approach

1. Keep `main`'s authoritative backend from #657, #658, and #660 (`evidence_studio_routes.py`, `workbench_proof.py`, `courtroom_binder.py`, `courtroom_integrity.py`, `dossier_routes.py`, `trial_review_routes.py`, `forensics_routes.py`, and the modular route/store split).
2. Cherry-pick the `full_text_review.py` citation/write-lock inversion fix and regression test from PR #661 (`f99d4c2`), which still applies cleanly to `main`.
3. Transplant PR #661's design system (`case-intelligence.css`, `workspace-layout.css`, `engraving.html`), unified 4-tab shell (`workbench_base.html`), always-on unified Matter Home composer (`one_box_routes.py` + `workbench_matter_home.html`), shared answer partial (`workbench_answer.html` + `answer_passages`), and inline upload partial (`workbench_upload.html`) onto `main`, preserving all `#657/#658/#660` features (`⌘K` command palette, `j`/`k` keyboard triage, right-hand citation drawer, impeachment card dialog, trace/proof cards, Discovery Triage, Compare, Review Dossier, Trial Review, and Offline Courtroom Binder).
4. Delete superseded templates and redundant CSS so the codebase achieves a large net line reduction while keeping WCAG AA contrast and zero-hex token discipline.

## What could break

- Existing UI/navigation tests asserting legacy 6-tab navigation, disabled-by-default `CASE_INTELLIGENCE_ONE_BOX` flag, or removed template names (`test_compact_matter_navigation.py`, `test_matter_home_cockpit.py`, `test_one_box_routes.py`, `test_compact_answers.py`).
- Visual styling on `#657/#658/#660` pages (`workbench_compare.html`, `workbench_triage.html`, `workbench_dossier.html`, `workbench_trial_review.html`, `workbench_forensics.html`, `workbench_support_pane.html`) when the 8.4k-line legacy stylesheet is replaced by the compact design system.
- JavaScript interactions between the popover matter switcher (`popovertarget="matter-rail"`), `case-intelligence.js`, and `evidence-studio.js` (command palette, citation drawer, `j`/`k` triage).
- Snapshot tests (`source_line_counts.json`, `workbench_routes.json`, `import_layers.json`) if route or module boundaries shift.

## Proof that it works

- Run the regression test for `f99d4c2` against baseline `2c860fd` to verify failure before the fix and pass after.
- Run `make compile`, `node --check` on all JS files, `make network-contract`, `make publication-check`, `make test-fast`, and `make test-transcription`.
- Launch the real application on a disposable synthetic matter, inspect rendered screenshots in headless Chromium at 1440px and 390px in both dark and light themes, and walk through discovery upload, Ask/Search, citation drawer, side-by-side comparison, Case File, and Offline Courtroom Binder export.
