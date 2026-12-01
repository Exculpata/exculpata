# Design Note: Retire Standalone Transcription Streamlit UI (Track 1A)

- **Tracking issue:** #618
- **Status:** In progress

## Problem

`services/transcription/ui/` carries a standalone Streamlit web application (`streamlit_app.py`, `api_client.py`, `styles.css`, plus 2 UI-only test suites and 5 UI helper tests in `test_profile_availability.py` — roughly 4,852 LOC total). It is not part of the root `compose.yaml` deployment, is never imported by `src/case_intelligence/` or `services/transcription/src/transcription_v2/`, and duplicates review functionality owned by the Exculpata workbench.

## Root Cause

The standalone UI was created during early transcription service prototyping before media review, playback, speaker review, and transcript export were integrated directly into the main Exculpata workbench.

## Approach

1. Delete `services/transcription/ui/` (`streamlit_app.py`, `api_client.py`, `styles.css`).
2. Delete UI-only test files `services/transcription/tests/test_api_client.py` and `services/transcription/tests/test_streamlit_status_flow.py`.
3. Remove the 5 Streamlit UI helper tests and `ui.*` imports from `services/transcription/tests/test_profile_availability.py`, preserving all backend `/v1/profiles`, `/v1/jobs`, alignment, and readiness tests.
4. Remove `COPY ui ./ui` and the unused `FROM base AS studio` target from `services/transcription/Dockerfile`.
5. Remove `"streamlit>=1.51,<2"` from `services/transcription/pyproject.toml` (hash-locked Python 3.11 lockfiles remain compatible and will drop transitive Streamlit wheels on the next lock regeneration).
6. Remove the `if command != 'streamlit':` exemption in `tests/test_console_entry_points.py` so every `CMD` in `services/transcription/Dockerfile` must be an installed console entry point.
7. Update documentation (`docs/ethics/DATA_HANDLING.md`, `services/transcription/README.md`, `services/transcription/docs/ARCHITECTURE.md`) to remove references to the retired standalone UI.

## What Could Break

- Transcription API/worker/cleanup tests or Docker entry-point checks (`tests/test_console_entry_points.py`, `make test-transcription`).
- Documentation link checks (`tests/test_documentation.py`).
- Publication and network contract checks (`make publication-check`, `make network-contract`).

## Proof Test

- `make test-transcription` passes with all backend transcription, alignment, diarization, manifest, and profile-availability tests intact.
- `tests/test_console_entry_points.py` passes **without** the `streamlit` exemption (proving no `streamlit` `CMD` remains in `services/transcription/Dockerfile`).
- `tests/test_documentation.py`, `make compile`, `make publication-check`, and `make network-contract` pass.
