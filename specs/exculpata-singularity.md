# Exculpata Singularity

## Kickoff

1. **Goal.** From one local workspace, follow a charge through the produced
   originals, test competing accounts and calculations, revisit changes after
   a supplement and present only material selected for disclosure. Preserve
   human decisions and name any gaps before relying on an answer.
2. **Expected files.** Extend the source, evidence, assistant, ledger,
   proof, archive, courtroom, workbench and repository boundaries under
   `src/case_intelligence/`. Add synthetic gauntlets and regression checks
   in `tests/`, a portable verifier in `tools/`, a scale drill in `scripts/`,
   a bounded model and trace checks in `formal/exculpata_singularity/`,
   and update the architecture contract, inventories and guides.
3. **Acceptance.** Freeze 150 tests against unchanged production revision
   `ed58961d747930fba1073621e0f798b4e5059b79` before implementation.
   Require at least 135 baseline failures and passing isolation controls,
   then all 150 and the prior 30 plus loopback. Verify selective and full
   exports against independent digests, reject altered bytes and stale
   edits, restore cleanly, measure a 10,000-item run and a real interrupted
   restart. Run TLC control, 20 mutants and observed traces, 25 Python
   mutations, architecture and size checks, and full contributor gates.
4. **Issues.** The local engineering brief extends
   [#622](https://github.com/Exculpata/exculpata/issues/622) and
   [#618 slice 1C](https://github.com/Exculpata/exculpata/issues/618).
   These are related issues. This branch makes no remote claims or releases.

## Problem and root cause

A statement can outlive the version of a production on which it rests.
Allegations, reviewer decisions, derived calculations, and original words
have different authority. Replacing a document in a supplemental production
or comparing two uncalibrated clocks can turn a plausible account into
misleading work product. A full evidence archive is unsafe for limited
disclosure. Monolithic composition obscures where these decisions are made.

## Approach and failure tests

Use the same admitted originals, scope, tool runtime, optimistic revisions
and authorized transactions in the assistant and the workbench. Compare
occurrences by digest and location. Keep ambiguities visible. Preserve an
independent trust anchor for replay. Exercise malformed inputs, omissions,
stale competing writes, hostile document instructions, revoked access,
presentation isolation and interrupted handoffs. Test the public routes,
actual exported files and prior data contracts after module extraction.
A finite trace or valid hash cannot establish meaning, intent or legal merit.

## Frozen baseline

Git reported a clean production tree. On the revision above, running
`.venv/bin/python -m pytest -q --tb=short tests/test_singularity_gauntlet_*.py`
with the synthetic CI environment returned **148 failed, 2 passed, zero errors
or skips in 14.21 s**. Both isolation controls passed. Separately, all four
existing `test_trial_gauntlet_authority.py` cases passed in 10.29 s.
The table identifies the first unmet contract. Most new APIs were absent,
so a failing import tests availability only until its assertions can run.
The two fixture generators create a synthetic charge and three productions,
including the later partial delivery and replacement original.

### SHA-256 of frozen tests and fixture generators

```text
35176e19947aba2f632da9c80517bb1f6da2e83eece029757d0f9c17d5208925  tests/singularity_case.py
90ccac05a303c2a0e11d252f5eb83a6bb57177b5103fda78938dcce46afe2622  tests/singularity_media.py
4ff8d71f0753d1f59d20be7c31f63b60f75ac81b5d3e8e6106e30aa25082d1ba  tests/test_singularity_gauntlet_authority_chaos.py
566a882e155e172828fd3a2a685659e4c858cd5b6aaf4563aaf7468d5203deee  tests/test_singularity_gauntlet_case_engine.py
bb84d64916bf70f7178f8e2cd8145344e5d1345afb94667c52c232e3365c036c  tests/test_singularity_gauntlet_courtroom.py
d47aa890d9c03863e367abdfa7113a6062df893f9998a07c192cbec606443492  tests/test_singularity_gauntlet_cross_exam.py
5b5f8119649659c725646a48442289994a08225971c8707f931c7784fdec39fc  tests/test_singularity_gauntlet_delta_daemon.py
9e7d49d0f9ecf6c7493e9ec6f00d51bb250ca7b1b9dd73ecafa1c1aa0ef97c25  tests/test_singularity_gauntlet_multimodal_forensics.py
652ae4a56084aa4a62ff6b7a2def6e4adb2c7c367a181f2b73656a643fd81690  tests/test_singularity_gauntlet_proof_refinement.py
1b8ce0f581ffb378d4c5021215143c3d78132fc3f5f7940ad4bb2df88f8a4a4f  tests/test_singularity_gauntlet_solvers.py
```

| Suite | Test | Result | First observation |
| --- | --- | --- | --- |
| authority_chaos | `test_visibility_tracks_grants_on_an_independent_connection` | Pass | All checks passed |
| authority_chaos | `test_foreign_owner_cannot_enumerate_by_slug_or_internal_id` | Pass | All checks passed |
| authority_chaos | `test_authorization_requires_live_membership_at_issue` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_same_actor_cannot_reuse_scope_across_two_accessible_matters` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_same_matter_cannot_launder_scope_between_two_current_members` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_fabricated_scope_of_correct_type_has_no_authority` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_late_worker_must_revalidate_after_revocation` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_reopen_requires_a_new_capability` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_protected_transaction_rejects_second_workspace_connection` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| authority_chaos | `test_interrupted_authorized_work_releases_transaction_and_scope_lock` | Fail | ModuleNotFoundError: No module named 'case_intelligence.matter_authority' |
| case_engine | `test_explicit_origin_persists_in_catalog_and_role_service[charging_document]` | Fail | case_intelligence.store_records.WorkspaceProblem: Choose Unclassified or Background document. |
| case_engine | `test_explicit_origin_persists_in_catalog_and_role_service[defense_background]` | Fail | case_intelligence.store_records.WorkspaceProblem: Choose Unclassified or Background document. |
| case_engine | `test_explicit_origin_persists_in_catalog_and_role_service[discovery_production]` | Fail | case_intelligence.store_records.WorkspaceProblem: Choose Unclassified or Background document. |
| case_engine | `test_explicit_origin_persists_in_catalog_and_role_service[defense_investigation]` | Fail | case_intelligence.store_records.WorkspaceProblem: Choose Unclassified or Background document. |
| case_engine | `test_stale_reclassification_cannot_promote_an_allegation` | Fail | case_intelligence.store_records.WorkspaceProblem: Choose Unclassified or Background document. |
| case_engine | `test_two_counts_with_same_element_do_not_merge` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_charge_is_never_its_own_evidence` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_even_verbatim_repetition_does_not_turn_context_into_evidence[defense_background]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_even_verbatim_repetition_does_not_turn_context_into_evidence[defense_investigation]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_even_verbatim_repetition_does_not_turn_context_into_evidence[background]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_even_verbatim_repetition_does_not_turn_context_into_evidence[unclassified]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_two_versions_from_one_witness_do_not_corroborate` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_distinct_attributed_originals_preserve_individual_locators` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_denying_statement_is_a_counter_not_an_affirmation` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_uncalibrated_clock_remains_a_gap` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_missing_reference_retains_specific_request` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_forged_excerpt_cannot_survive_stale_digest` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_theory_tree_cites_both_sides_but_never_private_context` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_theory_never_creates_missing_testimony` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| case_engine | `test_invalid_support_cannot_be_used_as_counter_theory` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_theory' |
| courtroom | `test_all_records_replay_against_separate_root` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_arithmetic_slice_opens_its_transitive_dependencies_only` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_one_exhibit_has_no_inventory_count_or_variable_tree_depth` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_blinding_prevents_recognizing_empty_sibling_branches` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_missing_opening_is_not_proof_of_the_empty_set` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'disclose_evidence' |
| courtroom | `test_unknown_exhibit_cannot_fall_back_to_export_all` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'disclose_evidence' |
| courtroom | `test_shared_key_cannot_rebind_an_original` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_resealed_wrong_arithmetic_is_rejected_at_admission` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_circular_receipt_dependency_is_rejected_even_if_numerically_consistent` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_traversal_cannot_be_committed_as_an_original` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_private_extension_cannot_ride_in_an_exhibit` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_wrong_trust_anchor_locks_even_intact_media` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_altered_original_rejects_downstream_opening` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_missing_premise_blocks_even_unchanged_result` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_removing_record_without_path_is_rejected` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_changed_branch_hash_rejected` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_unchanged_digest_cannot_mask_another_version` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_infeasible_core_replays_without_unrelated_exhibit` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_zero_weight_cycle_is_not_impossible` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_nonminimal_negative_cycle_cannot_smuggle_an_unrelated_exhibit` | Fail | AttributeError: module 'case_intelligence.proof_bundle' has no attribute 'merkle_evidence' |
| courtroom | `test_disclosed_archive_verifies_offline_then_refuses_byte_flip` | Fail | Full binder returned for restricted selection |
| courtroom | `test_projection_template_has_no_case_data_or_private_controls` | Fail | KeyError: "There is no item named 'jury.html' in the archive" |
| cross_exam | `test_chronology_uses_instants_instead_of_lexical_local_dates` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_cited_changes_keep_exact_words[A red van.-A blue van.-color]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_cited_changes_keep_exact_words[I could see the gate.-I could not see the gate.-visibility]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_cited_changes_keep_exact_words[There were 2 crates.-There were 5 crates.-quantity]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_cited_changes_keep_exact_words[Arrival 2026-10-01T03:30:00Z.-Arrival 2026-10-01T04:30:00Z.-time]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_no_cross_event_drift` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_no_cross_witness_drift` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_equivalent_clocks_do_not_generate_impeachment` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_ambiguous_clock_does_not_drive_a_confrontation` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_omission_after_report_exposure_is_labeled_for_review` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_subsequent_repetition_is_not_the_first_appearance` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_four_steps_are_cited_and_last_admission_ends` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_denial_preserves_precise_audio_and_page_confrontation_payloads` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_editing_a_question_preserves_immutable_quote` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_stale_edit_is_rejected` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_credit_links_keep_perception_and_benefit_as_review_topics` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_markdown_preserves_branches_and_anchors` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| cross_exam | `test_docx_has_a_real_document_with_the_cited_working_draft` | Fail | ModuleNotFoundError: No module named 'case_intelligence.trial_chapters' |
| delta_daemon | `test_same_bates_replacement_retains_both_byte_identities` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_partial_delivery_splits_demand_without_hiding_remainder` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_large_hole_is_compressed_and_unrelated_prefix_never_closes_it` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_repeated_identical_bytes_are_confirmation_not_new_support` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_shifted_label_carries_digest_without_asserting_tampering` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_affected_dependency_closure_is_order_independent_and_exact` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_bad_digest_is_never_accepted_as_a_confirmation` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_unapproved_rows_never_enter_docx_markdown_or_csv` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_export_formula_injection_and_missing_locator` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_interrupted_sweep_resumes_at_first_unfinished_step` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_sweep_checks_cancellation_and_budget_before_dispatch` | Fail | ModuleNotFoundError: No module named 'case_intelligence.production_delta' |
| delta_daemon | `test_authenticated_handoff_randomizes_and_round_trips_binary_originals` | Fail | ModuleNotFoundError: No module named 'case_intelligence.portable_matter' |
| delta_daemon | `test_handoff_rejects_damage_before_exposing_plaintext[truncation]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.portable_matter' |
| delta_daemon | `test_handoff_rejects_damage_before_exposing_plaintext[bitflip]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.portable_matter' |
| delta_daemon | `test_handoff_rejects_damage_before_exposing_plaintext[wrong-key]` | Fail | ModuleNotFoundError: No module named 'case_intelligence.portable_matter' |
| multimodal_forensics | `test_nested_message_to_office_occurrences_have_a_digest_chain` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_equal_bytes_in_different_families_are_distinct_occurrences` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_untrusted_paths_never_become_output_paths` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_tar_symlinks_and_hardlinks_do_not_alias_an_admitted_sibling` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_high_expansion_member_is_refused_without_hiding_siblings` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_depth_limit_identifies_unopened_container` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_archive_budget_is_global_across_siblings` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_child_count_limit_reports_truncation` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_magic_bytes_overrule_a_misleading_filename` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_encrypted_zip_member_stays_in_inventory_without_a_password_prompt` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_missing_or_infected_scanner_blocks_nested_parsing` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_camera_mute_has_exact_duration_and_signal_measurements` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_camera_video_pts_gap_is_distinct_from_audio_silence` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_clean_camera_does_not_inherit_findings_from_identical_video_frames` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_emergency_audio_is_not_an_active_video_record` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_sustained_low_floor_is_distinct_from_digital_zero` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_truncated_media_cannot_report_an_all_clear` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_offset_sign_and_skew_bounds_are_preserved_per_stream` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_conflicting_calibration_is_not_averaged` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_unconfirmed_uncited_clock_never_becomes_an_anchor` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_occluded_text_in_pdf_is_a_page_level_review_lead` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_visible_text_is_not_occluded_and_metadata_remains_separate` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_image_timestamp_reversal_does_not_repeat_exif_instructions` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| multimodal_forensics | `test_reversed_email_hops_are_flagged_in_header_order` | Fail | ModuleNotFoundError: No module named 'case_intelligence.discovery_forensics' |
| proof_refinement | `test_two_seeded_recovery_schedules_preserve_human_authority` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Crash-written-True]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Resume-attempt-1]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Edit-revision-2]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[StaleEditor-human-0]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[LateWorker-revision-0]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Revoke-member-True]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[DeniedRead-exposed-True]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Supplement-sources-1]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_one_wrong_observation_invalidates_the_whole_trace[Purge-sources-2]` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_trace_compiler_rejects_injected_tla_or_untrusted_extra_columns` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_eof_and_duplicate_transition_are_not_stuttering_steps` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_canonical_runtime_log_omits_evidence_and_refuses_implicit_boolean_casts` | Fail | ModuleNotFoundError: No module named 'formal.exculpata_singularity' |
| proof_refinement | `test_trace_and_model_runners_refuse_unpinned_tool_before_invocation` | Fail | Absent model runner |
| solvers | `test_nonlocal_infeasibility_retains_only_the_three_joint_causes` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_zero_slack_cycle_even_beyond_binary_float_precision` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_antimeridian_short_arc_uses_decimal_meters` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_antipode_and_pole_have_no_singularity` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_coordinates_outside_earth_rejected_before_distance` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_physical_incompatibility_carries_speed_clock_and_minimal_proof` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_explicit_offset_and_zulu_clock_collapse_to_same_instant` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_fall_back_fold_without_offset_cannot_supply_conflict` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_nonexistent_spring_clock_is_quarantined` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_no_zone_no_inference_even_next_to_zoned_event` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_opposite_skew_extremes_make_trip_feasible` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_location_error_discs_overlap` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_cell_tower_is_not_a_device_position` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_handle_collision_is_a_lead_never_subject_identity` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_message_burst_silence_missing_sequence_and_raw_clock` | Fail | ModuleNotFoundError: No module named 'case_intelligence.movement_solver' |
| solvers | `test_multihop_interest_has_replayable_upstream_edges` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_direct_and_indirect_interests_are_added_once` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_cross_class_denominators_are_not_combined` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_split_and_dilution_are_date_ordered` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_redacted_position_has_bounds_never_inherits_prior_snapshot` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_ownership_cycle_is_an_explicit_gap` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_confirmations_retain_both_citations_but_one_movement` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_same_confirmation_id_conflicting_destination_withholds_both` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_ordered_three_account_round_trip_keeps_every_wire` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_no_round_trip_across_currency_without_conversion` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_one_byte_change_invalidates_only_dependent_paths` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |
| solvers | `test_changed_text_under_old_digest_rejected` | Fail | ModuleNotFoundError: No module named 'case_intelligence.flow_ledger' |

## Engineering and defense capability ledger

This section records the earlier implementation measurements through
`1b66016`. The ZIP roots, 96-bit opening paths, route counts and module
sizes below describe that checkpoint. Use the [review results](#review-results)
for the current protocol, coverage and compatibility limits.

### Frozen cases and existing controls

The first checkpoint, `494e57f`, contains the baseline and hashes above.
All ten files match that checkpoint byte for byte. The implementation
passed every frozen case, with no skips or retries within the measured run.

| Suite | Passed before | Passed after |
| --- | ---: | ---: |
| Source roles, matrix and theory | 0/20 | 20/20 |
| Attributed accounts and examination | 0/18 | 18/18 |
| Containers, media and document inspection | 0/24 | 24/24 |
| Motion, transfers and ownership | 0/27 | 27/27 |
| Presentation and selective disclosure | 0/22 | 22/22 |
| Supplements, sweep and appendix | 0/15 | 15/15 |
| Proof and refinement | 0/14 | 14/14 |
| Authority and competing writes | 2/10 | 10/10 |
| **Frozen total** | **2/150** | **150/150** |

The earlier trial controls passed 30/30, comprising 12 triage, 7 ledger,
7 proof and 4 authority cases. Both loopback tests passed. To replay the
checks, run from the repository root with its test environment.

```sh
git show 494e57f:specs/exculpata-singularity.md | grep -E '^[a-f0-9]{64}  tests/' | sha256sum -c -
.venv/bin/python -m pytest -q tests/test_singularity_gauntlet_*.py tests/test_trial_gauntlet*.py tests/test_trial_prep_loopback.py tests/test_singularity_loopback.py
PYTHONPATH=.:src .venv/bin/python scripts/singularity-scale.py
```

### What the live workflow demonstrated

A real loopback server accepted a synthetic charge and two deliveries via
intake receipts. The reviewer tagged source roles, linked a witness and
competing accounts to one event and saved a chapter. A stale edit returned
409. A scripted model selected the actual read-only Case Assistant tool.
Its answer cited the retrieved passage. A later PDF changed the original
digest at CH0001. CH0002–CH0003 arrived. CH0004–CH0005 remained outstanding.
The dossier linked the replaced digest to an answer, proof and chapter.
The handoff reopened the saved question as an imported draft and retained
the separate deliveries, including both occurrences of the repeated path.

An additional handoff rehearsal included five tables for movement, wires,
confirmation, positions and calibration. A fresh installation directory and
a different principal received 12 new original IDs with all 12 digests
unchanged. The changed production, new and outstanding ranges, imported
question, travel conflict and financial return path survived. The review
appendix contained nine selected rows in DOCX, Markdown and CSV. The Word
and Markdown chapter preserved its revision and confrontation locators.

The retained full synthetic binder had 33 graph records including 11
eligible originals, 13 calculations, two clock calibrations, one conditional
travel conflict and one label gap. Independent verification succeeded on
the full ZIP and on five separate ZIPs opened against that same root. Each
opening carried only its requested records and necessary originals. A
separately requested HTTP disclosure had its own fresh root. The selected
archives excluded the private edited question and work-product folders.
An authorized recipient still receives complete selected source bytes.
A reviewer must check the originals themselves for sensitive content.

| Synthetic rehearsal | Root retained from the HTTP response |
| --- | --- |
| Full binder and its five derived selections | `239e437f4a24e7d2eee617adee4f167d7468d19568b82eb146c2949a5147aaa9` |
| Separate HTTP selection | `6614c75511f6a76849fc931cd2f78a8045f511f8ce99df27304fa28b29070df4` |
| Two-window presentation drill | `05146bcd5e465dd9e3b146685b6ec5722125760d2390a36b9deb3294944c2cd9` |

Each export uses new randomness. These values identify only these runs.
Capture the trusted root anew on every independent download. Supply it
separately to a trusted copy of the matching verifier. The rehearsal
used Python 3.12 with `-I -S`. For public selections use `--selective`.

### Presentation and integrity

The separate media drill verified 30 listed files, three originals, a
40-frame clip from 500 to 2,500 ms, a 30-second calculation and an anchored
PDF preview. The service stopped before offline replay. The standalone
verifier and browser WebCrypto each rejected separate one-bit changes to
an exhibit and a calculation receipt. A wrong root kept projection locked.
The extracted console opened a second window over BroadcastChannel, showed
a page, zoomed a crop, paired it with video and cleared the screen. The
projection contained no test note, matter name, input control or opener.
The browser observed zero outgoing requests. Six desktop and mobile views
of the workbench also showed no page errors or horizontal overflow.

An additional offline rehearsal repacked each of eight verified ZIPs, then
flipped one bit in the middle of each of their 102 members in turn. Repacking
recomputed the ZIP checksums. The release verifier rejected all 102 changes,
eight added notes, sixteen unrelated roots and both attempts to open a
private binder record. It produced 40 valid single-record selections from
the two binders. A separate hash implementation reconstructed the roots for
all 71 paths in those selections and 11 paths in the retained openings.
Mutating each of the 96 siblings on each retained path led to 1,056
rejections. This measures these specific modifications and fixtures.

Managed Chromium disallowed direct local-file navigation. The Playwright
drill fulfilled the viewer from the extracted HTML in memory with network
access disabled. Physical display placement, other browsers' file policies,
frame-accurate multi-device playback and an actual courtroom remain
unverified. See [export readiness](../docs/EXPORT_READINESS.md) for replay
instructions, sender checks and the standalone verifier's trust boundary.

### Scale and restart

The timed run used a temporary local PilotStore, test scanner, no learned
retriever and one forced worker exit after 5,000 durable admissions. A
fresh process reread the inputs, verified the prior digest over 5,067
extracted units and resumed. Catalog reopen found 10,000 distinct paths
and 10,137 extracted units. Zero committed units were lost. This exit was
between admissions. The separate concurrency harness also killed a writer
inside a database transaction.

- The corpus digest was
  `ee05b64bd777e26d689ff5abf3f9457422fc84524c1f4c3945085d811e4f7b3e`.
  It included 9,306 text, 524 CSV, 141 email, 24 PDF, three WAV, one TIFF
  and one JPEG original. Two camera tracks used the fixture PCM as WAV.
  Dedicated media tests covered the timestamp splice and 18-second dropout.
- Intake including restart took 45.666 seconds, or 52.899 seconds with
  catalog reopen. Peak RSS of the largest measured process was 192,336 KiB
  (187.8 MiB). This excludes aggregate concurrent memory and disk cache.
- Of the originals, 9,997 were ready and three WAV files were queued.
  No speech service was running. Full transcription, forensic processing
  of every item, a live antivirus engine and model quality were outside
  this storage and search measurement.

| Search via the workbench backend | Named targets | First query | p50 | p95 |
| --- | ---: | ---: | ---: | ---: |
| Exact | 21/21 | 1,930.22 ms | 1,853.06 ms | 2,235.66 ms |
| Hybrid with learned retrieval off | 21/21 | 2,729.27 ms | 102.86 ms | 147.98 ms |

These nearest-rank percentiles include the first query. Each hit had to
contain the planted key and identify the correct source. This is recall on
the stated needles only. The first successful run measured 2,271.27 ms and
2,787.37 ms exact p50 and p95. Two heavily contended repeats hit the
unchanged five-second exact scan deadline and returned no partial result.
Short ASCII tokenization and framing small flat unit records were optimized
before the two measurements reported here. CPU contention remains a limitation.

A final repeat on the workspace filesystem used the same corpus digest.
It recovered all 5,067 prior units, reopened all 10,137 and again returned
21/21 targets on each path. Intake took 106.392 seconds including restart
or 114.256 seconds with catalog reopen. Peak process RSS was 192,260 KiB.
Exact search measured 1,745.45 ms first, 1,682.39 ms p50 and 2,159.61 ms
p95. Hybrid search measured 4,331.99 ms first, 70.91 ms p50 and 91.22 ms
p95. The temporary filesystem and background workloads differed. Treat
these as individual observations, not a throughput guarantee.

### Safety contracts and bounded refinement

| Metric | Initially | After |
| --- | ---: | ---: |
| Workbench lines | 16,798 | 7,628 (−54.59%) |
| Workspace store lines | 9,346 | 3,698 (−60.43%) |
| Raw store fetchall calls | 75 | 0 |
| Largest new application module | — | 1,347 lines |
| Added forbidden imports and new strongly connected components | — | 0 and 0 |
| Added routes and removed routes | — | 12 and 0 |

The downward snapshots checked those sizes. Six earlier import
cycles and 70 earlier import exceptions remain. The four executable
contracts in [IDEAL](../docs/IDEAL.md) exercise authority, transaction
ownership, registered paths and provenance. They include negative controls.
At that checkpoint traversal covered 206 of the 240 installed routes.
Indirect execution and the meaning of a citation still need human review.

The final network inventory retains all 1,291 original entries by kind,
detail and digest. Seventy-two source paths moved with the route handlers.
An intermediate checkpoint had classified local names as hosts. The final
tree removes all 30 extra records and shares archive member constants
between the writer and verifier. A regression test rejects any inventory
exception for the eleven offline workflow modules. The scanner's existing
expected failures for bare host-and-port strings and constructed hostnames
remain. A static inventory alone cannot enforce isolation.

TLC generated 3,788 states, 913 distinct, to depth 12. All 24 named
faults returned exit 12 at the specified invariant. The older proof integrity
and purge controls explored 2,394 and 1,358 distinct states respectively.
Each caught all ten designated faults. The Python harness detected all
32 targeted mutations using assertion failures. Thirteen seeded schedules
produced 221 observations and 208 adjacent transitions. TLC accepted all
208 and rejected a forged trace. The combined observation digest was
`1a7d7a68972930f639f038e2cf7b6b341b86a72f0295f64f01dfb873cec55be5`.
The [model and harness](../formal/exculpata_singularity/README.md)
describe exactly what the trace observes. A finite replay leaves unobserved
schedules, physical erasure and operational security unproved.

### Operating limits

- [Review dossier](../docs/REVIEW_DOSSIER.md) and [trial review](../docs/TRIAL_REVIEW.md)
  require explicit source roles and linked accounts. The charge parser
  accepts structured lines or reviewer links. Shared words rank possible
  challenges. The app cannot infer law, credibility or exhaustive testimony.
- [Original inspection](../docs/ORIGINAL_INSPECTION.md) is bounded.
  Child promotion requires review. Media analysis covers the first audio
  track up to ten minutes. PDF review covers up to twelve pages. An anomaly
  cannot establish manipulation.
- [Movement and finance](../docs/SOLVERS.md) require defensible assumptions.
  The verifier checks the stated inequalities and arithmetic. It cannot
  prove an identity, interpret a tower location as a personal fix, recover
  missing records or exhaust every possible ordering of overlapping events.
- [Handoff](../docs/PORTABLE_HANDOFF.md) is limited to 256 MiB. The encrypted
  archive preserves history. A new installation reconstructs supported
  records and drafts, with fresh authority and fresh review. A late intake
  failure can leave an explicit incomplete copy.

## PR 660 review pass

### Kickoff

- **Goal.** Let counsel tell a new HTTP commitment from a selection opened
  against a retained binder. Inspect ordinary seek-dependent footage. Keep
  uploads, review work and protected writes bounded and independently authorized.
- **Expected files.** The courtroom, inspection, handoff, sweep and review
  services, the verifier and browser scripts, the route contract, focused
  synthetic regressions and corresponding guides.
- **Acceptance.** Reproduce each defect first on
  `1b660160d161c7fa741995a84fe788ff49391f0a`. Exercise real downloads, denied
  access, damaged inputs and concurrent work. Require matching 128-bit paths
  in both verifiers, unchanged frozen hashes, the two gauntlets, formal and
  offline drills and contributor checks. Record any unavailable checks.
- **Scope.** [Draft review](https://github.com/Exculpata/exculpata/pull/660)
  continues the original kickoff above. Maintainer review remains pending.

Fresh blinding gives independent exports different roots. Reusing a seed
would make unchanged empty branches recognizable across snapshots. Keep
independent exports fresh and open retained selections from verified bytes.
A seekable input must preserve decoder isolation and resource limits.
Concurrency changes must preserve admission limits and release leases even
on failure. Test the installed routes so unclassified authority fails CI.

### Review results

The regression baseline for **every failing case below** is
[`1b660160d161c7fa741995a84fe788ff49391f0a`](https://github.com/Exculpata/exculpata/commit/1b660160d161c7fa741995a84fe788ff49391f0a).
Each fix started with a synthetic failure. For the combined baseline
replay, extract that commit, copy in the new review test modules,
`tests/test_authority_contract.py` and `tests/test_exact_search_results.py`.
Set `PYTHONPATH` to the extracted
`src` and check the imported workspace module path. Run the following
with the project interpreter in the extracted root.

```sh
python -m pytest -q tests/test_singularity_review_*.py \
  tests/test_authority_contract.py::test_every_installed_route_has_an_authority_class \
  tests/test_exact_search_results.py::test_foreign_matter_admission_stays_private_after_membership_revocation
```

The baseline produced 106 failures and 22 passing controls. The ledger
groups parameterized cases by test function. The count includes only
failing parameters. The installed route test uses the baseline checker.
The ordinary administrator override already failed upstream. The failing
cases cover an admitted override and a revocation before unpacking.

#### Authority, delivery and transactions

- The installed app has 206 matter routes, 12 additional administrator
  routes, 13 signed-in routes and nine public routes. One matter route
  requires administrator authority too. Diagnostics add one signed-in
  route. The contract checks installed dependencies, guard calls, explicit
  public paths and signed-out challenges. It cannot establish correctness
  for arbitrary Python control flow.
- The child importer checks write authority on both sides of unpacking.
  Shared titles and findings require the displayed revision. Automatic
  titles advance that revision even on a repeated clock tick. Conversation,
  catalog, note, report, activity, media and upload writes reserve the
  SQLite writer before checking the actor. Singleton lookup and insertion
  share a transaction. Lost worker attempts cannot publish transcripts.
  Filesystem intake and the SQLite registry still have separate recovery
  boundaries.
- The app rechecks the admitted identity and matter before headers and
  nonempty sends for ordinary matter admissions and bundle leases.
  Revocation stops further content. A recorded denial is final for that
  response. A loss of authority first detected during delivery produces
  one denial receipt. Completed sends cannot be recalled.
  A transferred response lease lasts through outer delivery and cleanup,
  including a failed header send. The text ledger waits for acknowledged
  headers before opening its reader. The event stream closes on lost access.

#### Disclosures and presentation

- Each HTTP binder or selection creates a fresh blinded root. The
  `X-Exculpata-Root-Kind` header distinguishes `private-binder` from
  `independent-disclosure`. For an earlier root, verify the retained
  private ZIP and use `--select`, then verify the output with
  `--selective` and that same trusted root. See [export readiness](../docs/EXPORT_READINESS.md).
  Offline verification cannot observe subsequent role changes or recall
  copies. Earlier 96-bit archives need their matching verifier.
- Python and WebCrypto take the first 16 SHA-256 bytes in big-endian order.
  This gives a generic birthday bound of about 2⁶⁴ trials. The standalone
  verifier and application copy match byte for byte. The independent
  `python3 -I -S` drill verified both unopened archives. It rejected
  a substituted root, changed sibling and one-bit exhibit and receipt
  changes even when the ZIP checksums were rebuilt.
- Chromium rejected mutations at all 128 sibling positions, altered
  originals and receipts, unsigned fields and substituted roots. Replaying
  a signed projection after blanking and forging a new command both failed.
  The earlier viewer accepted an unsigned extension and a replay. The
  extracted viewer ran in memory without network traffic and kept the
  private sentinel off the projection. Local file permissions and physical
  display placement still require a rehearsal. Formula prefixes after
  format controls, markup and oversized crops have separate controls.

#### Inspection, calculations and trial review

- Seekable tail-index MP4 and MOV fixtures retained the planted 3–21 s
  mute and 22–24 s timestamp gap. Staging uses a private directory and a
  read-only input. Forced demuxing, local protocols, disabled external
  references, resource limits, severity checks and strict output parsing
  remain in force. Packet inspection and sampled frames cannot certify
  every video frame. Additional cases exercise AAC priming, malformed
  clocks, ZIP and MIME truncation, expansion budgets and PDF geometry.
- Duplicate event identities, fractional travel legs, missing confirmation
  fields, carried denominator citations and repeated production labels now
  retain their uncertainty or support. Unresolved or changed load files
  contribute no inferred filename labels. A copied allegation cannot
  supply independent support. The chapter comparisons distinguish repeated
  descriptions from newly observed language. See [solver limits](../docs/SOLVERS.md)
  and [trial review](../docs/TRIAL_REVIEW.md).

#### Handoff, migrations and recovery

- A sweep can fail before authorization or during executor admission
  without losing its recovery path. Each app instance admits one handoff
  per actor and two total after multipart parsing. The raw limit applies
  during upload. Restore reads bounded chunks and authenticates before
  staging plaintext, then authenticates again before parsing. Export,
  verification, cryptography and source intake still consume memory.
- Restore checks paths, compression, identity consistency and live sessions.
  It creates fresh owner-only work with draft review state. The final name
  and success audit commit together. A late failure can leave a separate
  incomplete copy. No automatic purge occurs. See [handoff](../docs/PORTABLE_HANDOFF.md).
- The two copies of 0054–0056 match. A synthetic SQLite database created
  with `ed58961` retained source roles and audit history through upgrade.
  The backup drill checked integrity, foreign keys, freeze guards and
  explicit purge of source organizations, trial review rows and sweep
  checkpoints. Both opt-in PostgreSQL and restic restore drills passed.

#### Verification boundaries

The current trace observes the same revision calculation under its new
shared name. All 13 schedules retained the digest above. TLC checked 221
observations, accepted 208 transitions and rejected the forgery. The
three models detected 24, ten and ten faults respectively. The Python
mutation runner detected all 32. The rolling v1.8.0 distribution changed.
The run used the published TLC artifact with explicit SHA-256
`60f4f0a3d591b159868005c3a00c76859b4cd709a8a7817a414b6e9380f0875f`.
The repository's default pin and all ten frozen files remain unchanged.

### Regression ledger

#### [test_authority_contract.py](../tests/test_authority_contract.py)

`1` failing case on `1b66016`

- `test_every_installed_route_has_an_authority_class`

#### [test_exact_search_results.py](../tests/test_exact_search_results.py)

One failing case on `1b66016`. The earlier check expected HTTP 200 even
after concurrent revocation of the reader. The in-flight request now
returns an empty, non-cacheable HTTP 404.

- `test_foreign_matter_admission_stays_private_after_membership_revocation`

#### [test_singularity_review_authority.py](../tests/test_singularity_review_authority.py)

`11` failing cases on `1b66016`

- `test_member_import_checks_write_access_before_and_after_unpack` (2)
- `test_shared_edit_rejects_stale_and_missing_displayed_revision` (2)
- `test_conversation_rename_rechecks_revocation_at_write`
- `test_conversation_mutations_admit_actor_in_own_write_transaction` (5)
- `test_automatic_title_change_invalidates_an_open_rename_form`

#### [test_singularity_review_delivery.py](../tests/test_singularity_review_delivery.py)

`2` failing cases on `1b66016`

- `test_revocation_after_headers_stops_dossier_bytes`
- `test_failed_header_send_releases_dossier_lease`

#### [test_singularity_review_disclosure.py](../tests/test_singularity_review_disclosure.py)

`16` failing cases on `1b66016`

- `test_independent_http_roots_and_retained_archive_opening`
- `test_export_refuses_midflight_changes`
- `test_opening_uses_128_bit_positions_and_rejects_each_mutated_sibling`
- `test_frame_requires_four_bounded_coordinates`
- `test_binder_rejects_uncommitted_sidecar_metadata` (3)
- `test_unknown_or_duplicate_scope_cannot_widen_a_private_binder` (2)
- `test_control_and_traversal_paths_cannot_be_committed` (2)
- `test_hostile_source_has_no_raw_navigation_around_folder_verification`
- `test_overflowing_movement_proof_leaves_independent_flow_available`
- `test_gap_replay_rejects_unsafe_label_prefix` (3)

#### [test_singularity_review_dossier.py](../tests/test_singularity_review_dossier.py)

`6` failing cases on `1b66016`

- `test_unresolved_load_file_cannot_be_replaced_by_filename` (4)
- `test_malformed_csv_is_a_gap_instead_of_aborting_dossier`
- `test_changed_manifest_contributes_no_labels`

#### [test_singularity_review_handoff.py](../tests/test_singularity_review_handoff.py)

`13` failing cases on `1b66016`

- `test_sweep_before_authorization_stays_resumable`
- `test_failed_executor_admission_does_not_leave_phantom_worker`
- `test_slow_restore_allows_another_owner_but_limits_total_and_same_actor`
- `test_restore_uses_bounded_reads_and_authenticates_before_parse`
- `test_revoked_session_cannot_create_copy_after_verification`
- `test_compressed_package_refused_without_decoding`
- `test_failed_final_rename_records_only_failure_and_isolates_copy`
- `test_inconsistent_record_identities_refused_before_creation` (2)
- `test_handoff_streams_bounded_chunks_to_multipart_instead_of_retaining_request`
- `test_incomplete_copy_cannot_be_purged_mid_admission`
- `test_restore_refuses_reserved_incomplete_name_before_creation`
- `test_success_audit_and_rename_share_one_transaction`

#### [test_singularity_review_ingestion.py](../tests/test_singularity_review_ingestion.py)

`6` failing cases on `1b66016`

- `test_lost_membership_blocks_upload_commit_and_preserves_cleanup` (2)
- `test_queued_item_cannot_be_rebound_or_downgraded_by_late_failure`
- `test_cancelled_session_cannot_be_downgraded_by_late_failure`
- `test_live_revocation_stops_staging_or_publication` (2)

#### [test_singularity_review_media.py](../tests/test_singularity_review_media.py)

`16` failing cases on `1b66016`

- `test_tail_moov_preserves_mute_and_video_gap` (2)
- `test_movie_input_is_read_only_local_and_removed_after_decode` (2)
- `test_decoder_warning_does_not_hide_measured_silence` (2)
- `test_invalid_raster_is_never_passed_to_overlay_ocr`
- `test_invalid_clock_minute_cannot_be_normalized_to_a_comparable_offset`
- `test_partial_member_cannot_be_promoted_as_a_whole_original` (2)
- `test_out_of_page_pdf_box_is_not_published_as_a_locator`
- `test_corrupt_packet_flag_cannot_supply_a_signal_timeline`
- `test_streamable_movie_with_an_external_data_reference_is_rejected`
- `test_discarded_aac_priming_never_shifts_the_reported_dropout`
- `test_mime_expansion_budget_applies_before_decoding_base64`
- `test_incomplete_mime_escape_cannot_disappear_from_an_admitted_original`

#### [test_singularity_review_media_writes.py](../tests/test_singularity_review_media_writes.py)

`8` failing cases on `1b66016`

- `test_media_write_denies_revocation_before_writer_lock` (4)
- `test_media_edit_checks_revision_after_writer_lock` (2)
- `test_import_cannot_publish_after_worker_attempt_ends` (2)

#### [test_singularity_review_solvers.py](../tests/test_singularity_review_solvers.py)

`15` failing cases on `1b66016`

- `test_invalid_duplicate_event_withholds_the_other_observation`
- `test_fractional_legs_do_not_accumulate_whole_second_penalties`
- `test_disclosure_rejects_bounds_outside_portable_integer_range`
- `test_incomplete_confirmation_does_not_resolve_a_conflicting_destination` (2)
- `test_carried_denominator_keeps_the_original_and_split_locators`
- `test_repeated_label_can_confirm_one_digest_and_replace_another`
- `test_production_label_rejects_paths_and_invisible_controls` (4)
- `test_copy_of_charging_original_is_not_independent_discovery_support`
- `test_non_event_assertion_cannot_ground_trial_review`
- `test_unzoned_seconds_do_not_create_a_quantity_change`
- `test_repeated_description_cannot_be_the_first_after_report_exposure`

#### [test_singularity_review_transactions.py](../tests/test_singularity_review_transactions.py)

`11` failing cases on `1b66016`

- `test_revocation_before_write_reservation_stops_member_mutation` (10)
- `test_singleton_lookup_and_insert_have_one_writer`
