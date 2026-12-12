"""Additional independent controls for the executable verifier mutation suite."""
from hashlib import sha256

import pytest

from tests.test_singularity_gauntlet_courtroom import _items


def test_locally_correct_receipt_cannot_change_its_parent_value():
    from case_intelligence.proof_bundle import merkle_evidence

    rows = _items()
    # The last operation still balances, but its input is not the upstream result.
    rows[-1]["inputs"][0]["value"] = "24"
    rows[-1]["result"] = "-24"
    with pytest.raises(ValueError):
        merkle_evidence(rows)


def test_private_record_cannot_itself_be_selected():
    from case_intelligence.proof_bundle import disclose_evidence, merkle_evidence

    rows = _items() + [{"kind": "private", "id": "review",
                        "sha256": sha256(b"Synthetic private work").hexdigest()}]
    with pytest.raises(ValueError):
        disclose_evidence(merkle_evidence(rows), ["review"])


def test_ledger_corruption_cannot_hide_in_a_rebalanced_final_amount():
    from case_intelligence.proof_bundle import merkle_evidence

    rows = _items()
    rows[-2]["result"] = "22"
    rows[-1]["inputs"][0]["value"] = "22"
    rows[-1]["result"] = "-22"
    with pytest.raises(ValueError):
        merkle_evidence(rows)


def test_non_integer_seconds_cannot_create_an_apparent_negative_cycle():
    from case_intelligence.proof_bundle import merkle_evidence
    from tests.test_singularity_gauntlet_courtroom import _core

    cycle = _core()
    cycle["constraints"][0]["upper"] = 4.5
    with pytest.raises(ValueError):
        merkle_evidence([*_items(), cycle])


def test_disclosure_rejects_an_uncited_travel_edge():
    from case_intelligence.proof_bundle import merkle_evidence
    from tests.test_singularity_gauntlet_courtroom import _core

    cycle = _core()
    cycle["constraints"][1]["refs"] = []
    with pytest.raises(ValueError):
        merkle_evidence([*_items(), cycle])


def test_all_guard_mutations_still_have_one_source_target_and_one_pytest_oracle():
    import ast
    from formal.exculpata_singularity.mutations import FAULTS, ROOT, source

    assert len({(fault.module, fault.guard, fault.substitute) for fault in FAULTS}) >= 32
    assert len({fault.node for fault in FAULTS}) == len(FAULTS)
    assert {"matter_authority", "review_decision_repository", "portable_proof",
            "movement_solver", "solver_spans", "recording_forensics",
            "document_forensics", "production_delta"} <= {fault.module for fault in FAULTS}
    for fault in FAULTS:
        ast.parse(source(fault))
        path, test = fault.node.split("::")
        tree = ast.parse((ROOT / path).read_text())
        assert [func.name for func in tree.body
                if isinstance(func, ast.FunctionDef) and func.name == test] == [test]


def test_trace_and_model_use_the_same_actions_and_invariants():
    import re
    from formal.exculpata_singularity.mutations import ROOT
    from formal.exculpata_singularity.refinement import ACTIONS

    model = ROOT / "formal/exculpata_singularity"
    text = (model / "Singularity.tla").read_text()
    config = (model / "Singularity.cfg").read_text()
    replay = (model / "TraceReplay.tla").read_text()
    spec_actions = text.split("Actions == {", 1)[1].split("}", 1)[0]
    assert set(re.findall(r'"(\w+)"', spec_actions)) == ACTIONS - {"Start"}
    assert "Step(s, obs[cursor+1].action, obs[cursor+1].state)" in replay
    assert "Step(s,a,s')" in text
    faults = re.findall(r'Mutant [=#] "(\w+)"', text)
    assert len(set(faults)) == len(faults) >= 24
    invariants = set(config.split("INVARIANTS")[1].split())
    assert {f.split("_")[0] for f in faults} == invariants - {"TypeOK"}
    assert 'Mutant = "none"' in config
