"""Opt-in synthetic export, isolated CLI and offline WebCrypto comparison."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from tests.test_binder_supplement import make_pair
from tests.test_trial_review import linked as linked


def test_webcrypto_supplement_and_stdlib(linked, tmp_path, monkeypatch):
    old, new, _, _ = make_pair(linked, tmp_path, monkeypatch)
    script = Path(__file__).resolve().parents[1] / "scripts" / "omega-binder-offline-drill.cjs"
    result = subprocess.run(["node", str(script), str(tmp_path / "earlier"), old, str(tmp_path / "later"), new],
                            env={**os.environ, "PYTHON": sys.executable}, capture_output=True,
                            text=True, timeout=240)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    print(json.dumps(data, sort_keys=True))
    expected = [
        "current root", "independent calculation", "saved canonical receipt", "earlier root",
        "same root", "earlier original", "earlier sidecar", "earlier manifest", "earlier verifier",
        "receipt bit", "receipt truncation", "reordered exhibits", "later proof truncation", "recovery",
    ]
    assert data["cases"] == expected
    assert data["passed"] and data["requests"] == 0 and data["agreement"] == len(expected)
    assert data["root"] == new and data["previous_root"] == old
