# Exculpata Omega

## Kickoff

1. **Goal** — Keep one local workspace and one Case Assistant. Reduce duplicate
   pathways and enforce matter boundaries even during cancellation and recovery.
   Let a reviewer enumerate authorized hits in large productions and inspect
   exact byte ranges and omissions. Turn messy bank, mobile, office, load,
   document and recording originals into cited leads, conditional calculations
   and explicit gaps. Carry verified receipts across long investigations, keep
   human decisions distinct, and authenticate large handoffs and supplemental
   binders. Challenge these guarantees with synthetic hostile inputs, runtime
   fault injection, bounded model checking and two independent review passes.
2. **Expected files** — `src/case_intelligence/` including its store, routes,
   assistant, discovery, solvers, projections, handoff, exports, templates and
   static assets, `services/transcription/`, `scripts/` including browser and
   installer libraries, `tests/` and snapshots, `tools/`, `migrations/`,
   `benchmarks/defense-workflow/v3/`, `formal/exculpata_omega/`, `config/`,
   packaging, machine profiles, notices, Compose, deployment checks,
   contributor checks, CI, architecture and user guides.
3. **Acceptance** — Each gate in the following table is a target. Only the
   dated or revision-specific observations below it count as measured evidence.
4. **Related issues** — [#435](https://github.com/Exculpata/exculpata/issues/435),
   [#439](https://github.com/Exculpata/exculpata/issues/439),
   [#450](https://github.com/Exculpata/exculpata/issues/450),
   [#451](https://github.com/Exculpata/exculpata/issues/451),
   [#453](https://github.com/Exculpata/exculpata/issues/453),
   [#503](https://github.com/Exculpata/exculpata/issues/503),
   [#618](https://github.com/Exculpata/exculpata/issues/618),
   [#619](https://github.com/Exculpata/exculpata/issues/619),
   [#622](https://github.com/Exculpata/exculpata/issues/622),
   [#326](https://github.com/Exculpata/exculpata/issues/326),
   [#332](https://github.com/Exculpata/exculpata/issues/332),
   [#355](https://github.com/Exculpata/exculpata/issues/355),
   [#356](https://github.com/Exculpata/exculpata/issues/356),
   [#372](https://github.com/Exculpata/exculpata/issues/372),
   [#385](https://github.com/Exculpata/exculpata/issues/385).
   Local work only. No claim, publication, merge, or release. The existing
   reranker proposal [#437](https://github.com/Exculpata/exculpata/pull/437)
   has no measured learned-model comparison. Preserve its review boundary.

| Phase | Pass condition |
| --- | --- |
| Freeze | 300 cases, at least 275 failures on unchanged code, all existing authority controls green. Hash both generators and all suites before the first implementation commit. |
| Core | Zero cycles, forbidden edges, raw production fetchall, B023/B905 and DEP001/002 findings. Remove at least 12,000 net lines under src, scripts and static before feature work. Reduce browser acceptance Python by at least 40% including shared code. Workbench and installer below 1,200 lines each, workspace, upload and export modules below 900 each, split workbench scripts below 1,000 each. Three flake checks 50/50 each. Enforce fixture, corpus, egress and deployment boundaries. Measure recall and nDCG on v2. Stop the model change for a recall loss above 0.02. |
| Search | Zero result or offset differences in 10,000 queries, including PostgreSQL where available. At least 100,000 sources and 500,000 units, 50/50 exact and hybrid recall, p95 below 100 ms exact and 25 ms delta during a 1,000-source update, under 512 MiB peak process RSS. Kill during admission and indexing. No lost committed units, orphan postings, corruption or timeout. |
| Discovery | Exercise multi-page PDF, XLSX, CSV, XML, SQLite, HTML, CDR, Office, TIFF, ZIP64, compressed TAR, MBOX, DAT/OPT/LFP/DII, incremental revisions and long multi-track recordings through the shared review and proof paths. Check decimal balances, conditional tracing, ownership, conservative regions, bounded ordering and clock intervals. Retain source locators and every known coverage limit. |
| Assistant | Human-confirmed memory projected from existing authority. Preserve receipts and gaps for 25–40 hops. At least 100 fingerprinted v3 scenarios and an optional live runner. Multi-GiB authenticated stream below 128 MiB RSS. Offline standalone and WebCrypto binder verifiers agree, reject changes and make zero network requests. |
| Verification | At least 5,000 stateful schedules, four fault classes across six persistence boundaries, 1,000 inputs per parser class, at least 200 code mutations with all critical and at least 95% overall killed. TLC control, at least 40 rejected mutants, at least 1,000 observed transitions and three earlier models. |
| Review | Preserve the frozen 300, 150 and 30 cases. Prove at least 50 then 25 new regressions red on separate checkpoints and green after correction. Run loopback, Chromium, compilation, deployment, network, publication, candidate, secrets, application, transcription, PostgreSQL, rename and JavaScript checks. Record final net lines, limits and unavailable evidence. |

## Problem, approach and risks

A linear scan races a fixed deadline. An index can make absence look certain
when a supplement is pending, a projection is stale or a grant changes. Use
a disposable projection keyed by matter, document, version and original hash.
Recheck scope, candidate bytes and coverage. Keep control state in SQLite.
Compare both retrieval adapters with exhaustive matching on small corpora.

Long-lived imports and copied setup hide who owns the transaction. Move leaf
contracts and narrow repositories first, retaining the authorized connection,
then compose handlers and test installed routes. Keep historical formats and
upgrade aliases readable. A smaller file cannot justify losing a check.

Malformations, compression, misplaced metadata, overlapping time windows and
arithmetic discontinuities can all look like ordinary evidence. Isolate
decoders, budget across a whole family and identify unsupported regions.
Use only explicit premises. Keep the record, review lead, assumption and human
decision distinguishable through reporting and disclosure. Authenticated
frames need ordered, complete verification and an independent trust anchor.
Test altered inputs, missing members, revocation, stale writes, interrupted
transactions, restoration and replay. Finite tests and hashes cannot establish
meaning, exhaustive recognition, actual identity or legal conclusions.

## Baseline

`BASELINE_SHA=0aa1ec4220514f1f4b8e1127fe9887267a39b466`.
The supplied clean checkout was on an older work branch. The fetched upstream
main and the new local Omega branch resolved to the same commit above.
`git diff --exit-code origin/main --` and `git status --porcelain` were clean.
The main branch was never checked out or modified. All 14 files in the two
earlier frozen manifests matched their recorded SHA-256 values.

### Unchanged production run

Synthetic environment, CPython 3.12.14 in the project virtual environment.
The XML destinations below are scratch files outside the checkout.
Both runs emitted the Starlette HTTP client deprecation warning.

```sh
export CASE_INTELLIGENCE_STORAGE_RESERVE_GIB=0 CASE_INTELLIGENCE_TEST_MODE=1
export OMP_THREAD_LIMIT=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
git diff --exit-code HEAD -- src scripts services
git rev-parse HEAD
python -m pytest -q --tb=short tests/test_*authority*.py tests/test_matter_isolation.py tests/test_auth_entrypoints.py tests/test_transaction_boundaries.py tests/test_supported_path_contract.py --junitxml=/workspace/scratch/omega/baseline-controls.xml
python -m pytest -q --tb=short tests/test_omega_gauntlet_*.py --junitxml=/workspace/scratch/omega/baseline.xml
```

| Suite | Passed | Failed |
| --- | ---: | ---: |
| Existing authority, isolation, entry point, transaction and supported path controls (251.33 s) | 218 | 0 |
| Omega assistant | 0 | 23 |
| Omega core | 4 | 27 |
| Omega documents | 0 | 28 |
| Omega finance | 0 | 40 |
| Omega mobile | 0 | 32 |
| Omega recordings | 0 | 15 |
| Omega search | 0 | 81 |
| Omega transport | 0 | 26 |
| Omega verification | 0 | 24 |
| **Omega total (57.44 s)** | **4** | **296** |

No collection errors or skips. Three issued-authority checks and deterministic
production reconstruction passed. Missing interfaces account for many of the
failures. Those cases establish missing capability only. Three compacted assistant
runs lost the page response before the third turn. An independent control with
a 120,000-character budget and explicit 40-turn allowance completed 25, 31 and
40 turns with both receipts, one unavailable source and two findings rejected
on each run.

The existing proof suite contains a B905 finding at
`tests/test_trial_gauntlet_ledger.py:50`. Changing the call would invalidate its
frozen digest. Keep the original bytes and disclose any residual lint result.
The baseline lint counts measured with the installed Ruff are 205 B905 and
89 B023. Dependency analysis in the installed project reported 106 DEP001,
7 DEP002 and 469 DEP003 findings.

### Immutable Omega SHA-256 manifest

Verify from the first commit at every checkpoint. Retain the original objects
even when the working specification is extended.

```sh
git show omega/act0-frozen-baseline:specs/exculpata-omega.md | grep -E '^[0-9a-f]{64}  tests/' | sha256sum -c -
grep -hE '^[0-9a-f]{64}  tests/' specs/{proof-carrying-trial-prep,exculpata-singularity}.md | sha256sum -c -
```

```text
64f4f3f054f2acc98d6225d3710030bef4562908ebabef8cb6988139aa8210dc  tests/omega_crucible_case.py
a45ed15ba541bcd6ce228dd3bed986a5e94a5230b293245bab54f822d159b96d  tests/omega_crucible_media.py
468638bee672f0dc3353d1887e33fb9f303aee27993f2db80642bf8c34cff600  tests/test_omega_gauntlet_assistant.py
2d9eb5d968084f2759593634dfec67b594e20be8f9cbbc0193a91d6e943383c1  tests/test_omega_gauntlet_core.py
be8bc0daa3d0439a5f8247a614b3514f1d01c8316fa349944d51e06d045998cc  tests/test_omega_gauntlet_documents.py
b4860af1946131c9decc03a21fceebb8f1ac48d771c5c28ed96f127e9bb20e58  tests/test_omega_gauntlet_finance.py
2c3e92621891f0deff86e6d4e2c2c699faf56378d0ce056cf8acd11c9dba0bae  tests/test_omega_gauntlet_mobile.py
70b1bc02d07ca2948c78dbdd1e02bbaa5d250a259f392f0aff2fec8752f6dfe6  tests/test_omega_gauntlet_recordings.py
e0f9cc8033207129ce839d353f9a1858c5ac4ffb13cac831b88f328b03f1d86c  tests/test_omega_gauntlet_search.py
182d0e191494fdaca25baec61b1498012d13ac00f8c7d3d8969c4bf747ac3868  tests/test_omega_gauntlet_transport.py
87e8e16147951fc9d967ca30c93503727655186bb16fc9b2a40995237be93482  tests/test_omega_gauntlet_verification.py
```
