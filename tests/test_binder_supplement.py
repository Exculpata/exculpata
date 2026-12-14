"""Compare two independently trusted full exports without disclosing private files."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from case_intelligence import portable_proof as portable
from case_intelligence.source_roles import SourceRoleService
from tests.singularity_case import productions
from tests.test_review_tools import CleanScanner
from tests.test_trial_review import get_review, linked as linked

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "verify_exculpata_proof.py"


def _empty():
    return {k: {} for k in ("exhibits", "calculations", "chapters", "gaps")}


@pytest.mark.parametrize("key", ["", "../exhibit", "row\n", "a" * 201, "__proto__", 1, None])
def test_inventory_identifier_is_never_a_path_or_object_hook(key):
    before, after = _empty(), _empty()
    after["chapters"][key] = sha256(b"arrival").hexdigest()
    with pytest.raises(ValueError):
        portable.supplement_receipt(before, after)


@pytest.mark.parametrize("value", ["A" * 64, "0" * 63, "a" * 64 + "\n", 123, [], True])
def test_digest_has_exact_type_and_encoding(value):
    before, after = _empty(), _empty()
    after["calculations"]["sum"] = value
    with pytest.raises(ValueError):
        portable.supplement_receipt(before, after)


def test_supplement_is_ordered_even_for_numeric_looking_keys_and_is_domain_bound():
    before, after = _empty(), _empty()
    for key in ("2", "1", "10", "Z", "z"):
        after["exhibits"][key] = sha256(key.encode()).hexdigest()
    summary = portable.supplement_receipt(before, after)
    assert summary["changes"]["exhibits"]["added"] == ["1", "10", "2", "Z", "z"]
    assert summary["previous_sha256"] != summary["current_sha256"]
    assert not portable.verify_supplement({**summary, "schema": True}, before, after)
    assert not portable.verify_supplement(summary, before, {**after, "exhibits": dict(after["exhibits"], Z="3" * 64)})
    alternate = deepcopy(summary)
    alternate["changes"]["exhibits"]["added"].reverse()
    assert not portable.verify_supplement(alternate, before, after)
    assert portable.verify_supplement(summary, before, after)


def make_pair(linked, folder, monkeypatch):
    """Real admission, reviewer edit and two application binder downloads."""
    client, backend, matter, (_, call, statement, _) = linked
    path = f"/matters/{matter.slug}"
    roots = []

    def export(label):
        response = client.get(path + "/courtroom-binder")
        assert response.status_code == 200
        roots.append(response.headers["X-Exculpata-Root-SHA256"])
        (folder / f"{label}.zip").write_bytes(response.content)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            archive.extractall(folder / label)

    export("earlier")
    chapter, = get_review(client, matter)["chapters"]
    target = f"{path}/trial-review/chapters/{chapter['chapter_id']}"
    edit = dict(expected_revision=chapter["revision"], question="Where did the van stop?", index=0)
    assert client.post(target, data=edit).status_code == 200
    card = client.post(f"{path}/compare/card", data={
        "left_support": call.support_token, "left_digest": call.excerpt_digest,
        "right_support": statement.support_token, "right_digest": statement.excerpt_digest,
        "title": "Arrival accounts", "body": "Check the missing times against dispatch.",
    })
    assert card.status_code == 201 and card.json()["item_id"]
    bench = backend.bench
    store = bench.source_store(matter)
    monkeypatch.setattr(store, "malware_scanner", CleanScanner())
    _, first, second, _ = productions(multimedia=False)
    ids = []
    for name, data in (("positions.csv", first["positions.csv"]), ("movement.csv", second["movement.csv"])):
        doc, _ = store.store_stream(name, "text/csv", io.BytesIO(data))
        bench._ensure_source_organizations(matter, store)
        bench.index_document(matter, doc.document_id)
        SourceRoleService(bench.workspace).update(
            matter.matter_id, backend.actor_id, store.action_token(doc), source_role="discovery_production",
            expected_revision=0, request_id="synthetic-comparison",
        )
        ids.append(doc.document_id)
    export("later")
    return (*roots, chapter["chapter_id"], sorted(ids))


def test_standalone_diff_checks_both_roots_and_exactly_replays_a_real_receipt(linked, tmp_path, monkeypatch):
    old, new, chapter, added = make_pair(linked, tmp_path, monkeypatch)
    previous, current = tmp_path / "earlier.zip", tmp_path / "later.zip"
    receipt = portable.compare_binders(previous, current, previous_root=old, root=new)
    assert receipt["previous_root"] == old and receipt["root"] == new
    assert receipt["changes"]["exhibits"] == dict(added=added, removed=[], changed=[])
    assert receipt["changes"]["calculations"]["added"]
    assert "deck-1-clock" in receipt["changes"]["gaps"]["added"]
    assert receipt["changes"]["chapters"] == dict(added=[], changed=[chapter], removed=[])
    raw = portable.canonical(receipt)
    assert all(value not in raw for value in (b"Private hypothesis", b"Where did the van stop?", b"Observer"))
    report = tmp_path / "receipt.json"

    def run(pair, base, destination):
        return subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), str(pair[1]), "--root", destination,
                               "--previous", str(pair[0]), "--previous-root", base, "--diff", str(report)],
                              capture_output=True, timeout=20).returncode

    assert run((previous, current), old, "0" * 64) != 0 and not report.exists()
    assert run((previous, current), "0" * 64, new) != 0 and not report.exists()
    assert run((previous, current), old, new) == 0 and report.read_bytes() == raw
    folders = tmp_path / "earlier", tmp_path / "later"
    assert run(folders, old, new) == 0
    assert run(folders[::-1], new, old) != 0
    assert run((previous, previous), old, old) != 0
    for altered in (raw + b"\n", raw[:-1], raw.replace(new.encode(), b"a" * 64),
                    raw.replace(added[0].encode(), b"0" * len(added[0]))):
        report.write_bytes(altered)
        assert run(folders, old, new) != 0 and report.read_bytes() == altered
    report.write_bytes(raw)
    manifest = json.loads((folders[0] / "manifest.json").read_bytes())
    target = folders[0] / next(item["path"] for item in manifest["files"] if item["path"].startswith("originals/"))
    target.write_bytes(target.read_bytes() + b"x")
    assert run(folders, old, new) != 0


def test_webcrypto_and_stdlib_agree_on_directed_domain_and_order():
    result = subprocess.run(["node", str(Path(__file__).with_name("binder_supplement.cjs"))],
                            capture_output=True, text=True, check=True, timeout=15)
    values = json.loads(result.stdout)
    old, new = sha256(b"earlier").hexdigest(), sha256(b"later").hexdigest()
    assert portable.verify_supplement(values["receipt"], values["before"], values["after"],
                                      previous_root=old, root=new)


def test_deck_only_receipts_rendering_gaps_and_omissions_are_accountable():
    receipt = {"operation": "seconds_between", "inputs": [{"value": "00:12"}, {"value": "00:22"}],
               "precision": 6, "result": "10"}
    slide = {"clock": {"receipt": receipt, "detail": "Calibration"}, "panels": [{}, {"fallback": "Review original."}]}
    manifest = dict(deck=[slide], files=[], chapters=[], solver_gaps=[], omitted_proof_count=2)
    summary = portable._inventory(manifest, [], {})
    assert summary["calculations"] == {"deck-1-clock": portable._commit(slide["clock"])}
    assert set(summary["gaps"]) == {"answer-omissions", "deck-1-panel-2"}
    receipt["result"] = "-10"
    with pytest.raises(ValueError):
        portable._inventory(manifest, [], {})


@pytest.mark.parametrize("damage", ["count", "evidence", "disagree", "size"])
def test_authenticated_metadata_must_also_be_consistent(damage):
    files = {"jury.html": b"j", "index.html": b"i", "verify_exculpata_proof.py": SCRIPT.read_bytes(),
             "originals/a.txt": b"A"}
    entries = [dict(path=key, bytes=len(raw), sha256=sha256(raw).hexdigest()) for key, raw in files.items()]
    entries[-1].update(document_id="elm", source_version_id="v1", media_type="text/plain")
    evidence = dict(schema="exculpata-courtroom-binder-v4", matter_id="synthetic",
                    files=[e for e in entries if e["path"] != "index.html"], proof_count=0, deck=[])
    if damage == "count":
        evidence["proof_count"] = 1
    if damage == "disagree":
        files["proofs/0001.json"] = portable.canonical({"root_sha256": "f" * 64})
        row = dict(path="proofs/0001.json", bytes=len(files["proofs/0001.json"]),
                   sha256=sha256(files["proofs/0001.json"]).hexdigest(), root_sha256="f" * 64)
        evidence["files"].append(row)
        entries.append(row)
        evidence["proof_count"] = 1
    if damage == "size":
        entries[0]["bytes"] = True
    root = portable._commit(evidence) if damage != "evidence" else "f" * 64
    manifest = dict(evidence, files=entries, evidence_sha256=root)
    proof = portable.merkle_evidence([dict(kind="private", id="binder", sha256=portable.binder_commitment(manifest))])
    files["proof.json"] = raw = portable.canonical(proof)
    entries.append(dict(path="proof.json", bytes=len(raw), sha256=sha256(raw).hexdigest()))
    manifest.update(total_bytes=sum(map(len, files.values())), total_files=len(entries))
    files["manifest.json"] = portable.canonical(manifest)
    with pytest.raises(ValueError):
        portable._verify_members(files, proof["root_sha256"], False)
