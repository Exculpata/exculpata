# Evolving the Exculpata core

Status: architectural direction; no runtime or storage change in this document.
The [north star](PRODUCT_NORTH_STAR.md) defines why these boundaries matter.
[Architecture](ARCHITECTURE.md) describes the implementation that exists today.
[ADR 0001: Core and modules](adr/0001-core-and-modules.md) records the proposed dependency boundaries.

## Keep the application in charge

Build a modular application with separately deployable model/media workers where
needed. A stable core need not start as a plugin marketplace or distributed
rewrite. Local operation should remain straightforward; moving workers onto
more hardware must not create a second authority for permissions or findings.

| Boundary | Owns | Extension rule |
| --- | --- | --- |
| Matter and access | Matter identity, memberships, policy, source-role scope, lifecycle | Every read/write/job rechecks access; modules cannot grant themselves scope. |
| Sources and provenance | Received occurrences, versions, extraction identity, locators, original support | Preserve production relationships and stable references; summaries never replace originals. |
| Work and resources | Durable job state, attempt fencing, admission, cancellation, accounting | Providers run admitted work; retries cannot refund charged calls or overwrite newer attempts. |
| Human knowledge | Notes, decisions, entity reconciliation, memory selections, saved work | Machine proposals never overwrite reviewer decisions; mutations use revision checks. |
| Retention and portability | Export contracts, closure, deletion, backup/restore, audit | New persistent records join the same lifecycle and restoration boundary. |

Intake, exact/semantic search, document/media review, investigation, full-text
analysis, synthesis, entities, and report compilation are feature modules using
those contracts. Runtime/model adapters advertise capabilities and resource
requirements while retaining artifact identity and provenance. A capability
advertisement does not replace acceptance of the selected model/runtime pair.

## Extract one boundary at a time

1. Choose the next authorized product slice and identify the smallest cohesive
   service it touches. Write the visible behavior and transaction invariants
   before moving code. Existing focused modules are the starting point.
2. Capture regressions at the existing public workflow boundary, including
   cross-matter denial, concurrent changes, cancellation/recovery, stale source
   support, and human edits where relevant.
3. Extract orchestration from `workbench.py` into that service. Keep routes and
   templates as callers. Inject narrow dependencies; do not pass the entire
   application into a new file and call the coupling solved.
4. Extract the relevant repository operations from `workspace_store.py` behind
   an explicit unit-of-work boundary. Keep authorization checks, source-scope
   validation, and final save atomic where they are atomic today. Do not introduce
   independent connections that silently split a protected transaction.
5. Keep legacy entry points delegating during migration. Prove persisted jobs,
   prior saved work, exports, and recovery remain compatible before removing
   old paths. If storage changes, supply migration and clean-restore evidence.
6. Keep behavior changes and mechanical movement separately reviewable. No
   arbitrary file-size target justifies a risky rewrite during feature delivery.

Slices 16 and 17 now use `entity_service.py`, `entity_repository.py` and
`entity_discovery.py` / `entity_extractor.py` for entity/mention operations,
discovery and reconciliation,
with explicit actor/matter authority and shared transaction scope. Slice 18
extends these boundaries without moving persistence SQL into routes.
The [full-text synthesis adapter](FULL_TEXT_SYNTHESIS.md) reuses
`hierarchical_synthesis.py` through a validated input contract. Its narrow
repository owns streamed input snapshots and revision checks on the existing
connection; its service owns evidence admission and shared-engine orchestration.
The composition retains source guards and the authorized final-save transaction.
Source roles, unified matter memory and production relationship preservation in
the boundary table are intended contracts, not claims of implemented workflows.

## Evidence that modularity helped

A module can be exercised through a narrow interface without constructing the
whole web application. Its dependencies and transaction owner are explicit. A
model adapter can change without rewriting evidence or retention semantics.
Existing saved work survives the change. Integration and recovery checks still
exercise the real composition. Smaller files alone are not success.

The [cited records v1 proposal](architecture/records.md) specifies a portable
evidence/review boundary and synthetic chronology acceptance, including a manual
no-model baseline. It introduces no runtime callers or new knowledge store.

## Import boundaries in the application

The layer map lives in `tests/snapshots/import_layers.json`. The executable
check in `tests/test_import_boundaries.py` resolves package, relative, nested,
and type-only imports. It rejects direct and indirect cycles, including a
self-import. A list of accepted violations cannot make the check pass.
The graph receipt contains one singleton for each mapped module. When a module
is added, classify its responsibility and check its edges before recording
another singleton.

The following cases explain where new work belongs.

- Source intake owns native PDF extraction and descriptor-relative file access.
  Neither the scanner nor a workbench upload needs a development fixture.
- Shared contracts describe candidate locations, request limits, immutable
  evidence and source-window validation. A renderer handles escaping, capacity
  and portable filenames. Rendering helpers never choose the matter or grant
  access to a source.
- The retrieval module owns hybrid ranking, embedding and reranking dispatch,
  and the PostgreSQL projection. The review benchmark exercises those same
  implementations. A configured model name without a verified runtime revision
  retains its unvalidated warning.
- Storage owns the review ledger, budget charging and answer-context receipts
  on the caller's connection. Claims, retries and export readers use the same
  synthesis validation functions. Only the workflow calls a generator.
- The application composes routes and response leases. Code that needs a
  lease accepts the lease operations. The interface does not authorize reads.

Run `python -m pytest tests/test_import_boundaries.py tests/test_omega_import_policy.py
tests/test_transaction_boundaries.py tests/test_authority_contract.py` after
a move. The last two checks exercise real connection ownership and installed
routes. A clean graph alone says nothing about either runtime property.
