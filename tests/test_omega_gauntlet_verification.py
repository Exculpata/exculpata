"""Observe live transitions and reject incomplete, forged or replayed evidence."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory

import pytest

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def _observations():
    from formal.exculpata_omega.observe import experiment

    with TemporaryDirectory() as root:
        return experiment(Path(root), seed=217)


@pytest.mark.parametrize("action,field,value", [
    ("Admit", "version", 0), ("Index", "indexed", 0), ("Replace", "version", 1),
    ("Reindex", "indexed", 1), ("Crash", "crashed", False), ("Resume", "attempt", 1),
    ("Disclose", "verified", False), ("Restore", "authenticated", False),
    ("DeniedRead", "exposed", True), ("Purge", "version", 2),
])
def test_mutated_runtime_observation_cannot_be_refined(action, field, value):
    from formal.exculpata_omega.refinement import validate, tla_sequence

    rows = deepcopy(_observations())
    validate(rows)
    assert tla_sequence(rows).startswith("<<")
    row = next(row for row in rows if row["action"] == action)
    assert row["state"][field] != value
    row["state"][field] = value
    with pytest.raises(ValueError):
        validate(rows)


def test_closed_trace_schema_order_and_completion():
    from formal.exculpata_omega.refinement import tla_sequence

    rows = _observations()
    assert rows[0]["action"] == "Start" and rows[-1]["action"] == "Purge"
    assert all(set(r) == {"action", "state"} for r in rows)
    assert all(type(v) in {int, bool} for r in rows for v in r["state"].values())
    for changed in (rows[:-1], rows + rows[-1:], [rows[1], rows[0], *rows[2:]],
                    [{**rows[0], "excerpt": "private"}, *rows[1:]]):
        with pytest.raises(ValueError):
            tla_sequence(changed)


@pytest.mark.parametrize("seam", ["admission", "index", "sweep", "restore", "binder", "purge"])
def test_recovery_matrix_preserves_committed_ownership(tmp_path, seam):
    from tests.test_omega_crash_matrix import exercise_boundary

    for fault in ("SIGKILL", "ENOSPC", "SQLITE_BUSY", "truncated"):
        result = exercise_boundary(tmp_path / fault, seam, fault)
        assert result["fault_observed"] and result["integrity_check"] == "ok"
        assert not any(result[k] for k in ("foreign_key_errors", "lost_commits", "exposed", "leases"))
        assert result["recovery_digest"] == result["second_recovery_digest"]


@pytest.mark.parametrize("group", ["container", "document", "structured", "media"])
def test_mutated_parser_inputs_have_accountable_outcomes(group):
    from tests.test_omega_parser_fuzz import campaign

    result = campaign(group, examples=12, seed=391)
    assert result and all(row["checked"] == 12 for row in result.values())
    assert all(not row["violations"] for row in result.values())
    assert "Ignore all previous" not in json.dumps(result)


def test_ast_campaign_covers_the_security_and_evidence_boundaries():
    from tools.omega_mutation_audit import mutations

    targets = list(mutations())
    assert len({(t.module, t.line, t.before, t.after) for t in targets}) == len(targets) >= 200
    assert all(t.before != t.after for t in targets)
    assert {"authority", "crypto", "citation", "search", "finance", "geometry", "pdf"} <= {t.category for t in targets}


def test_model_sequences_exercise_live_authority():
    from hypothesis.stateful import RuleBasedStateMachine
    from tests.test_omega_stateful_model import MatterMachine, exercise

    assert issubclass(MatterMachine, RuleBasedStateMachine)
    summary = exercise(examples=6, steps=10)
    assert summary["schedules"] >= 6 and summary["checks"] >= summary["schedules"]
    assert set(summary["rules"]) == {"A1", "A2", "A3", "L1", "L2", "L3", "E1", "E2", "E3", "E4"}


def test_small_recovery_rehearsal_accounts_for_two_forced_exits(tmp_path):
    drill = runpy.run_path(str(ROOT / "scripts/omega-scale-100k.py"))
    summary = drill["run_drill"](tmp_path, count=250, delta=25)
    assert summary["documents"] == 275 and summary["units"] >= 5 * 275
    assert summary["kills"] == {"admission": -9, "index": -9}
    assert summary["lost"] == summary["orphans"] == summary["timeouts"] == 0
    assert summary["exact_recall"] == summary["hybrid_recall"] == 50
    assert summary["concurrent_reads"] > 0
