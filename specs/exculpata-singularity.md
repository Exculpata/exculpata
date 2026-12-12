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
