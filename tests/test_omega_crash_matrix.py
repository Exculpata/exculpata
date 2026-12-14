"""Crash real writers at six publication points and reopen each state twice."""
from __future__ import annotations

import json
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import pytest

from tests.omega_durability import integrity, recover
from tests.omega_faults import FAULTS, SEAMS


def exercise_boundary(directory: Path, seam: str, fault: str):
    if seam not in SEAMS or fault not in FAULTS or directory.exists() or not __debug__:
        raise ValueError("Choose one fault and a new disposable path")
    start = perf_counter()
    child = subprocess.run(
        [sys.executable, "-m", "tests.omega_durability", str(directory.absolute()), seam, fault],
        capture_output=True, text=True, timeout=90,
    )
    expected_exit = -signal.SIGKILL if fault == "SIGKILL" else 0
    assert child.returncode == expected_exit, (seam, fault, child.returncode, child.stderr[-2200:])
    rows = [json.loads(line) for line in child.stdout.splitlines() if line.startswith("{")]
    expected = ["prepared"] + (["confirmed"] if seam == "purge" else []) + ["injected"]
    if fault != "SIGKILL":
        expected.append("returned")
    assert [row["event"] for row in rows] == expected
    observed = {row["event"]: row for row in rows}
    marker = observed["injected"]
    assert (marker["seam"], marker["fault"]) == (seam, fault)
    assert not observed.get("returned", {}).get("leases")
    initial = integrity(directory / "runtime")
    before = recover(directory, observed, first=True)
    after = recover(directory, observed, first=False)
    assert before == after
    return dict(seam=seam, fault=fault, fault_observed=marker["point"], exit=child.returncode,
                recovery_digest=before, second_recovery_digest=after, integrity_check="ok",
                foreign_key_errors=0, lost_commits=0, exposed=0, leases=0,
                databases_at_interruption=len(initial), seconds=round(perf_counter() - start, 3),
                **{k: marker[k] for k in ("code", "partial_bytes") if k in marker})


@pytest.mark.parametrize("seam", SEAMS)
def test_fault_driver_rejects_existing_path(tmp_path, seam):
    with pytest.raises(ValueError):
        exercise_boundary(tmp_path, seam, "SIGKILL")
    assert not list(tmp_path.iterdir())


if __name__ == "__main__":
    for boundary in SEAMS:
        for failure in FAULTS:
            with TemporaryDirectory() as root:
                result = exercise_boundary(Path(root) / "private", boundary, failure)
                print(json.dumps(result, sort_keys=True), flush=True)
