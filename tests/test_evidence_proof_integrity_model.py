"""Keep the formal integrity model runnable and sensitive to each independent fault."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

MODEL = Path(__file__).resolve().parents[1] / "formal/evidence_proof_integrity"


def test_integrity_config_and_runner_cover_each_fault():
    source = (MODEL / "EvidenceProofIntegrity.tla").read_text()
    cfg = (MODEL / "EvidenceProofIntegrity.cfg").read_text()
    runner = (MODEL / "check.sh").read_text()
    assert 'Mutant = "none"' in cfg
    assert set(cfg.split("INVARIANTS")[1].split()) == {"TypeOK", "E1", "E2", "E4", "A1"}
    faults = set(re.findall(r'Mutant = "([^"]+)"', source))
    assert faults == {
        "E1_bytes", "E1_version", "E1_worker", "E2_uncited", "E2_receipt",
        "E4_editor", "E4_worker", "E4_proposal", "A1_projection", "A1_export",
    }
    listed = re.search(r"for mutant in ([^;]+); do", runner)
    assert listed and sorted(listed.group(1).split()) == sorted(faults)
    subprocess.run(["sh", "-n", str(MODEL / "check.sh")], check=True)


def test_integrity_runner_requires_a_verified_jar(tmp_path):
    jar = tmp_path / "fake.jar"
    jar.write_bytes(b"synthetic invalid build")
    result = subprocess.run(
        ["sh", str(MODEL / "check.sh"), "mutants"],
        env={"PATH": os.environ["PATH"], "TLA2TOOLS_JAR": str(jar)},
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert "SHA-256" in result.stderr
