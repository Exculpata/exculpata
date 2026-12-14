"""Run one changed guard and one independently passing pytest oracle per interpreter."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "case_intelligence"
PACKAGE = "formal.exculpata_singularity.mutations"
AUTH = "singularity_gauntlet_authority_chaos"
WORKER = "review_worker_authority"
ARTIFACT = "singularity_gauntlet_courtroom"
REPLAY = "singularity_mutation_controls"
SOLVE = "singularity_gauntlet_solvers"
MEDIA = "singularity_gauntlet_multimodal_forensics"
DELTA = "singularity_gauntlet_delta_daemon"


@dataclass(frozen=True)
class Fault:
    module: str
    guard: str
    substitute: str
    suite: str
    test: str

    @property
    def node(self):
        return f"tests/test_{self.suite}.py::test_{self.test}"


def proof(guard, test, suite=ARTIFACT):
    return Fault("portable_proof", "_require(" + guard + ")", "_require(True)", suite, test)


def suppress(module, guard, test):
    return Fault(module, "if " + guard + ":", "if False:", MEDIA, test)


FAULTS = (
    Fault("matter_authority", "workspace.get_matter_by_id(matter_id, actor_id)",
          "workspace.get_matter_by_id(matter_id)", AUTH, "authorization_requires_live_membership_at_issue"),
    Fault("matter_authority", "grant[0]() is not workspace", "False", AUTH,
          "reopen_requires_a_new_capability"),
    Fault("matter_authority", "grant[1:] != (matter_id, actor_id)", "grant[1] != matter_id", AUTH,
          "same_matter_cannot_launder_scope_between_two_current_members"),
    Fault("matter_authority", "grant[1:] != (matter_id, actor_id)", "grant[2] != actor_id", AUTH,
          "same_actor_cannot_reuse_scope_across_two_accessible_matters"),
    Fault("review_decision_repository", "if frozen[\"human_decision\"]:", "if False:", WORKER,
          "duplicate_attempt_cannot_replace_human_review"),
    Fault("review_decision_repository", 'and run["attempts"] == attempt', "", WORKER,
          "restarted_review_rejects_writes_without_the_new_attempt"),
    Fault("review_decision_repository", 'self._membership(run["matter_id"], run["actor_id"])', "pass",
          WORKER, "revocation_blocks_machine_invalidation_and_new_decisions"),
    proof("root == expected_root", "wrong_trust_anchor_locks_even_intact_media"),
    proof("node.hex() == root", "changed_branch_hash_rejected"),
    proof('digest == row["sha256"]', "altered_original_rejects_downstream_opening"),
    proof('_safe(row["path"]).startswith("originals/")', "traversal_cannot_be_committed_as_an_original"),
    proof('set(row) == {"id", "kind", "version", "path", "media_type", "sha256"}',
          "private_extension_cannot_ride_in_an_exhibit"),
    proof('entries[key]["kind"] != "private"', "private_record_cannot_itself_be_selected", REPLAY),
    proof("not any(pending.values())", "circular_receipt_dependency_is_rejected_even_if_numerically_consistent"),
    proof('actual == _number(row["result"])', "ledger_corruption_cannot_hide_in_a_rebalanced_final_amount", REPLAY),
    proof('not extra and source["result"] == item["value"]',
          "locally_correct_receipt_cannot_change_its_parent_value", REPLAY),
    proof("_infeasible(edges)", "zero_weight_cycle_is_not_impossible"),
    proof("not _infeasible(edges[:i] + edges[i + 1:])",
          "nonminimal_negative_cycle_cannot_smuggle_an_unrelated_exhibit"),
    proof('type(edge["upper"]) is int and abs(edge["upper"]) < 2**53',
          "non_integer_seconds_cannot_create_an_apparent_negative_cycle", REPLAY),
    proof('type(edge["refs"]) is list and edge["refs"]', "disclosure_rejects_an_uncited_travel_edge", REPLAY),
    Fault("evidence_clock_values", "if len(valid) != 1:", "if False:", SOLVE,
          "fall_back_fold_without_offset_cannot_supply_conflict"),
    Fault("evidence_clock_values", "if not valid:", "if False:", SOLVE,
          "nonexistent_spring_clock_is_quarantined"),
    Fault("movement_solver", 'if event["channel"] in ("tower", "cell_tower", "cdr"):', "if False:", SOLVE,
          "cell_tower_is_not_a_device_position"),
    Fault("solver_spans", "sha256(text.encode()).hexdigest() != ref.excerpt_digest", "False", SOLVE,
          "changed_text_under_old_digest_rejected"),
    suppress("recording_signal", "kind and elapsed - start >= 1000",
             "camera_mute_has_exact_duration_and_signal_measurements"),
    suppress("recording_packets", "following - expected > max(100, nominal)",
             "camera_video_pts_gap_is_distinct_from_audio_silence"),
    suppress("recording_forensics", "early > late", "conflicting_calibration_is_not_averaged"),
    suppress("recording_forensics", 'not cited and item.get("confirmed") is not True',
             "unconfirmed_uncited_clock_never_becomes_an_anchor"),
    suppress("document_forensics", "dark or blank or solid", "occluded_text_in_pdf_is_a_page_level_review_lead"),
    suppress("document_forensics", "modified < original",
             "visible_text_is_not_occluded_and_metadata_remains_separate"),
    suppress("document_forensics", "earlier and later and earlier > later",
             "reversed_email_hops_are_flagged_in_header_order"),
    Fault("production_delta", 'if item.get("approved") is not True:', "if False:", DELTA,
          "unapproved_rows_never_enter_docx_markdown_or_csv"),
    Fault("production_delta", "right > left + 1", "False", DELTA,
          "partial_delivery_splits_demand_without_hiding_remainder"),
)


def source(fault):
    text = (SRC / (fault.module + ".py")).read_text()
    if text.count(fault.guard) != 1 or fault.guard == fault.substitute:
        raise ValueError(f"Expected a unique live guard in {fault.module}: {fault.guard}")
    return text.replace(fault.guard, fault.substitute)


def run_one(index):
    import pytest

    fault = FAULTS[index]
    target = "case_intelligence." + fault.module
    with TemporaryDirectory() as temporary:
        path = Path(temporary)
        modified = path / (fault.module + ".py")
        modified.write_text(source(fault))
        report = path / "report.xml"

        class OneModule:
            def find_spec(self, fullname, path=None, target_module=None):
                if fullname == target:
                    return importlib.util.spec_from_file_location(fullname, modified)
                return None

        sys.meta_path.insert(0, OneModule())
        code = pytest.main([fault.node, "-q", "--tb=short", "--junitxml=" + str(report)])
        module = sys.modules.get(target)
        if not module or Path(module.__file__) != modified or code != pytest.ExitCode.TESTS_FAILED:
            raise RuntimeError("Mutant not loaded or no failing assertion.")
        case, = ElementTree.parse(report).findall(".//testcase")
        failure, = case.findall("failure")
        message = failure.get("message", "")
        if (case.get("name") != "test_" + fault.test or case.find("error") is not None
                or not any(marker in message for marker in ("assert ", "AssertionError", "DID NOT RAISE"))):
            raise RuntimeError("Expected the named oracle to fail an assertion.")


def invoke(args):
    return subprocess.run(
        [sys.executable, "-B", "-m", *args], cwd=ROOT, timeout=180, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={**os.environ, "PYTEST_ADDOPTS": "", "CASE_INTELLIGENCE_STORAGE_RESERVE_GIB": "0",
             "CASE_INTELLIGENCE_TEST_MODE": "1", "CASE_REVIEW_POSTGRES_TEST_DSN": ""},
    )


def main():
    if len(set(FAULTS)) != len(FAULTS) or len(FAULTS) < 25:
        raise RuntimeError("Mutation inventory incomplete.")
    for fault in FAULTS:
        source(fault)
    with TemporaryDirectory() as temporary:
        report = Path(temporary) / "control.xml"
        controls = invoke(["pytest", "-q", "--tb=short", "--junitxml=" + str(report),
                           *(fault.node for fault in FAULTS)])
        print(controls.stdout, flush=True)
        controls.check_returncode()
        cases = ElementTree.parse(report).findall(".//testcase")
        if len(cases) != len(FAULTS) or any(len(case) for case in cases):
            raise RuntimeError("Missing, failed or skipped unmodified control.")
    failures = []
    with ThreadPoolExecutor(2) as pool:
        checks = [pool.submit(invoke, [PACKAGE, str(i)]) for i in range(len(FAULTS))]
        for fault, check in zip(FAULTS, checks, strict=True):
            result = check.result()
            if result.returncode:
                failures.append(fault)
                print(result.stdout, flush=True)
            print("UNVERIFIED" if result.returncode else "KILLED", fault.module, fault.node, flush=True)
    print(f"{len(FAULTS) - len(failures)}/{len(FAULTS)} mutants detected")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        run_one(int(sys.argv[1]))
