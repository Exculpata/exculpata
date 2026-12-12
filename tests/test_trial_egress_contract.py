"""The offline trial workflow must not acquire network inventory exceptions."""
from pathlib import Path
import tomllib


ROOT = Path(__file__).resolve().parents[1]
OFFLINE = {
    "scripts/singularity-scale.py",
    "src/case_intelligence/container_evidence.py",
    "src/case_intelligence/courtroom_binder.py",
    "src/case_intelligence/courtroom_disclosure.py",
    "src/case_intelligence/courtroom_integrity.py",
    "src/case_intelligence/dossier_routes.py",
    "src/case_intelligence/forensics_routes.py",
    "src/case_intelligence/portable_proof.py",
    "src/case_intelligence/portable_restore.py",
    "src/case_intelligence/trial_review_routes.py",
    "src/case_intelligence/trial_theory.py",
}


def test_offline_trial_modules_have_no_network_exceptions():
    policy = tomllib.loads((ROOT / "config/egress-allowlist.toml").read_text())
    assert all((ROOT / path).is_file() for path in OFFLINE)
    assert not [entry for entry in policy["source"] if entry["path"] in OFFLINE]
