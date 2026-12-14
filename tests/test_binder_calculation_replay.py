"""Python and browser replay must both reject a freshly re-hashed invalid claim."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from case_intelligence.portable_proof import merkle_evidence
from tests.test_singularity_gauntlet_courtroom import _items


def records():
    raw = _items()
    raw += [
        dict(kind="locator", id="loc", source="gate", unit="Row 1", digest="7" * 64, token="a" * 40),
        dict(kind="calculation", id="time", precision=6, operation="seconds_between", result="600",
             inputs=[dict(id="loc", value="2025-11-02T01:55:00-04:00"),
                     dict(id="wire", value="2025-11-02T01:05:00-05:00")]),
        dict(kind="trace", source="gate", currency="USD", id="trace", model="FIFO", remaining="3", spent_traced="2",
             steps=[dict(page=1, row=i, amount=n, traced=flag, balance=bal, remaining=marked)
                    for i, (n, flag, bal, marked) in enumerate([("1", False, "1", "0"),
                         ("5", True, "6", "5"), ("-3", False, "3", "3")], 1)]),
        dict(kind="interest", source="wire", id="hold", exact_lower_percent="100/3", exact_upper_percent="50",
             steps=[dict(page=1, row=1, shares="1", outstanding="3", split="1", issued="0", options="1",
                         convertible="0", unknown_pool="0")]),
        dict(kind="affine", source="gate", id="align", stream="voice", max_ppm=100, offsets=[8, 12],
             anchors=[dict(local_ms=0, master_ms=10, uncertainty_ms=2, support="Row 1")],
             exact_offset_ms=["8", "12"], exact_ppm=["-100", "100"]),
        dict(kind="calibration", source="gate", id="clock", stream="voice", offsets=[9, 11],
             anchors=[dict(local_ms=2000, master_ms=2010, uncertainty_ms=1, support="Row 3")]),
        dict(kind="label_gap", id="gap", first="PL002", last="PL003",
             before=dict(source="gate", label="PL001", basis="filename candidate", load_sha256=""),
             after=dict(source="wire", label="PL004", basis="load file", load_sha256="3"*64)),
        dict(kind="unsat", id="cycle", constraints=[
            dict(left="A", right="B", upper=-2, refs=["gate"]), dict(left="B", right="A", upper=1, refs=["wire"])
        ]),
        dict(kind="frame", id="frame", source="wire", page=1, sha256="a"*64, bbox=["0", "0.1", "1", "1"]),
        dict(kind="clip", id="clip", source="wire", sha256="b"*64, media_type="audio/wav", subtitle="Review",
             start_ms=20, end_ms=400),
    ]
    return sorted(raw, key=lambda row: row["id"])


def test_independent_replay_rejects_bad_bounds_unknown_records_and_extra_fields():
    rows = records()
    merkle_evidence(rows)
    variants = []
    for key, field, replacement in (
        ("loc", "token", "?" * 40), ("gate", "path", "originals/../x"), ("wire", "sha256", "2"*63),
        ("time", "result", "-3000"), ("time", "precision", True), ("trace", "remaining", "4"),
        ("trace", "spent_traced", "3"), ("trace", "model", "BEST"), ("trace", "currency", "Mixed"),
        ("hold", "exact_lower_percent", "33.3333"), ("hold", "exact_upper_percent", "100/2"),
        ("align", "exact_ppm", ["-99", "100"]), ("align", "exact_offset_ms", ["9", "12"]),
        ("align", "offsets", [7, 12]), ("clock", "offsets", [10, 11]), ("gap", "first", "PL003"),
        ("cycle", "constraints", [dict(left="A", right="B", upper=1, refs=["gate"])]),
        ("frame", "bbox", ["0", "0", "1.00000000000000001", "1"]), ("clip", "end_ms", 19),
        ("loss", "result", "100"), ("net", "operation", "unrecognized"), ("net", "result", "2.3e1"),
        ("gate", "kind", "ghost"), ("gate", "extension", "x"),
    ):
        modified = deepcopy(rows)
        next(r for r in modified if r["id"] == key)[field] = replacement
        with pytest.raises(ValueError):
            merkle_evidence(modified)
        variants.append(modified)
    cyclic = deepcopy(rows)
    first = next(r for r in cyclic if r["id"] == "net")
    first.update(operation="negate", inputs=[dict(id="loss", value="-23")])
    with pytest.raises(ValueError):
        merkle_evidence(cyclic)
    variants.append(cyclic)
    control = [rows, *variants]
    result = subprocess.run(["node", str(Path(__file__).with_name("binder_replay.cjs"))],
                            input=json.dumps(control), capture_output=True, text=True, timeout=15, check=True)
    assert json.loads(result.stdout) == [True] + [False] * len(variants)
