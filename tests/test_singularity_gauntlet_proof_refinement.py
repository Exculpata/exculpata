"""Synthetic trace forgeries must fail before being counted as checked executions."""

from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

MODEL = Path(__file__).resolve().parents[1] / "formal/exculpata_singularity"


@lru_cache(maxsize=2)
def _run(seed):
    from formal.exculpata_singularity.chaos import experiment

    with TemporaryDirectory() as folder:
        return experiment(Path(folder), seed=seed)


def test_two_seeded_recovery_schedules_preserve_human_authority():
    from formal.exculpata_singularity.refinement import validate

    prior = sys.getprofile()
    for seed in (59, 70):
        rows = _run(seed)
        validate(rows)
        events = {row["action"]: row["state"] for row in rows}
        assert events["Crash"]["written"] is False
        assert events["Resume"]["attempt"] == 2
        assert events["Edit"]["human"] in (1, 2)
        for event in ("StaleEditor", "LateWorker", "Revoke", "DeniedRead"):
            assert events[event]["human"] == events["Edit"]["human"]
        assert events["Supplement"]["sources"] == 2
        assert rows[-1]["action"] == "Purge" and rows[-1]["state"]["purged"]
        assert sys.getprofile() is prior


@pytest.mark.parametrize(
    ("action", "field", "value"),
    [
        ("Crash", "written", True),
        ("Resume", "attempt", 1),
        ("Edit", "revision", 2),
        ("StaleEditor", "human", 0),
        ("LateWorker", "revision", 0),
        ("Revoke", "member", True),
        ("DeniedRead", "exposed", True),
        ("Supplement", "sources", 1),
        ("Purge", "sources", 2),
    ],
)
def test_one_wrong_observation_invalidates_the_whole_trace(action, field, value):
    from formal.exculpata_singularity.refinement import validate

    rows = deepcopy(_run(59))
    event, = [row for row in rows if row["action"] == action]
    assert event["state"][field] != value
    event["state"][field] = value
    with pytest.raises(ValueError):
        validate(rows)


def test_trace_compiler_rejects_injected_tla_or_untrusted_extra_columns():
    from formal.exculpata_singularity.refinement import tla_sequence

    rows = _run(59)
    encoded = tla_sequence(rows)
    assert encoded.startswith("<<") and encoded.endswith(">>")
    for payload in ({"action": 'Purge">>\nBad == TRUE'}, {"note": "private material"}):
        with pytest.raises(ValueError):
            tla_sequence([{**rows[0], **payload}, *rows[1:]])


def test_eof_and_duplicate_transition_are_not_stuttering_steps():
    from formal.exculpata_singularity.refinement import validate

    rows = _run(59)
    for bad in ([], rows[:-1], [rows[0], *rows], list(reversed(rows))):
        with pytest.raises(ValueError):
            validate(bad)


def test_canonical_runtime_log_omits_evidence_and_refuses_implicit_boolean_casts():
    from formal.exculpata_singularity.refinement import canonical

    rows = _run(70)
    raw = canonical(rows)
    assert json.loads(raw) == rows
    assert raw == json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii")
    assert b"document_id" not in raw and b"actor_id" not in raw and b"human_note" not in raw
    corrupt = deepcopy(rows)
    corrupt[0]["state"]["member"] = 1
    with pytest.raises(ValueError):
        canonical(corrupt)


def test_trace_and_model_runners_refuse_unpinned_tool_before_invocation(tmp_path):
    fake = tmp_path / "tool.jar"
    fake.write_bytes(b"Synthetic substitute")
    for name in ("check.sh", "check_trace_refinement.sh"):
        result = subprocess.run(
            ["sh", str(MODEL / name)],
            env={"PATH": os.environ["PATH"], "TLA2TOOLS_JAR": str(fake)},
            check=False, capture_output=True, text=True, timeout=20,
        )
        assert result.returncode != 0 and "SHA-256" in result.stderr
        assert "TLC2 Version" not in result.stdout
