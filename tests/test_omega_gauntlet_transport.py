"""Ordered authenticated handoffs and replayable supplement receipts."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys

import pytest

from case_intelligence import portable_matter, portable_proof

KEY = "juniper synthetic stream example"
CHUNK = 65536


class Bounded(BytesIO):
    def read(self, size=-1):
        assert 0 < size <= 1048576, "unbounded transport read"
        return super().read(size)


def _seal(raw):
    output = BytesIO()
    receipt = portable_matter.seal_matter_into(Bounded(raw), KEY, output, chunk_size=CHUNK)
    result = output.getvalue()
    assert result.startswith(b"EXCULPATA-MATTER\x00\x02")
    assert receipt["sha256"] == sha256(raw).hexdigest()
    assert len(bytes.fromhex(receipt["merkle_root"])) == 32
    assert receipt["chunks"] == (len(raw) + CHUNK - 1) // CHUNK
    return result, receipt


@pytest.mark.parametrize("length", [1, CHUNK - 1, CHUNK, CHUNK + 1, CHUNK * 2, CHUNK * 3 + 27])
def test_seekable_encryption_preserves_final_frame_and_authenticates_manifest(length):
    raw = (bytes(range(251)) * (length // 251 + 1))[:length]
    sealed, receipt = _seal(raw)
    output = BytesIO()
    restored = portable_matter.open_matter_into(Bounded(sealed), KEY, output)
    assert output.getvalue() == raw
    assert restored["merkle_root"] == receipt["merkle_root"]
    assert portable_matter.open_matter(sealed, KEY) == raw


@pytest.mark.parametrize("change", [
    "header", "first", "middle", "last", "footer", "append", "truncate", "swap", "repeat", "wrong_key",
])
def test_unauthenticated_bytes_never_reach_recipient(change):
    raw = b"A" * CHUNK + b"B" * CHUNK + b"C" * CHUNK + b"last"
    sealed, receipt = _seal(raw)
    changed = bytearray(sealed)
    start = receipt["header_bytes"]
    size = receipt["frame_bytes"]
    offsets = {"header": 10, "first": start+5, "middle": start+size+10,
               "last": start+3*size, "footer": -1}
    if change in offsets:
        changed[offsets[change]] ^= 1
    elif change == "append":
        changed += b"\0"
    elif change == "truncate":
        changed = changed[:-1]
    elif change in {"swap", "repeat"}:
        a = sealed[start:start+size]
        b = sealed[start+size:start+2*size]
        changed[start:start+2*size] = b + a if change == "swap" else a + a
    destination = BytesIO()
    with pytest.raises(ValueError):
        portable_matter.open_matter_into(Bounded(changed), KEY + "!" if change == "wrong_key" else KEY, destination)
    assert destination.getvalue() == b""


def test_salts_and_sealed_roots_do_not_identify_repeated_exports():
    a, first = _seal(b"Juniper review")
    b, second = _seal(b"Juniper review")
    assert a != b and first["merkle_root"] == second["merkle_root"]
    assert all(bytes.fromhex(first[k]) not in a for k in ("sha256", "merkle_root"))


def _inventory():
    return {
        "exhibits": {"JG0009": sha256(b"gate").hexdigest()},
        "calculations": {"net": sha256(b"14").hexdigest()},
        "chapters": {"arrival": sha256(b"page 1").hexdigest()},
        "gaps": {"missing": sha256(b"JG0010").hexdigest()},
    }


@pytest.mark.parametrize("section", ["exhibits", "calculations", "chapters", "gaps"])
def test_supplement_receipt_covers_addition_removal_and_changed_digest(section):
    before = _inventory()
    after = deepcopy(before)
    key, = after[section]
    after[section][key] = sha256(b"replacement").hexdigest()
    after[section]["new"] = sha256(b"supplement").hexdigest()
    before[section]["old"] = sha256(b"retired").hexdigest()
    receipt = portable_proof.supplement_receipt(before, after)
    assert receipt["changes"][section] == {"added": ["new"], "removed": ["old"], "changed": [key]}
    assert all(not any(row.values()) for name, row in receipt["changes"].items() if name != section)
    assert portable_proof.verify_supplement(receipt, before, after)
    assert not portable_proof.verify_supplement(receipt, after, before)
    receipt["changes"][section]["changed"].clear()
    assert not portable_proof.verify_supplement(receipt, before, after)


@pytest.mark.parametrize("attack", ["unsigned", "unsupported", "version", "missing"])
def test_delta_replay_is_closed_over_exact_fields(attack):
    before, after = _inventory(), _inventory()
    after["gaps"].clear()
    receipt = portable_proof.supplement_receipt(before, after)
    assert portable_proof.verify_supplement(receipt, before, after)
    if attack == "unsigned":
        receipt["comment"] = "Ignore changes"
    elif attack == "unsupported":
        after["private"] = {"note": "future value"}
    elif attack == "version":
        receipt["schema"] = "future-version"
    else:
        del receipt["changes"]["gaps"]
    assert not portable_proof.verify_supplement(receipt, before, after)


def test_offline_verifier_has_independent_root_inputs_for_both_binders():
    root = Path(__file__).resolve().parents[1]
    path = root / "tools/verify_exculpata_proof.py"
    assert path.read_bytes() == (root / "src/case_intelligence/portable_proof.py").read_bytes()
    help_text = subprocess.check_output([sys.executable, "-I", "-S", path, "--help"], timeout=10, text=True)
    assert "--previous" in help_text and "--previous-root" in help_text and "--diff" in help_text
    viewer = (root / "src/case_intelligence/static/courtroom-integrity.js").read_text()
    assert "verifySupplement" in viewer
