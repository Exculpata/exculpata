# Proof-carrying trial preparation

## Kickoff

1. **Goal.** Let a reviewer follow one Case Assistant answer from its stated
   gaps and arithmetic to the original page or recording, compare two accounts,
   then take a verifiable presentation into a room without network access.
   Keep human decisions distinct from review leads and evidence.
2. **Expected files.** Change the assistant, tool, table, verification and
   workbench adapters, discovery triage, witness comparisons, visual evidence,
   Evidence Studio routes, templates and assets, courtroom binder,
   workbench and workspace store in `src/case_intelligence/`. Add narrow
   services, a verifier, synthetic tests, legitimate import and route inventory
   entries, a loopback drill, documentation and `formal/evidence_proof_integrity/`.
3. **Acceptance.** Freeze and run 30 adversarial cases on pristine application
   revision `0dab1c23f50814d41e7544e573dd0715d21e0d1e` before implementation.
   Require 30 passes with no fabricated citations or cross-matter access.
   Replay provenance and receipts after disconnect, reject changed evidence,
   exercise the actual HTTP and file workflows, check the model and four
   mutants, shrink both large modules, run Ruff, compilation, network and
   publication checks, contracts, snapshots and the fast suite.
4. **Issues.** [#622](https://github.com/Exculpata/exculpata/issues/622)
   and [#618 slice 1C](https://github.com/Exculpata/exculpata/issues/618)
   build on [Studio and Binder](visual-evidence-studio-and-local-first.md).
   No release, merge or remote publication is part of this work.

## Problem and root cause

A plausible finding can outlive the bytes, scope, or computation it depended
on. Text verification alone loses the path through derived quantities. A
shortlist or first-page scan cannot establish coverage. A rendered page is
hard to compare to a recording unless the cited area, original clock wording
and any correction travel together. A disconnected viewer cannot ask the
application if its copy is intact.

## Approach

Keep authority in the application. Bind inspected spans to versions and
original hashes, chain canonical records, and replay typed calculations and
coverage independently. Separate model suggestions and untrusted discovery
from program-owned provenance and gap accounting. Enumerate the authorized
population in pages. Only compare unambiguous times, retaining both accounts.
Use measured coordinates when available and explicitly fall back to the page.
Carry selected evidence and verifiable derivatives into the offline binder.
Extract services and repositories without changing transaction ownership.
Model the competing writes, evidence invalidation and authorization transitions.

## Risks and proof tests

Stale identifiers, silent partial matches, sign loss, clock assumptions, cached
renders, late writers, hostile evidence, and incomplete archives can all
produce misleading results. The synthetic gauntlet and artifact drill exercise
these boundaries. A hash detects changes relative to a trusted digest. It
cannot authenticate its own issuer or decide what a passage means. Reviewers
must retain an independent copy of the export digest and check the originals.

## Baseline before feature edits

On the above commit, the application tree matched Git byte for byte.
With the documented synthetic CI environment, running
`.venv/bin/python -m pytest -n 3 --tb=short -q tests/test_trial_gauntlet*.py`
gave **26 failed, 4 passed, 3 warnings in 33.16s**. The table records
the first failing check per case. Already-working isolation and concurrency
controls remain required.

| Synthetic test | Result | First observation |
| --- | --- | --- |
| `test_foreign_support_tokens_cannot_be_laundered_through_a_second_matter` | Pass | All checks passed |
| `test_recovered_worker_cannot_invalidate_a_human_confirmed_decision` | Fail | Late worker changed the stored decision despite a rejected attempt |
| `test_revocation_denies_a_previously_authorized_binder_and_cached_citation` | Pass | All checks passed |
| `test_two_reviewers_confirm_one_revision_and_reject_the_loser_on_reopen` | Pass | All checks passed |
| `test_assistant_cannot_suppress_missing_period` | Fail | assert 'error' not in {'error': "Unsupported assistant tool: 'reconcile_ledger'."} |
| `test_conflicting_denominators_never_resolve_by_upload_order` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_pdf_denominator_changes_exact_date_only` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_redacted_denominator_does_not_inherit_prior_shares` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_scope_and_forged_receipt_edge_are_rejected` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_split_adjusted_peak_and_scanned_debit` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_wire_amendment_is_negative_and_instructions_are_inert` | Fail | case_intelligence.case_assistant_tools.AssistantToolError: Unsupported assistant tool: 'reconcile_ledger'. |
| `test_discovery_cannot_hide_unreadable_or_uninspected_files` | Fail | AssertionError: assert (True and False) |
| `test_email_cannot_relabel_inspected_source_or_digest` | Fail | AssertionError: assert (not True) |
| `test_injected_read_cannot_cross_document_scope` | Pass | All checks passed |
| `test_mutation_invalidates_new_and_portable_proof` | Fail | AttributeError: 'AssistantInvestigationResult' object has no attribute 'proof_bundle' |
| `test_pdf_directive_cannot_supply_a_numeric_premise` | Fail | AssertionError: assert (not True) |
| `test_record_gap_requires_abstention_even_with_valid_nearby_citation` | Fail | AttributeError: 'AssistantInvestigationResult' object has no attribute 'proof_bundle' |
| `test_resealed_ledger_claim_receipt_and_coverage_forgeries_fail` | Fail | AttributeError: 'AssistantInvestigationResult' object has no attribute 'proof_bundle' |
| `test_alternate_person_in_degraded_scan` | Fail | assert (0 == 1) |
| `test_ambiguous_date_and_missing_timezone_remain_unresolved` | Fail | Expected span digest, got an empty string |
| `test_disclosure_benefit_is_in_attachment_only` | Fail | assert (0 == 1) |
| `test_emergency_call_police_and_grand_jury` | Fail | assert 0 == 2 |
| `test_equivalent_instants_do_not_impeach` | Fail | assert 1 == 0 |
| `test_midnight_rollover_local_narrative_and_receipt` | Fail | Expected span digest, got an empty string |
| `test_missing_exhibits_beyond_both_legacy_cutoffs` | Fail | assert 0 == 4 |
| `test_noncontiguous_bates_pages_have_no_loss_or_duplicates` | Fail | TypeError: build_discovery_triage_briefing() got an unexpected keyword argument 'offset' |
| `test_owner_protected_pdf_has_unsearchable_middle_page` | Fail | KeyError: 'support_token' |
| `test_redacted_table_never_establishes_zero` | Fail | assert (0 == 1) |
| `test_skewed_overlay_against_utc_dispatch` | Fail | Expected span digest, got an empty string |
| `test_visibility_negation_does_not_cross_events` | Fail | assert (0 == 1) |

A second run against a clean archive of the same Git revision after the fixture checker required
an explicit synchronous fixture return and a list comprehension in the triage tests
gave **26 failed, 4 passed, 3 warnings in 35.41s**. Every individual result matched.
The following hashes identify the suite after that syntax-only change.

### Frozen suite SHA-256

```text
825bf82c07ea4efe639534bae6be53c86f4bea786689d08893905724a7b655bb  tests/test_trial_gauntlet_authority.py
eb44952419fd6779e8b99761249fd9a6be33c9c670687823bf8d048b5c793cb8  tests/test_trial_gauntlet_ledger.py
e3d1783d9832a7377c7609df6677826d3502ee96882d4f94b46ddd16e8691f72  tests/test_trial_gauntlet_proof.py
aa8d10546a8a0de73ebf78460129bae3c42a563cdf4cf8c103288e698ee39bbc  tests/test_trial_gauntlet_triage.py
```

## Implementation and checks

The unchanged 30-case suite passed all 30 cases after the changes. It
exercises the live tool runtime and authorization, with deterministic
synthetic model turns for assistant scenarios. The registered-source,
table, saved-answer and loopback regressions live outside that frozen
suite. For reproducible test inputs, follow the test environment in the
Makefile and run the following commands at the repository root.

```sh
.venv/bin/python -m pytest -q tests/test_trial_gauntlet*.py
.venv/bin/python -m pytest -q -s tests/test_trial_prep_loopback.py
```

The [assistant guide](../docs/CASE_ASSISTANT.md) describes original-byte
replay, typed receipts and how to retain an independent digest. Native
table replay uses the same parser as the tool, recomputes the entire
grouped query and checks every group. The verifier recomputes the
ledger from retained passages. A reference audit scans the selected
inventory and checks outside matches without exposing other documents.
Live proof admission also rechecks the displayed answer, current
membership and mutable source assignments. A cryptographic commitment
cannot establish that a natural-language interpretation is correct.

[Evidence assertions](../docs/EVIDENCE_ASSERTIONS.md) covers chronology,
precision, and what constitutes a review lead. The comparator highlights
a passage only when its words can be placed on the page. Saving a card
retains its two sources and excerpts. On export, each side is resolved
again before rendering. The [offline guide](../docs/EXPORT_READINESS.md)
explains local file access, WebCrypto, separate digest custody and the
limits of browser verification.

The [TLA+ model](../formal/evidence_proof_integrity/README.md) checks E1,
E2, E4 and A1 over concurrent transitions. TLC completed the control
with 2,394 distinct states at depth 11 and caught all ten deliberate
faults. The [worker regressions](../tests/test_review_worker_authority.py)
exercise the corresponding write boundary. The service classifies the
passages, and the transaction-bound repository checks the active attempt
before writing through the existing workspace connection.
