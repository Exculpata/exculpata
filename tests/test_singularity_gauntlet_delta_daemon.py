"""Supplemental production, bounded work, selective filing and authenticated handoff."""
from __future__ import annotations

from copy import deepcopy
import csv
from io import BytesIO, StringIO
import zipfile

import pytest

from tests.singularity_case import occurrences, productions


def _records():
    _, first, _, friday = productions(multimedia=False)
    return occurrences(1, first), occurrences(3, friday)


def test_same_bates_replacement_retains_both_byte_identities():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    result = compare_productions(before, later)
    change, = result["mutations"]
    assert change["label"] == "CH0001"
    assert change["before"] == before[0] and change["after"] == later[0]
    assert change["before"]["sha256"] != change["after"]["sha256"]


def test_partial_delivery_splits_demand_without_hiding_remainder():
    from case_intelligence.production_delta import compare_productions
    result = compare_productions(*_records())
    assert result["arrived"] == [["CH0002", "CH0003"]]
    assert result["remaining"] == [["CH0004", "CH0005"]]


def test_large_hole_is_compressed_and_unrelated_prefix_never_closes_it():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    before[0]["label"], before[1]["label"] = "P000000001", "P999999999"
    result = compare_productions(before, [dict(later[0], label="Q000000002")])
    assert result["remaining"] == [["P000000002", "P999999998"]]
    assert not result["arrived"]


def test_repeated_identical_bytes_are_confirmation_not_new_support():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    later[0]["sha256"] = before[0]["sha256"]
    result = compare_productions(before, later)
    assert result["confirmations"] == ["CH0001"] and not result["mutations"]


def test_shifted_label_carries_digest_without_asserting_tampering():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    moved = dict(later[1], sha256=before[1]["sha256"])
    result = compare_productions(before, [moved])
    assert result["shifted"] == [{"before": "CH0006", "after": "CH0002", "sha256": moved["sha256"]}]
    assert not result["mutations"]


def test_affected_dependency_closure_is_order_independent_and_exact():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    edges = {"chapter": ["exhibit"], "answer": ["proof"], "exhibit": [before[0]["sha256"]],
             "proof": ["receipt"], "receipt": [before[0]["sha256"]], "independent": [before[1]["sha256"]]}
    saved = deepcopy(edges)
    assert compare_productions(before, later, edges)["stale"] == ["answer", "chapter", "exhibit", "proof", "receipt"]
    assert edges == saved


def test_bad_digest_is_never_accepted_as_a_confirmation():
    from case_intelligence.production_delta import compare_productions
    before, later = _records()
    with pytest.raises(ValueError):
        compare_productions(before, [dict(later[0], sha256="not-a-digest")])


def test_unapproved_rows_never_enter_docx_markdown_or_csv():
    from case_intelligence.production_delta import fact_pack
    before, _ = _records()
    item = dict(section="Chronology", fact="Gate open", locator="CH0001 p. 1",
                sha256=before[0]["sha256"], approved=True)
    bundle = fact_pack([item, dict(item, fact="PRIVATE-DRAFT", approved=False)])
    with zipfile.ZipFile(BytesIO(bundle["docx"])) as doc:
        assert "[Content_Types].xml" in doc.namelist()
        xml = doc.read("word/document.xml")
    for data in (bundle["md"], bundle["csv"], xml):
        assert b"Gate open" in data and b"CH0001 p. 1" in data and item["sha256"].encode() in data
        assert b"PRIVATE-DRAFT" not in data


def test_export_formula_injection_and_missing_locator():
    from case_intelligence.production_delta import fact_pack
    before, _ = _records()
    item = dict(section="Demand", fact="=2+7", locator="CH0001 p. 1",
                sha256=before[0]["sha256"], approved=True)
    rows = list(csv.reader(StringIO(fact_pack([item])["csv"].decode())))
    assert "'=2+7" in rows[1]
    with pytest.raises(ValueError):
        fact_pack([dict(item, locator="")])


def test_interrupted_sweep_resumes_at_first_unfinished_step():
    from case_intelligence.production_delta import run_agenda
    checkpoints, visited = [], []
    def visit(key):
        visited.append(key)
        if len(visited) == 2:
            raise InterruptedError
        return {"lead": key}
    agenda = ["matrix", "movement", "witness"]
    with pytest.raises(InterruptedError):
        run_agenda(agenda, {}, visit, checkpoints.append, budget=3)
    result = run_agenda(agenda, checkpoints[-1], visit, checkpoints.append, budget=2)
    assert visited == ["matrix", "movement", "movement", "witness"]
    assert result["state"] == "complete" and len(result["proposals"]) == 3


def test_sweep_checks_cancellation_and_budget_before_dispatch():
    from case_intelligence.production_delta import run_agenda
    calls, checkpoints = [], []
    def visit(step):
        calls.append(step)
        return {"lead": step}
    agenda = ["charges", "gaps", "reconcile"]
    paused = run_agenda(agenda, {}, visit, checkpoints.append, budget=1)
    assert calls == ["charges"] and paused["state"] == "paused"
    cancelled = run_agenda(agenda, paused, visit, checkpoints.append, budget=2, cancelled=lambda: True)
    assert calls == ["charges"] and cancelled["state"] == "cancelled"
    assert checkpoints[-1] == cancelled


def test_authenticated_handoff_randomizes_and_round_trips_binary_originals():
    from case_intelligence.portable_matter import seal_matter, open_matter
    data = productions(multimedia=False)[1]["CH0001.pdf"]
    phrase = "harbor synthetic long passphrase"
    one, two = seal_matter(data, phrase), seal_matter(data, phrase)
    assert one != two and b"River said" not in one + two
    assert open_matter(one, phrase) == open_matter(two, phrase) == data


@pytest.mark.parametrize("fault", ["truncation", "bitflip", "wrong-key"])
def test_handoff_rejects_damage_before_exposing_plaintext(fault):
    from case_intelligence.portable_matter import seal_matter, open_matter
    phrase = "synthetic handoff sample phrase"
    raw = bytearray(seal_matter(b"unreleased review", phrase))
    if fault == "truncation":
        raw = raw[:-16]
    elif fault == "bitflip":
        raw[len(raw)//2] ^= 1
    else:
        phrase += "x"
    with pytest.raises(ValueError):
        open_matter(bytes(raw), phrase)
