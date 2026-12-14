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

## Core work log

### Worker interleavings and audit receipts

The six cases in `tests/test_omega_worker_boundaries.py` were run by copying
the new test into an archive of the unchanged revision and putting that
archive's `src` first on `PYTHONPATH`. Five failed on the baseline. The sixth
exposed the historical missing denial on `07968c797fca71dd1db83f5d8630274bd4fa1052`
by starting an unrelated writer after demotion. The observed count was zero.
That version checked shared connection state without owning the transaction
lock and could therefore suppress a different request's audit. Upstream
`dafce68a89d06e4d2538e56faceddd64e32b308a` moved the write past rollback.
The baseline already passed that schedule. Two additional tests showed
a changed matter binding was denied without a receipt during response
delivery on the baseline. Preserve the original actor for both surfaces.

An empty report queue began an immediate write and issued two updates per
poll. A competing zero-wait checkpoint can then fail before recovery starts.
Read first on an idle queue and repeat every positive check under reservation.
The restart test's old snapshot callback no longer matched the SQL or cursor
API. Observe the actual repository read, assert the observed job and active
transaction, and keep unrelated coordinators off the first connection for the
controlled two-connection schedule. A checkpoint committed first must survive.
A writer arriving after the recovery snapshot must see contention.

Delivering SIGTERM during process creation or group termination left an
unreaped child in both synthetic schedules. Defer runner interrupts across
spawn, polling and cleanup. Re-raise only after group termination and wait.
The historical timeout alone cannot identify its exact signal instruction.

The fixes are in `4b7387dbf10623f1ad41cba0ed4c6a85302c38a9`. The isolated
repeat run used the same changes before a formatting-only import edit.
With pytest-repeat 0.9.4, four workers, no rerun plugin and the same synthetic
environment, 250 passed, zero failed or skipped in 265.31 s. JUnit contained
50 of each restart timing, 50 local demotions, 50 process interruptions
and 50 offline identity manifest comparisons. The focused worker, group
cleanup, restart and compilation job selection also passed 50/50.

```sh
python -m pytest -q --tb=short tests/test_omega_worker_boundaries.py
python -m pytest -q -n 4 --dist=load --max-worker-restart=0 --tb=short --count=50 --repeat-scope=session --junitxml="/workspace/scratch/omega/flake-receipt.xml" tests/test_full_text_synthesis_fences.py::test_restart_recovery_preserves_a_concurrent_charged_checkpoint tests/test_matter_knowledge_workflow.py::test_notebook_rechecks_live_local_authority_after_render tests/test_browser_acceptance_runner.py::test_sigterm_interrupt_cleans_active_child_and_returns_failure tests/test_oidc_offline_policy.py::test_offline_source_manifest_and_transport_dependency_agree -k 'not test_notebook_rechecks or False-demote-context'
```

### Database read ownership

The prior snapshot allowed 63 calls, with one stale upload allowance.
The AST found 46 application calls and 16 transcription calls. Both trees
now have zero. SQLite helpers drain and close a statement on the borrowed
connection and do not own a commit. PostgreSQL repositories consume their
cursor under its existing guard, materializing headers before reusing a cursor
and releasing the connection lock before reading source labels.

`python -m pytest -q tests/test_db_access_ratchet.py` passed 17 cases.
A combined application selection including transaction boundaries, import
boundaries, retrieval and report recovery passed 163 with four database
skips. `make test-transcription` exited successfully. On a private Unix socket
with PostgreSQL 17, vector and pg_trgm, `make test-postgres` passed all 79
required cases in 112.84 s. Its existing target deselects the live learned
model case. That result cannot be used to infer learned retrieval quality.

### Loop binding and dependency hygiene

The source at 0aa1ec4 produced 89 B023 and 205 B905 diagnostics with
`ruff check --select B023,B905 src services scripts tests`. The pinned
hygiene environment produced 588 DEP001 and 11 DEP002 findings. Three
synthetic controls in `tests/test_omega_hygiene.py` failed on that revision.
Direct imports now map to their package distributions or inspected source
roots. No deptry rule or test directory is suppressed. The application test
lock includes the audit tool, its parser and Hypothesis. A hash-checked
`pip install --dry-run --require-hashes -r requirements/application-test.lock`
resolved. Both the contributor environment and an independent environment
installed from `requirements/hygiene.lock` returned [] for
`deptry . --json-output results.json`.

The focused non-PostgreSQL run over the 66 changed test files had 9,421
passes, 8 skips and 14 failures. Explicitly pair the expected window at a
given rank limit, keep the additional report coverage section, and preserve
the unmapped custodian column. In production, bind the entire discovery
window to document IDs before applying the coding-page and work limits.
All 14 failures passed on a focused two-worker rerun in 42.59 s. The
independent Bates reference in `tests/bates_gaps_378a.py` binds its original
prefix on each iteration. Its expected answers and algorithm are unchanged.

**Open constraint.** `ruff check src services scripts tests` now enables both
rules. One B905 remains at `tests/test_trial_gauntlet_ledger.py:50`.
That file is byte-pinned by the proof-carrying baseline. Fixing the call would
violate the freeze. Adding a lint exception would weaken the gate. Neither
change is made. The lint gate therefore exits nonzero.

### Fixture ownership and corpus (#356, #385)

Against 0aa1ec4 all six new corpus mutations failed their denial assertions.
The first twelve fixture review cases also failed, including the existing
comment loophole. Some of those failures are missing new APIs. The final
selection includes two further controls running the CI entry point and
accounting for removed sources.

The corpus check compares index and worktree against the CI commit and checks
ignored additions, skip-worktree and assume-unchanged flags. The application
bridge joins the test source inventory. The fixture checker gives comments
no authority and refuses structural, wrong-owner SQL and deferred fixture
mutations. The 151 exact review rows include 51 negative-control, 45 migration,
21 contention, 17 observer, 13 restore and four fault diagnostics. One statement
can have a separate connection-open and context diagnostic. No filename grants
SQL permission. The AST checker is bounded, cannot prove arbitrary Python safe
and retains the three existing hash-pinned fixed-input execution probes.
The registry adapter uses the real owner transaction. It closes outstanding
SQLite cursors on exit because an unfinished SELECT kept a reader lock even
after connection close. The overlap regression now supplies an active report
lease so that a read-only empty poll cannot short-circuit the tested claim.

`make fixture-check` inspected 644 sources at the initial pass. Both CI
application shards run this preflight as well as the existing per-file tests.
`make test-postgres` passed 79 again after the owner changes in 150.47 s.
The two-worker repeated fixture and corpus run passed 1,350/1,350 in 178.20 s
with zero reruns, skips or failed cases.

```sh
python -m pytest -q --tb=short --count=50 --repeat-scope=session -n 2 --dist=load --max-worker-restart=0 tests/test_fixture_operation_reviews.py tests/test_corpus_write_guard.py::test_corpus_guard_rejects_hidden_changes_and_replacement_head tests/test_corpus_write_guard.py::test_guard_rejects_an_unresolvable_ci_revision tests/test_omega_gauntlet_core.py::test_prose_is_not_transaction_authority tests/test_omega_gauntlet_core.py::test_hidden_corpus_edits_fail_the_real_guard tests/test_omega_gauntlet_core.py::test_corpus_application_bridge_is_checked --junitxml="/workspace/scratch/omega/harden50.xml"
```

### Act 1 — Bridge and inventory controls

The broader fixture, ownership and compatibility run after a26a686 passed
4,205 tests with two skips in 558.12 s. Pytest also printed an unraisable
KeyboardInterrupt from weak-reference cleanup in one interrupt exercise.

An initial copy of `tests/test_omega_egress.py` beside the unchanged 0aa1ec4
sources failed 19 tests and passed two in 12.08 s. Five failures concerned
reconstructed literal hosts, two concerned the local key and replay action,
and twelve covered three network definitions under four independent mutations.
The opt-in DNS resolver and the refusal to evaluate source code already worked.
The existing 1,528-test run had two strict expected failures. Both were promoted
to required assertions after adding simple f-string and host-port recognition.
The follow-up set passed 145 tests in 79.81 s. Each reviewed entry remains
specific to a path, kind, digest, detail and count. The newly visible destinations
are the synthetic CONNECT authority and the foreign-host and wrong-port controls.
No general filename or DNS exception was introduced.

The repeated run used staged tree `2029cf80780a51f035fcf6e77acdc479ba3add2d`
under `PYTHONPATH="$PWD/src"`. It passed 2,800/2,800 in 301.90 s. These are
50 repetitions of each of 56 controls including route, effective bridge,
syntax, DNS trust and build CA checks. The Docker drills below are separate.

```sh
python -m pytest -q -n 2 --dist=load --max-worker-restart=0 --tb=short --count=50 --repeat-scope=session --junitxml="$O/egress50.xml" tests/test_omega_egress.py tests/test_omega_gauntlet_core.py::test_internal_bridges_have_no_host_gateway tests/test_omega_gauntlet_core.py::test_inventory_resolves_literal_host_joins tests/test_network_contract_filenames.py::test_direct_port_and_formatted_hosts_are_inventoried
make network-contract
```

With a disposable, local, unprivileged Python 3 probe image and Engine 28.4.0,
Compose 2.40.3, these commands compared the two sets of network definitions.
The first returned exit 1 after the old app reached the ephemeral host listener.
The second returned exit 0, with three addressless bridges, the nonce on the
ordinary internal bridge, a working peer route and local network-unreachable
errors from the app for the control gateway. The probe image used the installed
Python 3.13 interpreter, standard library and linked system libraries. The
network test generated no matter content, published ports or persistent service.

```sh
python -m tests.network_smoke.gateway_control --docker-context default --image "$PROBE_IMAGE" --compose "$BASE/compose.yaml"
python -m tests.network_smoke.gateway_control --docker-context default --image "$PROBE_IMAGE"
```

The installer requires Engine 28.0.0 or newer and checks every running
restricted endpoint. Unsupported engines, ordinary internal bridges, extra
memberships, IPv6 and missing evidence fail closed. This requires recreating
older networks. It does not constrain a privileged host administrator.

The initial production smoke failed at builder certificate verification,
including the retry. Supplying only the build-time CA bundle with TLS and
hash checks enabled built both targets. The owner-only checkout then exposed
a stand-in permission error. Only the public generator probe is copied
readable by the other UID. The synthetic TLS private key stays owner-only.

On the slow copy-based Docker storage driver, a concurrent run exceeded
the app health deadline. The pytest wrapper then hit its separate 360 s cap
during cleanup. I removed the remaining project-specific networks and images.
The unchanged smoke script from the owner-only staged tree
`b54d59e941892de56e18fd21b1e1faa40dbe6fac` then exited 0 directly, retaining
the five-second health checks and 90-second readiness requirement.

```sh
python scripts/test-egress-smoke.py --docker-context default --build-ca "$SSL_CERT_FILE" --output "$O/egress-ca3"
```

Summary SHA-256 was
`133b16fc334ca514b90bf54e370403ebb213e73899af5cb6b8816037ca12295d`.
The actual app and relay targets built. The app was non-root on a read-only
root with no build trust mount. All three addressless memberships, the positive
peer route and unreachable host route passed. All five generator tunnel
checks passed, as did signed OIDC, CA and redirect controls. Production DNS
had six local challenges and zero outside-recorder queries. The forwarding
control produced a query and was rejected. The empty-issuer graph denied all.
Project cleanup succeeded. This does not exercise a live identity provider,
GPU inference, or a complete installed node.

### Acyclic core and export split (#450, #618)

The old snapshot advertised six components larger than one. Walking the
baseline itself found five (34, 2, 2, 2 and 2 modules) in 338 modules with 70
forbidden edges. The embedding-index pair had already separated upstream.
No method-body, type-checking or package initializer imports were omitted.
From that graph, the intermediate dependency counts (edges, cycles) were
44/3, 29/2, 16/1, 6/0, then **0/0 in 362 modules**. The checked snapshot
has no exception list. A violation copied into the snapshot still fails.
The 13 new controls in `tests/test_omega_import_policy.py` failed against
the baseline. `python -m pytest -q tests/test_import_boundaries.py
tests/test_omega_import_policy.py` passed 17 tests in 6.12 seconds.

Records and operation-specific contracts now sit below the workflows.
Review ledger admission, synthesis checkpoint validation, source access
and answer-context receipts retain their database owners. The shared
candidate and page types no longer depend on a development benchmark.
Rendering, scoped conversations, investigation exports and every-source
review decisions have separate functions with unchanged format contracts.
The main work-product export module was 2,249 lines and is now 714. The
legacy-name receipts for the moved functions were matched against both
function identity and exact line digest. The existing installer mapping
receipt moved vertically and was relocated with the checker's
`--regen-source-form` command. Its content digest did not change.

Failures during extraction included a missing transcript validator import,
mocks targeting old module bindings, and reviewed XML namespaces still
anchored to the old path. The empty report queue now returns before a write
transaction. Both existing overlap probes therefore failed to reach their
intended transaction. They now queue and lease a report through the store
and observe a competing real recovery transaction. They retain the lock,
rollback and commit checks and additionally assert the original lease and
all its fields survived. Both passed together with all six worker controls.

- `make network-contract && make fixture-check` passed (650 fixture sources).
- `python -m pytest -q -n 2 --dist loadfile --tb=short tests/test_*retrieval*.py
  tests/test_review_bench_v2.py tests/test_{pdf_extract_limits,pdf_ocr_outcomes,pdf_image_evidence,defense_eval,synthetic_corpus_gold,scalable_ingestion,upload_pilot,embedding_fingerprint}.py`
  passed 435 with four dependency-specific skips in 162.72 seconds.
- After the XML inventory move, a concurrent second full scan exceeded the
  subprocess deadline of 60 seconds. Shared AST traversal, filtering binding
  nodes before lexical resolution, and avoiding needless unparse work reduced
  the local scan from 44.771 to 18.004 seconds wall time (36.681 to 14.967
  process CPU seconds). Calling the previous and current `source_inventory`
  on the same tree returned identical ordered lists of 1,294 entries.
  SHA-256 of `json.dumps(entries).encode()` was
  `3c126d5e2a02dc6a6623d556e1fe5fca7043c17a4f72bc69fc6d123668ca0569`.
  `python -m pytest -q tests/test_defense_eval_ci.py::test_json_literals_are_reviewed_without_suffix_hiding
  tests/test_network_contract_filenames.py tests/test_omega_egress.py` passed
  293 in 102.03 seconds with the original deadline.

The Word normalization-notice cases and the full-text hydration byte-limit
case also needed their existing fault injections aimed at the owner of each
constant. All five boundary cases passed in 7.37 seconds with the original
limits and exact failure assertions. `python scripts/rename_contract_check.py`
passed with 618 exact receipts. The authority of these receipts is bounded
to the reviewed source spans. This is a local checkpoint, not a release.

### One workspace transaction owner and one admission registry

The workspace file fell from 3,697 to 424 lines and the upload file from
3,039 to 764. The same connection, transaction object and lock own each
operation. Admission, matter access, review, research and leased attempts
are stateless method groups on that store. Registry reads, playback and
upload admission similarly share the existing pilot source store. The split
added no durable schema or data conversion. An AST comparison at extraction
matched all 133 workspace and 71 pilot methods, before introducing the
explicit playback command builder argument. The command is selected for
each attempt. It holds no write capability.

- The adversarial size tests failed all 22 examples at `0aa1ec4`. They
  cover growth, missing entries, inflated baselines and oversize children.
  The two applicable entries now track the actual smaller files.
- `make fixture-check && make network-contract` passed (650 sources).
  The only changed egress entry follows the same matter rename audit event
  to the store. The literal and fingerprint are unchanged.
- `python -m pytest -q tests/test_import_boundaries.py tests/test_omega_import_policy.py
  tests/test_db_access_ratchet.py` passed 34 in 30.71 seconds. At this point
  there are 375 modules and zero prohibited edges or cycles.
- `python -m pytest -q -n 3 --dist loadfile --tb=short -rfsxX
  tests/test_{*store*,migration_inv*,*transaction*,*authority*,*media_workflow*,*playback*,upload*,*pdf_ocr*,provenance_audit_contract,work_product_exports,export_text_controls,full_text_reports_integration,media_preflight,evidence_graph_media,hierarchical_synthesis,media_clip_download_boundary,scalable_ingestion,ocr_diagnostic}.py`
  passed 665 of 666 in 703.47 seconds alongside the production summary
  oracle and inventory workers. The independently spawned password writer
  failed to complete before its 20-second join. It imported the web
  application, test client and other web fixtures before invoking the account
  repository. This run is a failure. See the separate process check below.

### Independent account processes under load

Three fresh-interpreter controls in `tests/test_account_writer_isolation.py`
failed at `0aa1ec4` in 26.48 seconds. Each imports the actual spawn target
by module and name. Local-account subprocesses previously loaded web
fixtures and the application before reaching their own operation.
Separating the child entry points eliminates that unrelated startup work.
The child still uses the real account repository and password hasher.
Deadlines, independent file replacements, both cached readers, restart
validation and denial assertions remain in force. Cleanup now reaps all
writers even after an assertion fails.

- `python -m pytest -q -n 2 --dist loadfile --tb=short
  tests/test_{account_writer_isolation,local_account_cache_authority,local_account_lifecycle}.py
  --durations=8` passed 68 in 129.07 seconds. The previously failing
  password case took 9.50 seconds in the call phase.
- `make fixture-check && python -m pytest -q --tb=short
  tests/test_account_writer_isolation.py --count=5` verified 653 fixture
  sources and passed 15 of 15 in 10.76 seconds.

### Workbench composition and active grants

The workbench is now 1,043 lines against 7,587 at the baseline. A structural
comparison matched 157 class methods across 11 classes after changing
three static dispatch sites to class methods. Request identity, anti-forgery,
lease transfer and send-time revalidation have one owner. Downloads,
readiness and binder construction use one preparation function. The same
workspace owns each original transaction. The request adapter obtains the
current audit writer, matter lookup and report exporter at use time.
The live application contains 388 modules with zero cycles or prohibited
edges. All 29 workbench network inventory occurrences kept their exact
type, detail and digest. Eighteen now belong to extracted modules.

The scratch application copy lacked the browser-runner script. Its 51
passes and two setup errors were superseded by the complete checkout.
The long production summary and export pass that overlapped the previous
split returned 2,291 passes and the three earlier byte-limit injection
failures in 2,170.87 seconds. Those cases passed after correcting the
injections. Neither the limit nor the failure expectation changed.

- `make fixture-check` verified 653 sources.
- `python -m pytest -q -n 3 --dist loadfile --tb=short
  tests/test_{authority_contract,transaction_boundaries,omega_worker_boundaries,matter_authority_audit,export_readiness,legacy_transcript_support,automatic_discovery,review_content_basis_regressions,scalable_ingestion,full_text_export_leases,full_text_reports_integration,full_text_response_lifecycle,full_text_synthesis_fences,investigation_planner,matter_management,matter_continuity_lifecycle,reports_bundle,transcript_search_freshness,retrieval_matter_grants,case_archive_delivery,local_login_lanes,review_quality,courtroom_binder}.py`
  passed 573 in 308.58 seconds, including both route inventories, response
  cancellation, late authority changes, transcript refresh, actual report
  assembly and binder export.
- `make network-contract && python -m pytest -q --tb=short
  tests/test_import_boundaries.py tests/test_omega_import_policy.py
  tests/test_omega_worker_boundaries.py tests/test_export_text_controls.py
  && python scripts/rename_contract_check.py` passed. The test phase passed
  63 in 21.86 seconds. The naming check retained 615 exact contracts.
  Two logger-call diagnostics and one ambiguous header-call diagnostic no
  longer arise after extraction. Their unused receipts were removed. The
  logger is created in discovery and the header selector in the request
  adapter is the existing compatibility helper. Six relocated diagnostics
  match the previous expressions byte for byte.

### Installer, native restart and simulated upgrade containment

The installer went from 5,544 baseline lines (5,548 after bridge checks)
to 1,016. Its command entry composes separate path, private-file, hardware,
preflight, configuration, provision, health, recovery and removal services.
The previous entry point still resolves to the same module. An external
comparison checked all 173 classes and functions after removing the new
module qualifiers and accounting for the relocated model-staging path.
All 84 network signatures matched including client call digests. The same
23 file-context exclusions remain covered by the filename regression.
All 53 installer naming receipts matched by function, diagnostic and text
when ignoring the new owner qualifier. Seventeen expressions have updated
digests for the explicit qualifier. The 49-line installation mapping retained
its digest. Imported helper calls now receive local-call scrutiny, including
aliases and relative imports. The executed authentication probe is unchanged
(`adb0fbfd70a3e2cade142c7da019ab7806f76c134990952c54ffb06ce12ac65c`).
Its test pins the live module binding and a reviewed wrapper digest.

- `python -m pytest -q --tb=short tests/test_omega_installer_boundaries.py`
  failed all 18 checks at `0aa1ec4` (2.41 seconds).
- An early isolated run passed 2,931 and failed three. Two log protection
  tests were changing the old module's root. A nested command mock captured
  a real runner alias and invoked Docker Compose with a synthetic project.
  The attempt began downloading image layers. It was stopped. Docker showed
  no running containers or Compose projects, no new images or project
  networks, and the original stopped development container and its volume.
  Simulated upgrades now refuse all unmocked launches at the process boundary.
  A harmless interpreter control proves that the refusal is active. The
  three corrected cases and 17 related cases passed in 9.66 seconds.
- `make fixture-check && python -m pytest -q -n 2 --dist loadfile --tb=short
  tests/test_{install_naming,oss_installer,omega_installer_boundaries,dns_boundary,first_run_handoff,installed_package_boundary,installer_beta_ux,installer_health_wait,installer_profile_prompt,installer_terminal,model_acquisition_plan,model_bundle_migration,nemotron_installation,network_dual_gate,egress_followup,egress_review_gaps,bring_your_own_model,byom_deployment_regressions,byom_p8_regressions,fixture_inventory,rename_upgrade_invariant,hardware_round2,retrieval_round2,openai_standard_dialect,byom_review_regressions,solo_runtime}.py
  tests/test_byom_receipt_guard_regressions.py tests/test_oidc_offline_policy.py tests/test_network_contract_filenames.py tests/test_packaging.py`
  verified 654 fixture sources and passed 3,208 tests in 155.84 seconds.
  `make network-contract && python scripts/rename_contract_check.py`
  passed with 615 source-form contracts.
- With the synthetic CI storage settings and separate ephemeral loopback
  ports, `./install --solo --root "$root" --port "$first"` served the login
  page after 2.583 seconds. An authenticated, CSRF-protected HTTP request
  created a synthetic matter. After SIGTERM, `exculpata up --data-dir "$root"
  --port "$second"` served login after 1.978 seconds. A fresh login saw the
  same saved title at the same relative URL. Both listeners bound only
  127.0.0.1, with no matching IPv6 listener. Both SQLite integrity and foreign
  key checks passed after each shutdown. No model was contacted.

### Workbench scripts and composition limits

The deferred script sequence now separates playback, forms, admission
planning, upload, progress, assistant actions, reader and dock ownership.
No package manager or bundling step is needed. The eight scripts measure
744, 482, 736, 963, 404, 422, 206 and 957 physical lines. The main page
renders them once in dependency order with versioned relative URLs.
At extraction all 191 reviewed JavaScript constructions retained both their exact
expression digest and source span hash. The historical harness now
resolves a Git commit before serving any scripts. A pre-split revision
owns the whole listener set. The former CLI template receipt was retired
with that construction. At this intermediate check all 614 remaining contracts passed
`python scripts/rename_contract_check.py`.

- On the unchanged baseline the first four asset tests failed in 3.44 s.
  In-place replacement and atomic rename both kept the stale digest when
  the modification timestamp and length were preserved. Asset versions
  now account for inode and change time and check the opened generation
  against the path before caching. The other failures concerned script
  order and size. All 22 negative size-ratchet controls also failed there.
- `make fixture-check` covered 656 sources. The initial 172-test sweep
  found seven declaration lookups still pointed at one half of upload
  handling and one consumer expected the old order of two independent
  route expressions. Both route checks and all upload checks were
  retained. After correction `python -m pytest --tb=short -q
  tests/test_{omega_asset_modules,omega_size_policy,source_size_ratchet,load_file_admission,rename_javascript_consumers,static_asset_versioning,compat_contracts}.py`
  passed 135 tests in 90.10 s, including strict historical replay tests,
  exact rendered content digests and Node syntax checks.
- `make network-contract` and `deptry .` passed. The pinned Chrome
  archive host returned HTTP 403 on both ordinary and authorized retries.
  Browser evidence here uses Chromium and ChromeDriver 156.0.8078.79
  from the signed distribution index. This does not certify the
  repository's pinned 153.0.8010.36 archive. The ordinary journey
  runner caught a four-channel compositor compared with three color
  expectations after enabling strict zip. It now checks the opaque
  alpha channel as well. Dusk passed on rerun.

#### Browser recovery and manual review

On the baseline, `python -m pytest -q --tb=short
tests/test_omega_javascript_recovery.py` failed 21 cases in 2.11 s.
Three encountered the missing multiple-batch byte count, one an accidental
global write and 17 a missing status-stream URL helper. The original
JavaScript also timed out on the first isolated Cancel test under
`node scripts/browser-accept-manual-review.cjs "$chrome" "$new_dir"
--refresh-only --baseline-js=0aa1ec4220514f1f4b8e1127fe9887267a39b466`.
The unchanged expression spans were moved at extraction. Consolidating
the four redundant epoch increments then retired four diagnostics.
The status reader now checks a server-rendered matter path and job identity,
consumes terminal retries once, closes a superseded stream and permits
recovery by read only. A 22nd test checks the exact cancellation path.

The scheduled Selenium journeys used the original `run_journeys` entry,
receipt minimums, isolated settings and 300 s per-journey budget. 18/19
passed on the first pass and Dusk passed individually after correcting
the alpha check. This is intermediate evidence before consolidating
driver setup. The separate Playwright journey had a stale two-element
PDF selector and the visible frame began at 591 px on a 1280×604 screen.
The reader now reserves room for the open pane, the filename remains
available from details, and the visible frame began at 313.5 px against
the unchanged 330 px limit. The active note-history key is tested on
save and a legacy key on restore. A controlled missing-stream case
distinguishes in-flight GETs, and a real accepted job must open its
own authenticated event stream.

A combined run exposed pending real admissions crossing into synthetic
transport fixtures. Those now run first, settling real readiness before
each staged request. The combined journey exceeded 90 s under concurrent
load. Bounded pairs of independent browser contexts keep the same deadline
and checks. `node scripts/browser-accept-manual-review.cjs "$chrome"
"$new_dir"` then passed all 54 checks in 74.341 s including all 33
transport cases. Receipt SHA-256
`2451644cdc02e9b62bc164910f6170cc193c91e37a5f44235d1773a65b67a2d3`
identifies this working-tree run. The 218-case Python sweep had one
copy failure from a literal route in the new browser code. Moving the
root into the server-owned route attribute preserved the expanded
public-copy assertions. All 64 targeted recovery, usability, consumer,
asset and assistant UI tests passed after that change.

### Act 1 • preserving an investigation on exit

The email journey reached the final owner archive and failed closed. Review
of synthetic row shapes found that persisted research messages and adaptive
pass counters had never been registered for preservation. The new projection
accepts those fields only on their owning records. Links to jobs and passages
use the existing matter-local mapping. Pending queries and follow-up anchors
must match the job's evidence ledger. The export validator and the archive
now share counter rules, including the distinction between an unavailable
search, zero hits and repeated hits. Pre-planner queries can reuse evidence.

`python -m pytest -q tests/test_omega_archive_research.py` gave 4 failed
and 28 passed against the untouched baseline. The earlier trial of the
test used an answer's digest-only citation where the job stores its full
excerpt. This failed verification correctly. The final case uses the
job producer and compares the preserved excerpt. The combined run with
`tests/test_matter_archive*.py tests/test_research_and_full_review.py
tests/test_historical_research_confidence.py tests/test_provenance_audit_contract.py`
passed all 127 tests in 86.43 s. The browser repeated the entire email
journey through owner closure and preservation with all 9 checks passing.
### Catching missing names during the browser migration

A new negative control piped `app = missing_factory()` through Ruff with
the project settings. It returned success before the change (1 failed,
4 passed, 4 deselected for the focused control). F821 now runs in the
project and the hygiene report. It caught a missing browser factory import
during the extraction, an unbound annotation in a search test and four
uses of bindings populated dynamically by the pinned IDNA loader. The
loader now looks up those modules explicitly after checking and loading
the archive. No archive bytes changed. The combined hygiene, bytecode,
OIDC and search run passed 153 cases and caught one additional error in
the B023 negative control. Defining the list in that snippet fixed it
and all 9 hygiene tests passed on rerun. The immutable B905 conflict
described above remains visible.

### Following a citation in a reader, drawer or recording

The support pane and full reader must agree on the original version.
Two exact-result controls failed on the earlier projection, one for each
synthetic query. A third failure exposed ambiguous attachment coverage.
Four player controls failed in a DOM harness. A direct recording page
had the saved 4,177 ms offset in its markup but its player stayed at zero,
because only the drawer initialized the handler.

The exact result now binds a support token under the source mutation guard
and checks the returned document version before rendering. Each link
retains the full reader and provides a separate passage anchor. Explicit
inline actions can carry the authorized return context without dropping
the matter check. Direct recording links initialize their own player,
while detached players and hidden drawer players stay inactive. Email
coverage distinguishes the parent body from independently admitted
attachments. The browser verifies all three exclusion canaries as well
as positive retrieval of an individually searchable attachment.

`python -m pytest -q tests/test_omega_review_links.py -k recording` passed
all four player checks in 2.63 s. `node --check` passed for
`src/case_intelligence/static/evidence-studio.js`. Chromium separately
repeated the exact, recording, saved Report, evidence graph and email
paths with real clicks. These checks cover the generated records and
the tested engine. They do not establish decoder or ASR quality.

### Act 1 · shared browser journeys and independent workflow fixtures

The 37 existing entry points use one loopback server, Chrome owner, bounded
navigation, screenshot and shutdown implementation. Count every Python line
in `scripts/browser-accept-*.py` and `scripts/browser_acceptance/**/*.py`,
including helpers. The first consolidation checkpoint has 8,838 lines
against 14,731 at baseline (5,893 removed, 40.00%). Synthetic cases shared
by API tests and browser journeys live in the test fixture package. They
exercise saved version anchors, scoped research, timeline, answer and
review contracts without Selenium. The production net line ledger includes
all new code under scripts. No assertions, screenshot labels, script
entry points or navigation budgets were removed to meet the target.

Two failing inventory controls demonstrated the risk of moving calls out
of the scanned scripts. Both the fixture guard and the egress inventory now
scan the new helpers and associated scenarios. Of 404 browser-related
egress entries, 128 stayed in place. 38 moved retaining their operation,
detail and AST fingerprint. One shared IPv4 socket bound exclusively to
127.0.0.1 on port zero replaced per-journey sockets. One old local list
shadowing a network library name is now called `context_reads`.
`make network-contract` passed 472 tests in 288.17 seconds including the
reference network tests. The inventory has 1,056 entries compared with
1,294 before this change.

An initial-navigation regression reproduced a blank document snapshot
under Chrome's nonblocking page-load strategy. 84 runner and navigation
checks passed after waiting for the first root element. The workflow
handoff journey passed in 25.74 seconds. A recording retry also replaced
the status element between locating it and reading the text. Its wait now
reads the current matching element's rendered text inside one browser
operation. The next check still reloads and asserts the persisted decision
and zero submissions. The loose-file journey passed 39 checks in 297.69
seconds on Chromium 156, including byte comparisons. These are individual
results. A run concurrent with a template edit combined a new template and
an old process and is excluded from the full-suite evidence.

### Act 1 · retire the optional answer UI (#618)

`tests/test_omega_single_entry.py` failed 8/8 against the untouched
baseline in 45.67 seconds. A separate environment toggle previously
determined if an unsupported answer offered an investigation. It also
selected its own asset. Both the toggle and separate view are gone.
An explicitly declined saved answer can now offer the same question in
the existing Ask form without an operator opt-in. The action requires a
click, source-scope validation, recorded provenance and the original
completed job. The research workflow, conversation, CSRF checks, member
and retry keys are unchanged. Missing evidence and verifier rejections
cannot create an offer. The four positive and five negative flag tests
now verify that former values cannot create a second route or trigger a
read on a missing decline. Browser checks still require the exact same
visible action, a single queued research job and no submission on refresh.

After `make fixture-check`, pytest covering single entry, the offer, one
box, authority, transaction boundaries, static asset versioning, import
boundaries and the frozen retired-switch check passed 113/113 in 397.26 s.
The graph has 387 modules, zero cycles and zero forbidden edges. The
workbench shrank to 1,041 lines. The corrected recording retry completed
all seven browser checks in 97.54 s including the original-byte comparison.

### Act 1 · a pinned reranker with a blocked learned comparison (#435)

Four concrete regressions for catalog consistency, nine installer profiles,
the local CPU loader and the private worker health record failed on
`0aa1ec4` in 5.11 s. Catalog, deployment, worker, evaluation and portfolio
now select `ibm-granite/granite-embedding-reranker-english-r2` at
`d09d3d6971b689bf9c23839e45a470874d46e13a`. The older environment-variable
fallback still works. No active references to the previous model or
revision remain. The staff-view leakage checks now reject a broader family
of identifiers. The ECS metadata address remains non-consentable.
`THIRD_PARTY_NOTICES.md` and `docs/MODELS.md` identify the Apache-2.0
declaration and the training-data disclosure as secondhand via the public
review. No weights, license texts or qualification passes were invented.

The review, staging, tier, portfolio and retrieval selection passed 207
tests with 4 optional tests skipped in 144.52 s. The 15 Granite tests and
the frozen default check passed 800/800 in 26.60 s using
`python -m pytest -q --count=50 tests/test_omega_granite.py tests/test_omega_gauntlet_core.py::test_default_reranker_revision_and_license`.
The loader tests use instrumented constructors, no model weights.

| PostgreSQL v2 ranking at 8 | Macro passage recall | nDCG | Complete fact support |
| --- | ---: | ---: | ---: |
| Prior learned reranker | Unmeasured | Unmeasured | Unmeasured |
| Granite learned reranker | Unmeasured | Unmeasured | Unmeasured |
| Deterministic path control only | 1.000000 | 0.9811673786684942 | 1.000000 |

`PYTHONPATH=src python scripts/compare-rerankers.py` returned 2. The
optional inference runtime was absent. Neither paired model was cached.
The proxy refused the upstream CONNECT request with HTTP 403, including
the authorized retry. The existing public comparison also lacks measured
results. The stop rule is **unresolved** and blocks rollout. The script
reads the previous pin from the immutable baseline and rejects a drop
over two percentage points on either recall measure. No thresholds were
tuned and no real-case qualification is asserted.

The evaluator's `measure` function also ran against
`PostgresHybridRetriever(load_suite(), adapters=hybrid_adapters(None))`.
This exercised all 42 questions and scored the 34 with relevant passages.
v2 fingerprint `4b1b985b6ebe748fc11cbbfa2b5e03de70c233013b843668000f601ec6a6caab`.
The SHA-256 of UTF-8 JSON for the per-question rows with sorted keys was
`2873708a795b4d7a9c1416b6424e6e2c74fd1bb5fed18cf7ccc8cd928efa56cd`.

### Act 1 · deterministic pending-operation checks

A second real browser failure on the Assistant dock exposed a test race.
The 1.5 second timer completed between asserting disabled navigation and
attempting the blocked New chat click. The detached draft card failed the
existing connection assertion. The synthetic in-page wrapper now holds
each matched request behind a promise and releases it only after the
pending-state checks. Both overlapping saves still go through the real
handler, separately released and counted. An independent Node check
forbids a timer in the wrapper, observes the first and second writes in
order and checks that unrelated requests and the original fetch survive.
Layout assertions are shared by the screenshot method and failure prevents
writing a screenshot. Browser code now totals 8,836 lines. 33 focused checks
passed in 3.31 s, including the frozen line count. Browser runs on Chromium
confirmed the corrected dock, layout, matter context and one-box checks.

A separate pytest selection passed 619 checks and failed seven. Six used
the mixed process and template noted earlier. The new date-isolation test
also looked for an unresolved date among ordered entries. It now requires
exactly two dated results in order and exactly one separate undated result
with the original excerpt and no borrowed citation. A new process ran all
seven and related API controls, 25/25 passed in 183.04 s.

### Act 1 · one executable workbench and a confined evaluation fixture

Inspection found that `review_bench_v2` provides adapters and a synthetic
PostgreSQL seed. It has no application server. The old command, however,
ran a separate unauthenticated upload UI. Both legacy command forms now
delegate to the ordinary workbench with explicit authentication, no proxy
header trust, the original port 8765 and a non-overridable IPv4 loopback
restriction. Neither form opens or imports an old pilot directory. The
existing v2 upload and citation regressions still exercise a synthetic
factory, now requiring an explicit root and the existing test-only flag.
The former `workspace.html`, `source.html` and both review-bench assets
are gone. The fixture uses one template, the application theme, and shared
media playback. Cache and contrast checks cover both rendered views and
old URLs must return 404.

A restart deleted unrelated files named `catalog.sqlite` and
`sources/canary.txt` in disposable reproductions. The synthetic seed now
uses an exclusively created temporary directory. Only the explicit pilot
store persists between test sessions. Of 15 new cases, 11 failed and four
existing controls passed in 13.67 s on the baseline. The combined review,
uploads, player, static assets, CLI, identity, composition, authority and
transaction selection passed 247 checks, four optional skips, in 228.08 s.
The graph remained a strict DAG. Seven retired literal entries were removed
from the egress inventory without adding exceptions.

### Act 1 · consistent notebook projections

A second SQLite connection revoked the reader immediately after entry
and again, in separate runs, during materialization. On the baseline,
eight reads still returned the item, its references, a notebook page or an
export list. A concurrent insert could also give a page with two items
and a total of one. `tests/test_omega_notebook_reads.py` produced 9 failures
and 4 passes in 29.72 s on the baseline. It also checks that all four
nested reads preserve an actual edit's rollback.

All four paths share the same row projection and grant boundary. An
independent read opens a short WAL snapshot on the existing connection,
materializes counts, items and references, releases only its own snapshot
and checks the grant again before returning. A caller-owned transaction
retains its publication checks, commit and rollback. A first nested test
design tried an application method inside a raw fixture transaction. The
fixture gate rejected it. The final test intercepts a real pending edit
and observes its rollback with no synthetic SQL.

### Act 1 · source budget before search or discovery features

Git baseline `0aa1ec4220514f1f4b8e1127fe9887267a39b466`, Act 1
commit `3da87720196fe60bdae2bf5868dd81447c191b12` at the measurement.
`git diff --shortstat 0aa1ec4 3da8772 -- src scripts static` gives 446
files changed, 37,062 insertions, 49,668 deletions. The net reduction is
**12,606**. To reproduce the totals, use
`git diff --numstat --no-renames "$(git hash-object -t tree /dev/null)" REV -- src scripts static`
and sum numeric additions by first path component. Binary entries are
excluded by Git. Static assets live under src. No tests, documentation,
specifications, services, tools or formal verification count.

| Directory | Before | After | Net |
| --- | ---: | ---: | ---: |
| src | 135,645 | 128,572 | −7,073 |
| scripts | 40,831 | 35,298 | −5,533 |
| static | 0 | 0 | 0 |
| **Total** | **176,476** | **163,870** | **−12,606** |

| Composition root | Baseline | Ratchet |
| --- | ---: | ---: |
| workbench.py | 7,587 | 928 |
| workspace_store.py | 3,697 | 372 |
| pilot_uploads.py | 3,039 | 718 |
| work_product_exports.py | 2,249 | 628 |
| scripts/exculpata_install.py | 5,544 | 966 |
| static/case-intelligence.js within the package | 4,837 | 744 |
| 37 journeys plus shared browser package | 14,731 | 8,836 |

The accounting distinguishes structural work from layout. The first
4,360 net lines came from the changes through `74c81bd`. A separate
mechanical pass removed another 8,247 by unwrapping short expressions and
grouping adjacent simple arguments and imports, with a 108-column target
for rewritten calls. It joins no statements. All 265 changed Python files
retained their AST, type-ignore attachments and ordered comment text.
The sorted relative paths and SHA-256 of their AST dump plus the type-ignore
attachment list have aggregate SHA-256
`b4e4329e78c5f887e610c67e3bce9746159e63c0ed5c5840c944dbb3c909c454`
using compact JSON. Reviewed legacy expression spans remain protected.
The six root ceilings and the identity snapshot were lowered. CI checks
future composition sizes and the strict import graph.

`make compile` and the static network inventory passed. Node checked all
22 tracked .js files individually. All 25 frozen source hashes matched.
Expanding Ruff to the entire checkout also found two non-strict zips
and a loop capture in the spec checker. After correcting those, the
only finding under the pinned Ruff is the frozen proof test at line 50.
The CI command now also covers tools and formal. No new exception was
added. This is an open exit-gate conflict with byte preservation.

The remaining one-line increase pairs each transcript cue with its
successor for time updates. The native link hash enables seeking without
dynamic assembly of a URL. Removing three obsolete contracts for the
retired script avoids transferring allowances to another asset. The
first layout run failed the rename gate on the environment selector and
one export call. Both reviewed source spans were restored byte for byte.

### Local checkpoint integrity and browser receipts

The history-aware publication gate caught a private default Git identity
on the first 24 local commits. The working-tree gate had passed. No
blocked value belongs in this report. Before sharing anything I replayed
only those unpublished commits in a private clone with synthetic author
and committer metadata. All 24 tree IDs, messages and timestamps matched
their prior counterparts. A single compare-and-swap transaction updated
only the three local Omega refs. The baseline, upstream refs and supplied
working branch remained untouched. The immutable first commit is
`eadf032c5cf492ccc8f958433c19b5b94e3ffcba`. All 25 manifest entries still
matched. No force push, merge, release or change to Git configuration.

The Act 1 checkpoint's 19 managed headless journeys completed with 19
passes. The other 18 completed in the earlier run on the shared script
set through `cc22fbb`. These were separate runs with local synthetic
fixtures and Chromium 156. The loose-file preflight reported 39 checks in
208.95 s and media preflight reported 7 in 67.54 s. All 54 standalone
browser-unit invocations passed. The notebook group ran 650 checks over
50 iterations in 651.77 s. An authority test reading function definitions
while those files were being edited could not find four source spans.
The stationary rerun passed all 47 checks in 51.43 s.

## Act 2 • verified exact search

### Independent ground truth and PostgreSQL

On the Act 1 production tree, all 81 frozen search checks and all 42
initial index-contract cases failed. No implementation or module was
injected to make an import succeed. A later local run of the 81, expanded
contract tests and concurrent generation cases passed 126 checks in 4.17 s.
The schema probe failed twice before migration 0008, then 16 schema
checks passed in 62.70 s. The real PostgreSQL 17 test uses pgvector and
pg_trgm in a private synthetic database. A separate exploratory replay
of the unmodified frozen search file with its projection factory bound
to PostgreSQL passed 81/81 in 21.01 s. The durable regression is the
shared oracle in `tests/exact_oracle.py`, exercised by both backends.

Run `python scripts/omega-search-oracle.py --postgres --queries 10000`
with the synthetic PostgreSQL test DSN configured. Seed 719031 generated
10,000 distinct expressions over 33 sources with decoys in a separate
matter. An independent word scanner, wildcard interpreter and exhaustive
pair comparison produce the expected document memberships and half-open
UTF-8 offsets. The oracle compares complete sets, including satisfied OR
branches and field-only matches without textual spans. The first paired
run took 214.715 s. A second run after the complement optimization took
295.953 s. Both produced 0 discrepancies and reference SHA-256
`78494719444caa1cf713a0816cdc7ee5cc5a9761ce326fcd848a634e5b277e3f`.
The latter run included 72,816 matches, 38,763 spans, 6,031 wildcard
queries, 4,974 case-sensitive queries and 2,523 scope restrictions.
These results describe the generated corpus and grammar distribution.

### Application and recovery probes

The first 13 admission-to-workbench cases failed before integration and
passed in 34.95 s after it. They cover changing source roles, moving
collections, case controls, header predicates, a changed original,
scoped reads, removal and reusing the same projection in Ask. A second
round of 14 focused checks failed 10 times, including candidate loss
within produced ranges, a different read-only fingerprint on each
request, a registry mismatch selecting the reference path and acceptance
of a foreign database with matching user_version. The fixture checker
rejected the raw PRAGMA in the new setup. The fix uses its lock-owning
fixture transaction.

The upload occurrence and path indexes replace two repeated linear
inventory scans. Five checks failed before the change and one passed.
The admission and recovery group passed 154 after it. Reconciliation
still starts from the committed source registry. Pending work, removed
documents and source replacements advance the projection generation.
Grant checks run again during verification and before release.

The initial 1,000-item trial recovered 500 committed originals and 2,898
units. It exposed a load-file accounting error in the drill. The next
500-item trial recovered from both kills and found every planted item,
but readers could starve under continuous updates. A retry is now limited
to a detected generation collision and runs once behind a publication
fence. A stale cursor or failed grant still aborts. A third trial's
6,276 ms concurrent p95 exposed a separate admission mutex problem.
Opening a read-only committed registry snapshot and verifying the same
originals independently brought the 500-item trial's 823 concurrent
reads to p95 56.432 ms with zero timeouts. It still missed the update
target at p95 152.363 ms under load. A separate 350-operation diagnostic
measured 23.231 ms. Neither measurement substitutes for the full drill.

### Candidate costs and authoritative page windows

The first complete search selection reached 531 passes and reproduced
the ten failures above. After the fixes it passed the 14 focused checks.
The two new assistant cases failed while the other 72 selected checks
passed. A broad query registered citations for sources outside the
requested page and an OR query lost witnesses from its second successful
branch. The shared verifier now visits every successful branch and
counts each unit once. It retains just the requested assistant window.
The next selection passed 172 checks in 91.40 s.

The 4,000-document SQL regression uses `sqlite3.set_progress_handler`
in increments of 100 VM instructions. Before the fix, a rare term used
36,700 and its conjunction with a common role used 88,800. The planner
chose the ordering index and walked the entire matter. The new plan
uses integer row IDs when a positive posting set is necessary, short
bounded probes to pick a selective operand for a conjunction and
separate indexes for singular and interval labels. For a complete
folded literal, a reserved non-word trigram permits the complement on
the same posting projection. Seven queries now used 700, 900, 2,000,
100, 1,600, 2,300 and 700 instructions, respectively. The independent
small-interval wildcard check passed before and after the change.
The third paired 10,000-query replay took 304.058 s with 0 discrepancies
and the same reference digest.

An over-budget unit once consumed all 50,000 tokens before rejecting
the frame. The audit also missed a deleted field key. Both tests failed
before the fix. Fixed-width byte pairs now enforce the bound as each
token arrives. The verifier recreates the exact original token sequence
and checks all boundaries. Full audits compare the original identity,
content address, positions and complete field-key set. All 141 selected
checks passed in 8.22 s. A separate regression recreated the same
generation by clearing and repopulating a projection during resolution.
The release fence now also checks the cursor secret and both counters.
All three race tests passed in 1.63 s.

The PostgreSQL target passed 86 selected cases in 347.81 s with zero
skips. The pre-existing live model deselection remained. A subsequent
real workbench route test passed in 20.10 s. A second connection verified
committed version and original SHA-256, then the absence of the posting
after removal.

The 1,000-document rehearsal recovered both SIGKILLs, returned 50/50
exact and hybrid top-1, and hit 29.644 ms exact p95 with 51.03 MiB peak
process RSS. It missed the concurrency target with 1,928 reads at
141.406 ms p95 and 300 updates at 126.483 ms p95. Under concurrent
contributor gates the no-reader diagnostic took 30.048 ms p95, including
a 20.516 ms commit p95. The next rehearsal gives two independent reader
processes their own read-only registry handles, reports the peak for
each and separates original admission, verification, publication wait
and durable write time. The end-to-end index latency includes the
verification and wait.

### Concurrent contributor checks

At the Act 1 content checkpoint the transcription suite hit a real timing
failure in `test_timeout_and_cancellation_reap_process_group[False]`.
The process was killed before the synthetic script could record the
child PID. The test now publishes the PID atomically and waits at the
existing cancellation callback for a bounded handshake, while the
original half-second production deadline continues to run. The test
still checks the descendant in procfs. A separate unresponsive runner
must time out without a handshake. Running
`pytest -q tests/test_nemotron.py -k "timeout_and_cancellation or unresponsive_runner" --count=50`
from services/transcription completed all 150 cases. No production
timeout or cleanup policy changed.

The complete transcription target subsequently exited 0. In a clean
clone of `3da87720196fe60bdae2bf5868dd81447c191b12`, full
`make publication-check` passed for the tree and available Git history.
The candidate and full application runs are tracked separately.

### Active updates, compatibility and transaction cost

Six additional assistant checks in `test_indexed_search_workbench.py`
started at five failures. All six then passed in 54.22 s. They cover the
exact case switch, explicit rejection of coercion, document-only links
which cannot ground excerpts and an intervening admission between page
requests. Two further failures showed lazy updates in an active workspace.
The projection now subscribes to committed changes under the source
guard. If a projection write fails, authority survives and the next
read has to reconcile. Five selected checks passed in 22.86 s. The
import census reached 395 modules with zero cycles or forbidden edges.

The first broad run passed 558 tests and failed two route-inspection
checks while the inspected source changed on disk. On a stationary tree
`pytest -q tests/test_authority_contract.py tests/test_source_size_ratchet.py tests/test_transaction_boundaries.py tests/test_db_access_ratchet.py tests/test_import_boundaries.py`
passed all 64 in 145.45 s. The rename check caught a changed call to
`_lex` in the compatibility parser. Version 3 now compiles the original
lexemes with the case setting in the parser. The reviewed call and its
check remain unchanged. The focused rename check passed and 215 search
checks passed in 21.68 s.

The CLI rehearsal initially failed outside the repository. Both launch
checks passed in 15.26 s after binding imports to the script location.
A 1,000 + 300 run rechecked 1,300 originals on disk. Exact and hybrid
both found 50/50 with exact p95 36.748 ms. The two read-only processes
completed 2,337 queries with 544 retries and zero timeouts. Under the
simultaneous application and contributor runs, p95 was 137.740 ms for
concurrent reads and 103.946 ms for updates. Verification, publication
wait and write/commit p95 were 17.516, 71.014 and 46.635 ms respectively.
Separate percentiles do not add. These numbers **miss** both targets.

The independent `--updates 50` probe measures single durable commits,
generation changes and final integrity. Under concurrent load its first
add / replace / remove p95 values were 38.401 / 47.477 / 31.056 ms on
SQLite and 88.306 / 90.447 / 65.455 ms on PostgreSQL. A failing driver
probe then counted seven statements for one PostgreSQL addition. A
single invoker-rights operation now locks the matter, applies a delta
and changes the generation atomically. Explicit outer transactions
still own rollback. The initial nine database checks passed in 27.25 s.
The fixture checker rejected the instrumentation cursor's unscoped SQL
delegation. The probe now spies on both real driver methods without
implementing its own SQL entry point.

### Search checkpoint and measurements still in progress

The search tree at `5eab8b5f0850aafd651d1423757bf5ce6aa3f4d2` passed
the 25 checksums from the three frozen manifests. The tree publication
check and Ruff over the changed Python files passed. `make fixture-check`
verified 729 sources. The instrumented real driver regression passed in
10.74 s. `make test-postgres` passed 88 tests in 599.21 s, zero skipped,
with the pre-existing learned-model deselection. The unchanged seed in
`python scripts/omega-search-oracle.py --postgres --queries 10000`
again produced zero mismatches, 72,816 matches and 38,763 spans in
786.857 s with SHA-256
`78494719444caa1cf713a0816cdc7ee5cc5a9761ce326fcd848a634e5b277e3f`.

`python scripts/omega-search-oracle.py --postgres --queries 50 --updates 100`
on the same committed tree used private overlay storage. With three
application workers, publication, two admission drills and a rename
scan overlapping it, SQLite p95 add / replace / remove was 15.279 /
16.675 / 20.782 ms. PostgreSQL was 40.584 / 28.041 / 26.321 ms. The
combined command correctly exited nonzero. The large drills continued
in isolated source snapshots while work on discovery began. No latency
or recovery claim follows from the query oracle alone.

## Act 3 • discovery compilers

Reran `pytest -q tests/test_omega_gauntlet_{finance,mobile,documents,recordings}.py`
against the search checkpoint. All 115 failed in 211.49 s. For the next
checks the goal is to recover what can be supported by physical
coordinates and approved bytes, keeping every undecidable input separate
from numerical premises and from human findings.

### Workbook framing, running balances and conditional interests

The initial bank, tracing and row-identity tests added 64 failures and
one passing negative control. The force-ZIP64 member test failed under
a classic directory while seven corrupted forms were rejected. The new
shared ZIP reader checks directory and local lengths, bounded expansion,
compression termination and CRC. The bounded XML parser refuses DTDs
before processing entity replacements. Worksheet relationships, labels,
row identities and cell addresses must be unambiguous. The selected ZIP,
XLSX, review and assistant checks passed 43/43 (71.30 s).

`pytest -q tests/test_bank_statements.py tests/test_omega_gauntlet_finance.py -k "not period_gap and not commingling and not tracing and not multihop"`
passed 53/53 in 112.06 s. The complementary finance selection with
`tests/test_trace_models.py` passed 43/43 in 37.66 s. Together they cover
all 40 frozen finance checks. The ledger preserves reported and predicted
balances separately. FIFO and LIFO expose consumed deposits, LIBR tracks
successive low balances, and ownership paths report exact fractions plus
outward decimal endpoints. All are conditional on the stated premises.
The first import census for this work was 399 modules, zero forbidden
edges and zero cycles.

The complete isolated rename scan at the Act 2 checkpoint checked all
607 exact source forms and passed. Five more tests initially failed on
dated statement boundaries and ambiguous double signs. Six real-matter
tests failed before wiring the compiler into the original inspection
and existing reconcile tool. They exposed a reader that accepted files
but no longer accepted already verified byte streams. The first complete
rerun failed a seventh, existing test because a nonfinancial PDF
introduced an extra review step. After checking for relevant headings
in automatic scheduling, `pytest -q tests/test_discovery_compiler.py tests/test_trial_dossier.py tests/test_bank_statements.py tests/test_case_assistant_rich_tools.py`
passed 53/53 in 196.37 s. Inspection still validates the original.

### Regional travel, extraction status and clock attribution

All 26 new tests in `test_region_orders.py` failed before the solver was
added. They include 70 small generated disc populations compared to
independent permutation enumeration in millimeters at ten meters per
second. On each impossible schedule, deletion of any constraint from
a reported core must destroy that negative cycle. The checks also cover
antimeridian, pole, annulus, away-facing sectors, separated clusters
and a nonadjacent conflict concealed by a large middle radius.
The initial combined solver selection passed 81/81 in 62.56 s.

The mobile framing checks added 17 failures and six passing hostile
controls. The first full run passed 132 and failed one new test.
Two synthetic worksheets shared their header in the test, adding the
same columns twice. The compiler correctly refused the ambiguity.
Independent inputs now test both successful sheet tracking and explicit
refusal of overlapping field names. No generator bytes changed.
`pytest -q tests/test_omega_gauntlet_mobile.py tests/test_mobile_compiler.py tests/test_region_orders.py tests/test_singularity_gauntlet_solvers.py tests/test_singularity_review_solvers.py tests/test_solver_integration.py`
passed 134/134 in 91.61 s. Five live intake and tool tests failed on
missing types and empty carrier projections, then passed in 78.77 s.
Those include native proof replay, scope-bound review, exact search,
denial of raw inline mobile files and refusal to propose automatic
travel conclusions without stated time error and speed premises.

The new formats use the already existing review and case assistant
boundaries. A device export supplies no presumed human subject. The
carrier grouping retains its reported line and does not join across
unrelated records by name. Labelling a clock with a zone cannot establish
that it was accurate.

### Delivery archives and bounded expansion

After the first ZIP changes, five of 17 new checks failed. The preflight
omitted accepted suffixes, three new formats failed admission and the
shared expansion budget did not cover nested framing. A separate
red test found one terminating zero block was accepted as a complete
TAR. The container reader now requires both end blocks, counts nested
expansion (including compression framing), rejects ambiguous second
streams and retains message bodies byte for byte including escaped
mailbox lines. The file extension and the actual inspected structure
must agree. A mailbox boundary must match a supported envelope line.
An unresolved boundary is a coverage gap. There is no shell extraction.

`python -m pytest -q tests/test_extended_containers.py tests/test_archive_parts.py tests/test_discovery_forensics.py tests/test_omega_gauntlet_documents.py tests/test_singularity_gauntlet_multimodal_forensics.py tests/test_singularity_review_media.py tests/test_lfp_dii_admission.py -k 'container or archive or zip or tar or mbox or member or lfp_dii_selection or expansion or mailbox'` passed 46, deselected 83 in 68.62 s.
`node --check src/case_intelligence/static/upload-plan.js` passed.
The import inventory is at 405 modules, zero cycles and zero forbidden
edges. The parallel scale rehearsal is still in progress.

### Searchable Office bodies, per-frame TIFF and PDF history

Fourteen new Office cases failed first (61.27 s). The first integrated
selection passed 67 and failed five. Four failures exposed the original
SQLite enum for stored file types. The fifth required the existing DOCX
upload message. The catalog now derives the extra display types, filters
and counts from canonical media types on existing rows. The notice lives
in original review. Body search and proof replay share extraction with
the Office review child. Old sections whose derivation differs cannot
be re-certified by replay. The child uses a clean environment, 10 CPU
seconds, a 15 s timeout, 512 MiB address space, 16 MiB output and 32
file descriptors. It runs from the installed source directory.
`python -m pytest -q tests/test_office_layers.py tests/test_omega_gauntlet_documents.py tests/test_upload_pilot.py tests/test_milestone_a_workbench.py tests/test_exact_search_results.py tests/test_discovery_compiler.py tests/test_scan_pages.py -k 'catalog_filters_project or office or word_layer or hidden_slides or docx or original_without_inline or malformed or milestone_a or section_backed'`
passed 74 with 197 deselected in 208.97 s.

Seven scan and catalog cases failed first (47.09 s). They include a
truncated last frame and a cyclic TIFF directory. The inspector, visual
review and admission use one bounded TIFF decoder. The recording of
each OCR result preserves the physical frame even after a blank page.
`python -m pytest -q tests/test_scan_pages.py tests/test_tiff_preview.py tests/test_visual_evidence_studio.py tests/test_omega_gauntlet_documents.py -k 'tiff or scan_pages or visual_page'` passed 14 with 38 deselected in 144.84 s.

The first PDF checks failed 14/14. A preliminary parser then passed
seven and rejected four legitimate inputs because it chose the first
trailer-like text in the tail. Checking the last pointer and the exact
cross-reference extent passed all 11 structure checks (14.09 s).
Two more failures tested failure isolation at page 39 of 231 and
explicit residual coverage at 923 pages. The multi-window control
uses a deterministic decoder stub. The ordinary renderer tests use
Poppler and Tesseract. Three synthetic raster tests place a duplicate
word beneath a black, white or gray cover while another occurrence
is recognized. The coverage and chain limits are recorded in
[Original inspection](../docs/ORIGINAL_INSPECTION.md).
`python -m pytest -q tests/test_pdf_chain.py tests/test_omega_gauntlet_documents.py tests/test_omega_gauntlet_finance.py tests/test_singularity_review_media.py tests/test_singularity_gauntlet_multimodal_forensics.py tests/test_bank_statements.py tests/test_discovery_compiler.py -k "pdf or trailer or revision_chain or vector_cover or broken_final_pointer or occluded or visible_text"`
passed 35 with 135 deselected in 198.42 s. The refreshed graph reports
410 modules, zero cycles and zero forbidden edges.

### Real long-document drill, nested families and recording clocks

The starting point for these regressions is
`7bd789bfee338d206b4ea82c7041d75d7e642edf`. The PDF volume drill
uses the same generated 240 pages, with SHA-256
`bbf6105af6d954b55ae24ae24a55e92d8d7d0432e28468b09109f6f25a9f65c7`.
The first run stopped after 154 comparisons in 424.14 s (77.83 MiB peak).
The report named the first omitted page and the other 86 pages remained
unexamined. It missed the obscured words on page 231. A three-page test
then exposed three separate renderer and OCR launches. Six-page batches
now use private raster files, explicit output page counts, geometry checks
and individual-page fallback. No comparison deadline was raised.
The repeated run inspected and compared all 240 in 160.53 s at 91.46 MiB
peak with zero unreadable or capped pages. The single obscured-text lead
points to page 231. The underlying text is absent. A separate missing
timestamp warning remains. The reproducible command is
`PYTHONPATH=src:. python -m tests.omega_inspection_drill pdf`.

The original 22 family cases all failed before the join. The first green
run of `python -m pytest -q tests/test_production_families.py` took 42.47 s.
Five additional failures (38.47 s) exposed a document intruding on a
declared range, a missing image companion and an image-only path mapping.
The interval sweep handles declared and undeclared documents without
expanding potentially enormous numeric spans. A complete relationship
requires a compatible index and unique current members. Discovery-only
roles apply to the Assistant, dossier and family search. Production
summary export preserves the selected load file and its physical row
citations. Two old fixture patches now target the modules that own UUID
assignment and recording probes after the upload split. The first patch
was independently reproduced as an AttributeError on summary setup.
No assertion or frozen file was changed to accommodate the split.

In the existing PostgreSQL tests, both canonical-format projections raised
`review_document_media_type_check` violations (11.61 s). Migration 0009
adds Matroska, PPTX, XML, HTML and SQLite for both original identity tables.
Existing source-only archives continue to have no searchable body.
`python -m pytest -q tests/test_review_bench_v2_postgres.py tests/test_case_theory_schema.py tests/test_postgres_fresh_schema.py -k 'media_types_and_zero_timestamp or every_canonical_document or upgrade_from or applied_stale_schema'`
passed 4, deselected 34 in 35.51 s, including repeat upgrade and pg_dump
restore. The version and byte-parity checks include the new migration.

The streaming PCM controls initially failed 19 times. The detector
stores 10 ms power values in a private scratch file, finds the exact
median of active windows in four radix passes and keeps zero and low
nonzero runs distinct. The focused controls passed 26 tests in 15.88 s.
The 14 new stream and intake controls all failed first (20.77 s).
`python -m pytest -q tests/test_recording_streams.py tests/test_omega_gauntlet_recordings.py tests/test_singularity_review_media.py tests/test_singularity_gauntlet_multimodal_forensics.py -k 'recording or movie or camera or decoder or clock or pcm or raster or splice or truncated_media or emergency_audio or leading_audio or priming or corrupt_packet or error_diagnostic'`
passed 47 with 25 deselected in 144.39 s. Preflight, playback arguments
and the stream consumer checks passed 33 with 28 deselected in 333.75 s.
The preflight voice detector remains a limited intake hint. Original
inspection measures each admitted track independently. It keeps the
decoder address-space and CPU limits and rejects unread output, corrupt
flags, overlong stderr or level-tagged decoder errors.

`PYTHONPATH=src:. python -m tests.omega_inspection_drill media` exercised
a real 232,118,080-byte Matroska through resumable admission, digest checks,
synthetic clean scanner and private read-only decoder staging. SHA-256
`50848f76d11e5fb3c4822d8f190a5f041c85824a2353151a954bb4b25b270c67`.
Two PCM tracks of 56,250 packets each and one 14,400-packet FFV1 video
all measured 7,200,000 ms. Exactly one digital silence on track 1 from
7,193,000 through 7,196,000 ms, with video track 2 active, zero gaps.
Elapsed 167.37 s including intake, 152.77 s inspection, 78.37 MiB peak
for the parent and largest child by Linux getrusage. The generation time
is separate. This measures the signal and packet passes. It does not
certify the visual contents, identify a speaker or determine a cause.

The first 23 clock cases failed. An independent enumeration of all pairwise
constraint intersections checked the joint rational envelope across 180
seeded populations. An erroneous synthetic CSV placed an offset in the
absolute master timestamp field. The solver correctly refused that pair.
The regression retains the incompatible pair and adds the intended
absolute-time example. The selected calibration tests then passed 36 with
39 deselected in 25.81 s. Eight cross-modal tests initially failed because
the passage solver treated a recording and narrative as whole ledger
tables. Three further prompt-override controls failed. A stored search
passage cannot stand in for a saved transcript, even with a valid local
excerpt digest. `python -m pytest -q tests/test_evidence_timeline.py`
passed 12 in 208.16 s. The shared movement tool and dossier verify native
report text, transcript job and revisions, scope and original digests.
[Original inspection](../docs/ORIGINAL_INSPECTION.md) records the clock
convention, coverage assumptions, detector limits and remaining ambiguity.

The expanded family, missing-companion and member-identity suite passed
30 in 100.33 s. `python -m pytest -q tests/test_import_boundaries.py tests/test_transaction_boundaries.py tests/test_db_access_ratchet.py tests/test_authority_contract.py`
passed 49 in 226.25 s. The import census measured 417 modules with zero
forbidden edges and zero cycles. `make fixture-check` checked 746 sources.

### Private discovery and independently replayable records

On `aeb1bb8`, four integrated binder tests failed in 97.00 s. With the
shared agenda and proof rows, `python -m pytest -q tests/test_compiled_binder.py`
passed all four in 108.09 s. This traverses authorized intake, the Assistant,
private ZIP generation, independent `python -I -S` verification, selective
openings and negative controls with recomputed roots. The compatibility
run passed 47 tests in 407.33 s. Numeric replay covers signed running
balances, FIFO, LIFO, LIBR, ownership bounds, and exact affine calibration.
The private report records the production families, TIFF coverage, ZIP64,
compressed TAR and MBOX occurrences, Office layer locators, PDF revision
and cover leads, mobile export events, carrier regions, and transcript to
recording and narrative timeline. [Export readiness](../docs/EXPORT_READINESS.md)
distinguishes byte commitments, arithmetic checks and human review.

The first two saved-answer tests failed in 43.57 s on a DAT without a text
unit. `python -m pytest -q tests/test_assistant_family_proof.py` passed both
in 49.31 s after binding the collection membership and replaying the
declared rows from verified originals. Substitutions, missing originals
and edited links fail, including when the outer proof digest is recomputed.
`TMPDIR="$SCRATCH" PYTEST_ADDOPTS="-o tmp_path_retention_policy=failed" python -m pytest -q tests/test_omega_gauntlet_{documents,finance,mobile,recordings}.py`
passed all 115 frozen cases in 155.41 s. The graph now includes 418
modules, zero cycles, zero forbidden edges.

### Integrated gate follow-up

The earlier Act 1 isolated `make test-fast` finished after 10,429.48 s with
25,402 passes, 32 passing subtests, 56 skips, 291 failures (269 future
Omega, 22 others) and 551 setup errors. Of those errors, 549 exposed the
synthetic upload-ID incompatibility and two involved the gateway image.
The source fixes and follow-ups below do not constitute a full green run.

* Restored the installer environment helper export. The compatibility,
  installer and naming suites passed 911 in 639.87 s. Re-derived the
  BYOM receipt with `python scripts/rename_contract_check.py --regen-source-form 'scripts/exculpata_install.py:_configure:unsupported legacy syntax (mapping unpacking); use immutable contract-based construction'`.
  Only the starting line of the same hashed 49-line expression moved
  from 560 to 530. The BYOM receipt guard passed 22 tests in 17.10 s.
* `CI_PARITY_UPDATE_SNAPSHOT=1 python -m pytest -q tests/test_ci_parity.py::test_golden_plan`
  updated the three inspected command digests. All 104 cases in the
  parity suite passed in 56.43 s. `python -m tests.test_api_snapshots --update store`
  reflected the qualified owner of the unchanged default callable on
  `_queue_answer_job`. The interface and default behavior stayed intact.
* Following [development guidance](../docs/DEVELOPMENT.md), reviewed the
  five changed acceptance fixture inputs. Patches follow the new bundle
  route and native PDF owners, two suites share the synthetic review
  processor, and one binds its loop variable. `python scripts/regenerate-acceptance-pins.py && python scripts/regenerate-acceptance-pins.py --check`
  updated derived digests only. Checked all other fields against the
  prior pack. Content fingerprint
  `effc73961d154dee7be8a0369291d4eedd63519296234ca0b064ef49f0c8db57`.
  The three frozen trial suites remained separate and unchanged.
* Fixed the generated workbench asset reference in the corpus probe,
  restored inherited color probing in the browser test, and accepted
  the historical recollection argument in the synthetic processor. Moved
  registry operations together, ratcheting the upload facade down to
  677 lines. The focused retest passed 109 in 125.71 s with one failure
  in the negative egress inventory copy. It now copies the shared scenario
  modules that own the original host literals.
* Reused the existing canonical Office MIME definitions and WordprocessingML
  namespace. The reviewed digest for that namespace follows its sole owner.
  Shared the actual index filename with the scale drill and constructed
  receipt paths centrally. No additional network authority. The negative
  JSON inventory control passed in 82.16 s and `make network-contract`
  passed. Both live inventory tests and the focused production tool, saved
  proof, binder and Office suites passed 24 tests in 170.95 s.
* Gateway configuration, live header stripping and logging passed in the
  focused 185-pass, 32-subtest run whose two inventory failures are covered
  above. Building the complete gateway via
  `docker build --progress=plain --iidfile "$SCRATCH/gateway-image-id" deploy/gateway`
  used the pinned Nginx base. Alpine v3.24 main and community returned
  HTTP 403 on both attempts including approved escalation. Package upgrade
  exited 99. The two image-entrypoint cases still require a successful build.
* The existing 499,500-pair witness review exceeded 60 s. The new last-page
  control reproduced 12,640 clock reads on just 80 accounts in 14.79 s.
  Extracting features once per validated passage per batch, preserving the
  exact prior canonical ID and formatting only the requested page keeps
  counts, linked sources and the final in-transaction recheck intact.
  `python -m pytest -q tests/test_witness_inconsistency.py tests/test_witness_inconsistency_review.py -s`
  passed 60 in 47.49 s. The two 1,000-account scans took 2.91 and 2.96 s
  with 175 and 166 independent writer acquisitions and zero lock failures.

### Scale measurements under contention

First full rehearsal, `python -u scripts/omega-scale-100k.py --work-dir "$SCRATCH/run"`,
before the latest posting planner, concurrent with the full suite and
other jobs. It finished in 8,475.34 s with a **failed** latency gate.
Two real kills. Admission recovered 100,000 originals and 576,320 units.
Inventory SHA-256 `befbeb04e4c875e5dc617579e317c4b14ed5f918da183c619060700ca1333fe4`.
After 1,000 additions the audit found 101,000 documents, 100,899
searchable, 582,082 units, zero corrupt or orphan postings, zero
lost units and zero scan timeouts. Exact and hybrid recall 50/50 each.
Peak single-process 303.85 MiB. Exact p50/p95 73.066/1169.241 ms, concurrent
p95 1294.912 ms (1,411 reads), delta p95 608.827 ms. A separate
`python scripts/omega-search-oracle.py --postgres --queries 50 --updates 300`
took 30.757 s, zero differences. Add/replace/remove p95 in ms were
33.817/36.700/12.673 SQLite and 15.888/64.832/51.036 PostgreSQL.
These observations include overlay filesystem sync and host contention.

The long-media binder follow-up first caught the expected asynchronous
pending state at 30 s. The initial drill assumed a completed detector
and failed in 85.60 s. It now requires the explicit `inspection_pending`
gap while waiting and repeats the same authorized Assistant step. No
change to the service timeout. `python -m pytest -s -q -o timeout=1200 tests/omega_inspection_drill.py::test_two_hour_binder`
passed in 118.84 s. This separately generated recording was 232,118,112
bytes, SHA-256 `fd58c58ce98d6fe14f8de33c051f83bf276b36eedc56269d9aeae8f962724033`.
The export and isolated verifier used trusted root
`e62ec03c75fc643888a72ace4b9197121ad8190c9b56f062d3a799bee934e6ae`.
All three tracks measured 7,200,000 ms, no detector gaps. The Assistant
and binder agreed exactly on track 1 silence at 7,193,000–7,196,000 ms.
Elapsed after generation 79.07 s. Peak 569.84 MiB for the in-process
HTTP test including original and ZIP materialization, 359.84 MiB largest
child. The decoder-only measurement above is separate from these peaks.
The generated container size and digest differed across the two runs.
No cross-run byte reproducibility claim. The test checks the exact bytes
of its own intake against the binder. `make fixture-check` passed 748
sources. All 25 pinned file digests passed `sha256sum -c` and the
application and standalone verifiers compared byte-identical.

After moving the Office namespace to its shared owner, the same frozen
command passed **115/115** again in 108.98 s. The focused final
`python scripts/publication-check.py --skip-history` reported clean.
History and candidate checks remain separate gates.

### Second scale run and two contention corrections

The second full `python -u scripts/omega-scale-100k.py --work-dir …`
also **failed**, elapsed 9,019.47 s. Both subprocesses really died by
SIGKILL. Recovery found 100,000 documents / 576,320 units, inventory
SHA-256 `befbeb04e4c875e5dc617579e317c4b14ed5f918da183c619060700ca1333fe4`.
Index build died with 50,000 committed and 16 in flight. Restart
retained 50,000 and built 50,000. Exact recall 50/50, hybrid top-1 50/50,
exact p50/p95 6.416/20.430 ms. Two readers saw generations 100000–101000,
2,729 and 3,005 reads, p95 73.944 ms, 1,578 retries. Delta p95 **127.272
ms** for 1,000 admissions. The publication lock wait alone measured
113.112 ms p95. Verification and write/commit p95 7.159 and 23.123 ms
respectively. Final audit 101,000 documents, 100,899 searchable, 582,082
units, no losses, corrupt postings or orphans. Peak 287.35 MiB.

Two targeted retry regressions failed (3 controls passed, 1.80 s).
A fenced retry now reuses a bounded window of candidate keys only on
proven append-only movement, checks every appended key and re-verifies
the old candidates under current authority. Count, cursor-secret,
generation, high-water or population ambiguity forces a fresh lookup.
`python -m pytest -q tests/test_exact_index_contract.py` passed 69 in
13.75 s. The next drill uses a volatile filesystem with synchronization
enabled to isolate storage latency. SIGKILL on this filesystem measures
process recovery only. It gives no power-loss evidence.

A separate discovery review lifecycle test timed out even in isolation
after 367.12 s. Two new regressions failed in 34.67 s. A four-record
lookup spent 370 callbacks of 100 SQL instructions each on a thousand
rows and repeated linear membership tests. Seek by the unique ordered
key for a single document and build the membership set once.
`python -m pytest -q tests/test_discovery_review_index.py -k 'single_document_code_seek or controls_build or effective_code_seek'`
passed all 3 in 31.00 s. The previously timed-out
`tests/test_discovery_review_index_lifecycle.py::test_single_heavily_coded_item_stays_pending_with_complete_values_on_resume`
then passed in 67.80 s.

## Act 4 — continuity of reviewed work and authenticated handoff

The focused frozen baseline at Act 3,
`python -m pytest -q tests/test_omega_gauntlet_{assistant,transport}.py`,
failed 49 in 24.50 s. The new streaming frame contracts first failed 16
in 18.80 s, including a real previous-format fixture. Two HTTP contracts
failed in 6.66 s. Intermediate transport verification passed 32 (10
deselected) in 73.39 s. A wider run passed 57 with one failure in
234.06 s. ASGI wraps a mid-send permission failure in ClientDisconnect.
The regression now also checks its underlying PermissionError, chunk
boundary and cleanup. Both response tests passed in 7.46 s.

The original 16 MiB drill left a pending upload, correctly rejected at
the export boundary. Discharging that handle fixed the drill. The first
Argon2id profile then missed the memory bound at **143.871 MiB**.
The v2 profile now uses fixed Argon2id, 32 MiB, 24 passes, 4 lanes.
This has a smaller memory cost and greater time cost than the experimental
64 MiB, 6-pass profile. It is a new version and key domain. Legacy v1
still requires the original scrypt work factor and whole-envelope
authentication and is outside the streaming memory claim.

- `PYTHONPATH=src:. python -m tests.omega_handoff_drill --mib 384`
  round-tripped 402,653,228 bytes, SHA-256
  `f688f827b1df33b22c9b5b62d6f0e28362d2cfbef73ce486e2e1e5592fcb9f17`.
  402,759,482 sealed bytes. Export 20.98 s, restore 28.80 s, total 72.65 s,
  peak 111.969 MiB.
- Same drill `--mib 2048 --source-root /tmp --receiving-root "$O"`
  with a different installation directory on the workspace filesystem
  round-tripped **2,147,483,692 bytes**, SHA-256
  `1516d72d5ee73b083dc52f9a8fb4313e4bd794ab26849c759be407c0d6c66b98`.
  2,147,630,021 sealed bytes. Export 128.15 s, restore 170.83 s, total
  436.52 s. Peak RSS **111.758 MiB**, largest child 111.758 MiB.
  This is per process, excludes system file cache, and measures one
  large original with a small inventory. The synthetic scanner accepts
  only the generated digest. Production scanner policy is unchanged.
  This tests real admission, archive generation, encryption, restoration
  under fresh local IDs and receipt verification, without a proxy.

The first five additional Matter Memory integration contracts failed in
49.19 s before introducing the projection.

### Projection, transport and investigation receipts

`python -m pytest -q tests/test_portable_frames.py tests/test_portable_restore.py tests/test_singularity_review_handoff.py tests/test_trial_dossier.py tests/test_singularity_gauntlet_delta_daemon.py tests/test_omega_gauntlet_transport.py -k "not supplement and not delta_replay and not offline_verifier"`
passed 75, deselected 9 (binder comparisons), 300.24 s. Both new
same-size archive mutation cases then failed in 25.76 s. A local ZIP
header change after structural inspection could reach encryption or
readmission. Pin a private regular file with one link, bind the digest
and metadata across inspection, unlink that private staging name,
and use only the open descriptor. Compare the encryption result to
the measured input digest and the decrypted archive to the authenticated
receipt. `python -m pytest -q tests/test_portable_frames.py -k "same_size or reads_originals"`
passed 3 in 20.02 s. This is a narrower rerun. It does not replace the
large-transfer measurements above, made before this final file check.

The projection is read-only and generated from existing SQLite rows.
A per-principal receipt covers all eligible records even for an empty
selection. Each selected section pages independently at a common offset.
The singleton purpose stays visible while selected. Saved references
are historical. Report compilation re-resolves them before use. A human
event role never renames a witness account. Extraction occurrences need
their own confirmation. Edited aliases or changed roles invalidate the
previous selection. Questions from active conversations are matter
work. Job and review-sweep records use the requesting actor's own scope.

`python -m pytest -q tests/test_omega_gauntlet_assistant.py tests/test_matter_memory_projection.py -k 'projection_reads or exclusion or context_receipt or cross_matter or empty_selection' -x`
passed 11 in 27.58 s. Report and stale-role checks both passed in 27.48 s.
`python -m pytest -q tests/test_matter_memory_projection.py tests/test_workbench_assistant.py -k 'not pr587 or knowledge'`
passed 8 in 78.04 s. A separate Act 3 follow-up,
`TMPDIR="$O" PYTEST_ADDOPTS="-o tmp_path_retention_policy=failed" nice -n 12 python -m pytest -q tests/test_production_summary_{routes,oracle}.py tests/test_production_summary.py tests/test_investigation_candidate_accounting.py`, passed **559** in 4,454.22 s.

`python -m pytest -q tests/test_assistant_working_state.py tests/test_omega_gauntlet_assistant.py -k 'working_state or compaction'`
failed 10 in 13.41 s. Compaction split a multi-call turn, so a required
page could disappear even on the third turn. Model calls also had no
independent revocation fence before planning and repair. Preserve a
complete recent batch, verify authority before and after every provider
call, and derive the state again from typed runtime records, observed
text and grounded receipt dependencies. A first extraction error produced
two collection failures (5.66 s). After correcting the newline literals
`python -m pytest -q tests/test_assistant_working_state.py tests/test_omega_gauntlet_assistant.py tests/test_solo_runtime.py -k 'working_state or compaction or max_turns'` passed 11 in 14.51 s, including 25, 31 and 40 turns and
a model reconstructing its final arithmetic from current state alone.
Preserve the 12/18 Workbench defaults and the existing 32-turn setting.
The operator ceiling is now 40 with an explicit 40 and over-limit test.

The same short timing probe as the second drill,
`python scripts/omega-search-oracle.py --postgres --queries 50 --updates 300`,
now passed with zero discrepancies, SHA-256
`be69c2b11252d9de35710d6a494bb7f8746be996b4fe36f5551182b97c9cb77c`.
On tmpfs for SQLite and disk for PostgreSQL, 5.496 s, SQLite add/replace/remove
p95 1.451/1.937/0.386 ms, PostgreSQL 5.441/5.328/5.048 ms. Repeated with
both databases on disk, **8.720 s**, SQLite 5.919/7.859/6.384 ms and
PostgreSQL 6.339/7.062/5.824 ms. These are 300 single commits per
operation and engine on the small oracle corpus. The large stress drill
measures 1,000 supplemental **adds** separately. A chained test command
looked in the frozen search copy, where the new binder tests did not yet
exist. Rerun from the current checkout,
`python -m pytest -q tests/test_binder_supplement.py` failed 15 in 10.82 s
before adding the receipt API. Import graph 420 modules, zero cycles,
zero forbidden edges. Scoped Ruff check on changed Python sources passed.

### Third complete scale run — process crash and concurrency gate passed

On the exact-search sources later committed in `940ea82`,
`PYTHONPATH=src:. python -u scripts/omega-scale-100k.py --work-dir /tmp/omega-scale100c`
returned **passed=true** in **1,312.24 s**. The private program copy was
made before the memory integration. Two real SIGKILL exits, zero timeouts.
100,000 items / 576,320 units admitted, same source digest as above.
Format counts 94,970 TXT, 3,378 CSV, 1,261 EML, 273 PDF, 100 DAT and 18
WAV. At admission the 50,000 committed / 288,164-unit prefix survived,
SHA-256 `af1cc932d7ddae8b78b6b1a71402b8188abfae276c4893d8c9c0257ff0ae7f02`.
Index recovery retained 50,000 and rebuilt 50,000. Exact recall **50/50**,
hybrid top-1 **50/50**. The deterministic hybrid fallback tests both lanes
over the complete lexical union with distractors. This is separate from
evaluation of learned models.

| Measurement | n | p50 ms | p95 ms | Maximum ms |
|---|---:|---:|---:|---:|
| Exact search | 50 | 3.133 | 12.391 | 50.897 |
| Concurrent verified reads | 2,107 | 7.639 | 32.821 | 179.306 |
| Verified delta through commit | 1,000 | 6.596 | 20.434 | 90.232 |
| Preceding intake, separately | 1,000 | 1.787 | 4.713 | 611.496 |

Both readers observed generations 100000–101000, 1,018 and 1,089 reads,
1,084 total retries. Publication wait, verification and write+commit
p95 17.216, 3.491, 3.550 ms. Peak single-process RSS **289.63 MiB**.
Final audit 101,000 documents / 100,899 searchable / 582,082 units,
**zero** corrupt postings, orphans or lost units. The storage was
tmpfs with normal SQLite synchronization. Process RSS excludes the
file-backed corpus and page cache. The synthetic read workload verifies
selective probes. It does not bound all-negative or unselective scans.

SHA-256 for the individual JSON receipts, including measured values:

| Receipt | Digest |
|---|---|
| admitted | `7c615ee0e0406296b49337760da95e8992373b97b3837e54c47f508ceffe5664` |
| queries | `96411fd6b16f568491ee79bf1cc426189c9cb5c7d3e7ace3d4520fe7b85f98fb` |
| supplement | `08dfdac81578d16f869c22f8ff6f16ca9ff34844cd52a6beb148c3a7c7b3771b` |
| audit | `00306795a59392b998ef75c208fdd3527c16eecddbe6474a436ed9d27712fcdc` |
| result | `c56956da4e54481480cc338961c34b6ba556c38ec0e38c539ba275cdad097a2a` |

`make fixture-check` passed 753 sources. The first post-hardening
2 GiB repeat with the source on the scale-test volume failed the
protected capacity check before sealing. No storage override was added.

### Post-transfer verification and scoped graph follow-up

Re-ran the 2 GiB drill after the file identity checks with separate
volumes for the original and the receiving workspace. The same protected
capacity checks apply.

```sh
PYTHONPATH=src:. python -m tests.omega_handoff_drill --mib 2048 --source-root /dev/shm --receiving-root "$O"
```

At `5e3f9f5` the admitted and readmitted 2,147,483,692-byte original
matched SHA-256 `1516d72d5ee73b083dc52f9a8fb4313e4bd794ab26849c759be407c0d6c66b98`.
Package size 2,147,630,021 bytes, export 61.73 s, restore 95.34 s,
total 241.47 s. Peak process RSS during export 110.676 MiB, full run
111.941 MiB including largest child measured separately. The two-line
receipt SHA-256 was `76d4a8e648dd4945dc8b000c4b3dd85309d20d86ea1b3f2445c700d11d5d6f57`.

`python -m pytest -q tests/test_{assistant*,case_assistant*,defense_harness*,workbench_assistant*,report_compil*,trial_review*,matter_memory_projection}.py`
exposed two graph consumers still calling the retired pagination method,
3 failed and 415 passed in 470.62 s. The failures reproduced separately
in 27.29 s. `python -m pytest -q tests/test_matter_memory_projection.py -k 'shared_alias or scoped_graph'`
added two red cases (17.32 s). Both tools now use the same identity
projection. Only exact, unambiguous names or aliases resolve without an
explicit ID. Literal search remains possible without identity expansion.
A selected-source traversal retains omission counts and strips hidden
roles, out-of-scope identity labels and mixed narratives. Whole-matter
saved context can include unconfirmed identities with status and origin,
without granting them evidence status. These five regressions and the
other projection tests passed together, 10 in 62.87 s.

```sh
python -m pytest -q tests/test_matter_memory_projection.py \
 tests/test_defense_harness_phase1.py::test_evidence_graph_and_inconsistencies_scope_citations_and_pagination \
 tests/test_defense_harness_phase2.py::test_phase2_tools_and_issue_633_coverage_regressions \
 tests/test_defense_harness_phase2.py::test_cross_reference_entity_encodes_punctuated_and_operator_aliases_as_literals
```

### Two verified exports and a directed comparison

The first scope follow-up passed all 420 Assistant, compilation, trial
review and projection tests in 530.00 s with
`PYTEST_ADDOPTS="-o tmp_path_retention_policy=failed" TMPDIR=/tmp nice -n 8 python "$O/reap.py" python -m pytest -q tests/test_{assistant*,case_assistant*,defense_harness*,workbench_assistant*,report_compil*,trial_review*,matter_memory_projection}.py`.
The scratch subreaper only collects orphaned test descendants.

`python -m pytest -q tests/test_binder_supplement.py tests/test_omega_gauntlet_transport.py -k 'supplement or delta_replay'`
passed 23 tests, 18 deselected, 21.17 s after the first 15 red cases.
`node tests/binder_supplement.cjs` first failed with the missing browser
operation. `python -m pytest -q tests/test_binder_calculation_replay.py`
first failed in 6.70 s before independent replay. Together the two files
with `-k 'replay or webcrypto'` passed 3 tests, 14 deselected, 16.61 s.
The direct challenge compares one valid set and 25 corrupt sets of
typed records with the independent browser arithmetic. The first
combined folder/CLI/transport run passed 84 in 139.49 s.

Fresh follow-up at `a7f2faa` with the initial comparison implementation
in the worktree, `python -m pytest -q tests/test_binder_supplement.py -k 'deck_only or authenticated_metadata or standalone_diff'`:
six failures in 12.72 s. Re-signed metadata admitted inconsistent
evidence or answer counts, a missing answer chain and boolean byte
lengths. A genuine added comparison with undated accounts and a separate
clock-only receipt were invisible to the change inventory. The standalone
reader now checks evidence-list and answer chain hashes, source bindings
and exact byte types. Comparisons include clocks, unresolved clock gaps,
panel fallback notices and omitted answer counts.

```sh
CHROMIUM="$O/runtime/usr/lib/chromium/chromium" python "$O/reap.py" python -m pytest -s -q tests/omega_binder_drill.py
```

* Navigation to `file:` was blocked by managed browser policy, 19.37 s.
  Used the existing offline drill design with one in-memory HTML response
  at a synthetic localhost origin, offline networking, service workers
  blocked and every other request rejected and counted. No browser policy
  change. Counted each of the 14 comparisons explicitly.
* The first loopback simulation failed on Playwright worker setup in a
  sandboxed automatic preview, 41.16 s. Verification now keeps the
  preview empty until the reviewer chooses an exhibit. Sandbox remains
  enabled. Changing the root expires in-progress verification and removes
  previous previews and comparisons. Browser passed 14/14 with zero
  network requests in 36.80 s, then again after the clock changes in
  **38.08 s**. Last pair, earlier root
  `bbb7c15d43039d8e0aa5f4412e66e5918710964ef3621df4464db6aecb8a82af`,
  later root `c0a134d6ac00ffed1fedd6c84a4d4a852cc146b19edda207d664f22ee0e407d5`,
  receipt `3bd073f6a972a97d322181d8ddd8966d44c6f5e13dd45cc24450d0cf3b2a49c8`.
  Random blinding and download timestamps change these values on each run.
  The drill compares exact downloaded bytes with a trusted
  `python3 -I -S tools/verify_exculpata_proof.py` process and challenges
  both roots, earlier original, manifest, sidecar, verifier, damaged,
  shortened and reordered receipt, later proof truncation and recovery.
* Ran `python -m pytest -q -s tests/test_trial_prep_loopback.py --basetemp="$d/run"`,
  1 passed in 23.74 s. Real loopback HTTP, 30 files, three originals,
  40 frames, proof `dea7c70273d993ba205bf3616e84016fc5dae2bbee2066e8b4aeeb49652fd8ac`,
  manifest `a0d981319c8eae2803c26ded95ce11e16f47886745845db268074466805e7880`.
  After application shutdown, `python3 -I -S tools/verify_exculpata_proof.py "$directory" --root "$root"`
  and `node scripts/courtroom-offline-drill.cjs "$directory" "$root"`
  passed with HTTP root `6f138cd26f284fab3e68652613763c016ed43601ab03af66f92337a4f220e3a7`.
  Isolated display, verified crop paired with video, private sentinel
  exclusion, blanking, replay, forgery and every one of 128 sibling
  bit changes checked.

**Limits.** v1 → v2 denotes earlier and later downloads of matching v4
private binders with distinct trusted roots, the same verifier, same
matter and same scope. Order comes from counsel. A selective disclosure
cannot prove an omission. Stable keys identify changed exhibits and
chapters. Content-addressed keys can show removals and additions. Answer
and deck slots can move. The receipt commits to these four inventories,
without copying the underlying passages. It exposes private identifiers,
does not revalidate the truth of an account and is not a work-product
merge. The independent v2 verifier replays portable typed arithmetic.
Use the application verifier for full v1 production and reference audits.
Local file permissions, external custody and physical screens require
separate rehearsal.

Final combined command for this step,
`python -m pytest -q tests/test_{binder_calculation_replay,binder_supplement,courtroom_binder,courtroom_disclosure,courtroom_integrity,singularity_gauntlet_courtroom,proof_review_regressions,omega_gauntlet_transport}.py`,
passed **89** in 185.06 s. `make fixture-check` passed 755 sources.
Both verifier copies SHA-256
`3ec949d3aa20850745eff96f43297abe9760e20c717e2dd9ef024a999c5dac51`.

### Act 2 follow-up | independent disk-backed readers

A fourth full run with ordinary files (`PYTHONPATH=src:. python -u
scripts/omega-scale-100k.py --work-dir "$SCRATCH/scale100d"`) completed the
two real process kills and audit in 2,360.88 s. **Timing failed.** The 50
exact and hybrid targets all ranked first. Exact p95 was 12.405 ms.
Two readers saw the 100000 to 101000 generation change over 3,881 reads,
44.283 ms p95, no timeouts. The 1,000 updates measured 25.126 ms p95.
Publication wait alone measured 18.949 ms p95. Write and commit measured
8.062 ms p95. Quantiles are separate and cannot be summed. Audit found
101,000 documents, 582,082 units and no lost, corrupt or orphaned entries.
Peak process RSS was 289.62 MiB. The SQLite source fingerprint matched
the earlier 100,000-document run.

```text
d162cc380cc6d70f9b5b65b834bf4671606e52a642d307105df411a3df2ccbc1  audit.json
1c0c7d7604eef7096bbec1637ad8f866026c358253392e8630f4a878fdb5dcce  result.json
aeffc8a284e42c4b527fae06f34528516d2a0a2d826700c8c905ab03802d9153  queries.json
8d38b67d45b34d4525cf999ba3c475eaf9663d2254c1eded272ba12c46dd2e4b  supplement.json
```

`python -m pytest -q tests/test_exact_index_contract.py -k proven_appends`
gave three failures, two passes, 69 deselected in 1.23 s. A committed
reader can repeat byte and position checks before taking the publication
lock after proving a bounded append. It then checks the complete lifetime
stamp and live grant under the lock. A second conflict, a restriction, a
cursor, a supplied accumulator, a change of lifetime or a non-append uses
the fully guarded path. The workbench still holds its existing source
lock. All 74 tests passed in 6.95 s. The first repeat was interrupted by
a session reset during admission after the 10,000-document progress log,
with no completed metrics.

The frozen small-recovery contract initially failed in 3.04 s on
`3d32d3a` because the script exposed no importable `run_drill`.
Both entry points now share a spawn-importable implementation. A small
rehearsal uses three neighboring terms per distractor so each hybrid
candidate set still includes at least eight distinct near misses. The
100K corpus bytes are unchanged. Every reported kill is the actual
child exit code.

`python -m pytest -q tests/test_omega_gauntlet_verification.py -k small_recovery -s`
checked 250 original plus 25 supplemental records. Two concurrent test
runs recovered every unit but missed the update target at 42.715 and
26.110 ms p95. The library returns the complete performance verdict and
raw counts for inspection. All CLI sizes still exit nonzero on a missed
target. The graph of supported pass conditions and limits is unchanged.
The frozen test checks crash recovery and absence of timeouts. Its first
complete returned receipt still had `passed=false` for performance at 37.815 ms
update p95, despite passing the integrity assertions. An isolated rerun
passed **both** in 10.78 s, drill time 9.73 s, 275 documents, 1,591 units,
two -9 exits, no lost, corrupt or orphaned entries, no timeouts, 50/50 on
both retrieval paths, p95 exact 12.410 ms, 27 concurrent probes at
54.152 ms p95, update 16.061 ms p95, peak process 56.79 MiB. The expanded
`tests/test_exact_index_contract.py` passed 76/76 in 8.98 s including the
CLI failure controls at both sizes.

### Act 4 | Defense workflow v3 discovery and accounting

The ten previously frozen fingerprint contracts failed on `3d32d3a` in
3.23 s (`python -m pytest -q tests/test_omega_gauntlet_assistant.py -k fingerprinted`,
13 deselected). Neither historical benchmark was edited. The 120-question
reviewed v3 data file has SHA-256
`44c336f1ec71993df3410a61e61ad324980df0e85fabf94760f28a0568d6d081`.
The first full rehearsal, calling `evaluate_scenario` on `load_scenarios()`,
passed 98/120 in 52.99 s. The failures included inadequate language for accounting
or instruction warnings in the reference policy, and three genuine premise
failures. The original verifier concatenated neighboring CSV cells across empty
columns. A row containing `10,,425` could invent a premise of 10425.

- `python -m pytest -q tests/test_assistant_numeric_fields.py` initially
  gave 11 failures and 4 passes in 5.47 s. The initial correction gave 15/15
  in 5.93 s. Two more checks for malformed and application-rendered rows
  caught a remaining failure in 1.40 s.
- Numeric extraction now parses raw CSV cells, handles numbered table renderings
  separately, preserves quoted thousands and excludes row and column ordinals.
  The same source-name context reaches the response and proof checks.
  `python -m pytest -q tests/test_{assistant_numeric_fields,case_assistant_verification_diagnostics,case_assistant_rich_tools,case_assistant_tools,assistant_proof_delivery,trial_gauntlet_proof,reference_audit_proof,proof_review_regressions}.py` passed 54 tests in 133.54 s.
- The bank and injection subset passed 24/24 in 9.53 s. A full rerun using
  the same pinned expectations passed 120/120 in 54.96 s across 777 turns,
  317 distinct cited locations summed per case and 56 verified receipts.
  This measures scripted tool use and deterministic verification on synthetic
  inputs. No learned model score follows from it.

The next 20 tests in `tests/test_defense_eval_v3.py` first measured
14 failures and six passes in 12.29 s before adapter and command changes.
The evaluator now denies even direct cross-matter list calls. All five
Assistant clients convey the same identity-bound evaluation option as
the existing generators. Only the standalone live command enters that
context after verifying the suite and the specific row. The configured
model destination and normal HTTPS transport still apply. A live matter
grant check wins over the reviewed synthetic scope. The nine adapter,
scope and long-chain tests passed in 10.39 s, then the 20 tests in 12.19 s.
These included real loopback HTTP (OpenAI-compatible chat and Ollama),
simulated HTTPS at the relay boundary, altered rows, mismatched grants,
token exclusion and refusal to overwrite a report. No external model
was contacted and no model quality, CONNECT service availability or
production accuracy is inferred.

- `python -m pytest -q tests/test_omega_gauntlet_{assistant,transport}.py`
  passed all 49 frozen cases in 61.01 s.
- The initial scorecard CLI run passed 120/120 in 55.843 s. A new control
  for a four-turn investigation caught a reporting error (one failure,
  20 deselected in 13.08 s). It distinguished sending working state from
  actually compacting an earlier tool response.
- `python -m case_intelligence.defense_v3_runner --output-dir "$SCRATCH/v3cardsB"`
  passed the 120/120 reference suite in 44.108 s. It measured 517 source
  records, 777 turns, 657 calls, 477 inspected locations, 317 cited
  locations, 56 verified receipts, 174 gap entries and zero fabricated
  references, near-miss citations, verifier omissions or execution errors.
  All 120 received working state. 60 compacted older results. Each of the
  nine scoring dimensions passed 120/120. The long chains require 25, 31
  and 40 turns. The command runs as a CI step and writes private scorecards.
  The timing-bearing JSON SHA-256 was
  `a51592519d533692dbd0d58ca7a63a73e9144d9bcc293e6c7460ee4a4227d553`
  and Markdown
  `d676a8bb52aba273e899c9d694112a6a16c8670d544a230103ecf56eb48f18ed`.
- `make fixture-check` verified ownership for 757 sources. All 25 frozen
  checksums passed again. The static graph measured 425 modules, zero
  forbidden edges and zero cycles. A baseline diff on both earlier
  versions of the defense suite is empty.

V3 uses small synthetic byte renderers, predefined passage projections
and an in-memory matter backend. Actual artifact review and solver
tools read the rendered bytes. The reference traversal has its own
position and is not evidence of a learned model's memory. The scorer's
required terms and known support spans cannot establish semantic or
legal correctness. See [v3 limits and live consent](../docs/EVAL.md#multi-turn-defense-workflow-v3).

The broader run `python -m pytest -q tests/test_{defense_eval_v3,pinned_generation_evaluations,case_assistant_eval,defense_eval_ci,import_boundaries,db_access_ratchet,workflow_jobs,workflow_checkout_token}.py` gave 108 passes and one failure in
146.51 s. The network regression detected 18 apparent host literals in
new XML renderers and filename handling. The package now shares the
existing Office namespace base, media types and relationships with the
extractor. The reference traverses the register named in the question
and uses recorded format kinds. The report writer uses actual paths.
Three obsolete reviewed host records were removed and none was added.
`make network-contract` passed. Replaying the entire v3 command after
the change retained all 120 passes and identical counts in 72.968 s.
Final scorecard digests for that run were
`b96fa1403d0d0fc3c7c630a829112298d09a8782f62ec14a6c286e407ae36695`
and `cbda7e949d0ab5f4b04b60284d5d28ef739c381ab9be510ac97b160913321b67`.

`python -m pytest -q tests/test_{defense_eval_v3,pinned_generation_evaluations,case_assistant_eval,defense_eval_ci,import_boundaries,db_access_ratchet,workflow_jobs,workflow_checkout_token}.py tests/test_{network_contract_filenames,office_layers,xlsx_shared_strings,omega_gauntlet_assistant,omega_gauntlet_transport}.py` passed 434 cases and failed one in 271.50 s. A
second inventory compares all filename contexts before and after the
scanner classifies them. It correctly flagged five additional local file
expressions, including the earlier OCR listing. The regression now
measures those five operations against actual v3 artifacts and an OCR
staging rehearsal with a deterministic decoder. It pins their exact
multiset, requires each observed name to trigger an outbound host finding
in destination context, and retains both existing complete inventory
equalities and the original receiver counts. It added no filename to any
permission rule. An initial test implementation reused a temporary
source directory (one failure in 4.88 s). Each negative control now has
its own directory. `python -m pytest -q tests/test_network_contract_filenames.py`
passed 242/242 in 36.34 s.

## Act 5 review checkpoint

The subsequent request is for draft pull requests for the work completed
so far. The local-only scope at kickoff ended with that request. No merge,
release, change to the default branch or request for an automatic review
is part of this handoff. This is a partial verification checkpoint.

### Committed sources and completed archives

On `2dcfc557de1480574306afc590421e0bb7308874`,
`python -m pytest -q tests/test_omega_commit_boundary.py` initially
reported five failures and three passes in 40.21 s. The registry already
contained the source when a catalog error removed the live entry or file.
An interrupted startup also left an incompletely reconciled store in
the cache. Direct reruns reproduced the loss of the actual stored bytes
and a sixth failure for the legacy link. The first repair allowed a
recursive read to publish twice. A tenth test reproduced this independently.

Only a failed admission before registry commit now rolls back its new
bytes. A failed catalog update stays pending until the next active store
access or mutation. A restart still reconciles from the registry. Reads
in a publication callback do not republish. A nested source write is
refused. The upload module ceiling fell from 677 to 674 lines.

`make fixture-check` passed for 761 sources before the broader run.
`python -m pytest -q tests/test_{omega_commit_boundary,omega_stateful_model,source_size_ratchet,import_boundaries,transaction_boundaries,db_access_ratchet,upload_occurrences,indexed_upload_names,indexed_search_workbench,upload_pilot,upload_status_race,lfp_dii_admission,load_file_admission}.py --durations=12`
passed 234 tests in 304.82 s.

In the first six-by-four recovery run, the binder endpoint returned
HTTP 200 after a simulated short exhibit. Four purge checks incorrectly
expected a completed exit from the current-exit query, which only returns
closing or confirmed exits. The corrected check requires no current exit,
a deleted lifecycle and a retained deleted history row bound to the same
purge identifier. All four recovery runs then passed in 12.78 s.

`python -m pytest -q tests/test_omega_archive_publication.py` initially
failed all six tests in 1.07 s. A short or substituted member could
survive packaging of a selective disclosure. Both packaging paths now
replay the finished ZIP against the root held before the write.
The source verifier and standalone file have the same SHA-256,
`bf02f493b318adff8b2d1b2ccf4e13e512a140f0ed6fc00290d3a6d2c6da103e`.
Verification can hold the decompressed binder in memory up to the existing
250 MiB content limit, in addition to the ZIP and process overhead.
The streaming handoff memory target does not apply to binder generation.

### Observed restart and state checks

`python -u -m tests.test_omega_crash_matrix` passed 24/24 in 94.072 s.
The 24 ordered JSON lines including timing and per-run identifiers have
SHA-256 `64f375602d2e8404f951fc0778275d64eba961c2154bfd411f521655d1748a1a`.
The six boundaries are admission, index publication, review sweep,
authenticated import, binder export and explicit purge. Each saw one
SIGKILL exit (-9), one simulated ENOSPC, one actual second-writer
SQLITE_BUSY (5) and one short write. Three short writes used a child
file-size limit and measured 2,104-byte partial WALs (778). The other
three shortened staged source, snapshot or exhibit content. These are
selected process and storage failure points, with no power-loss claim.

For all 24, SQLite integrity and foreign-key checks passed, the revoked
principal remained denied and there were no lost committed originals or
leaked response leases. Two reopens produced the same recovery digest.
Digests cover the source identities, selected review state, bindings and
outcomes under test. Session and audit timestamps can change. Interrupted
imports can leave separate owner-only incomplete copies. Retrying a purge
required a new signed session and explicit consent. The post-fix command
`python -m pytest -q tests/test_omega_archive_publication.py tests/test_omega_crash_matrix.py tests/test_courtroom_{binder,disclosure}.py tests/test_binder_supplement.py`
passed 46 cases in 36.49 s.

An initial publication scan flagged generated local Hypothesis constants
containing a compatibility name. The generated cache was moved outside the
checkout. Stateful runs now use a private temporary directory and restore
the previous setting on failure. The publication rules are unchanged.
`python -m pytest -q -s tests/test_omega_stateful_model.py tests/test_omega_gauntlet_verification.py -k "hypothesis_histories or source_constants or model_sequences"`
passed 3 tests, 23 deselected, in 59.05 s and left no checkout cache.

The longer `OMEGA_FUZZ_EXAMPLES=5000 python -u -m tests.test_omega_stateful_model`
run was interrupted for the review handoff. The last progress line was
600 generated schedules and 6,914 checkpoints. There is no final distinct
count or stress pass. The model uses two SQLite connections, signed preview
identities, a scripted proposal client, local grant checks and disposable
storage. It does not certify deployed gateway behavior or learned-model
accuracy. Large parser and mutation campaigns, formal refinement, the two
adversarial review rounds and the final combined gates remain open.

### Review publication preflight

A local tree check with a pre-rename installation flagged the synthetic
owner path in `tests/test_publication_gate.py`. That test is byte-identical
to the upstream base. The supported installer, checker and all companion
files were taken directly from the verified remote base
`0aa1ec4220514f1f4b8e1127fe9887267a39b466`. The installer pinned a new
external hook with the existing external Python and pypdf 6.20.0.
Each installed source file compared equal to its upstream blob.
The previous installation remains intact. No rule, exception, identity,
media disposition or deny-list setting was added or overridden.

### Disk-backed scale result for review

The run already in progress on the Act 4 snapshot
`2dcfc557de1480574306afc590421e0bb7308874` finished in 1,817.62 s.
`PYTHONPATH=src:. python -u scripts/omega-scale-100k.py --work-dir "$SCRATCH/scale100g"`
passed the performance and integrity checks on ordinary files in this
environment. This measurement predates the Act 5 storage changes.

After a process kill, admission recovered the identical 50,000-document,
288,164-unit prefix. The full 100,000-source digest matched the earlier
runs. A separate kill during indexing left 50,000 entries to recover and
50,000 to rebuild. All 50 exact targets were found and all 50 hybrid
targets ranked first. The exact p95 was 45.250 ms. Across 3,132 concurrent
reads the p95 was 60.962 ms with no timeouts. The 1,000 supplemental index
updates measured 21.030 ms p95. Separate admission measured 29.615 ms p95.
Peak process memory was 289.76 MiB. The final audit found 101,000 documents,
582,082 units and no loss, corruption or orphaned entries. Earlier missed
timings remain relevant under contention. The SHA-256 of `result.json` is
`75b9c55add5575c8e3ee221a6960358f93f0b496ad16dfbf128272dcc06202e5`.
