"""Synthetic regressions for Assistant memory, handoff security, KDF, and cross-version binder diffs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import zipfile

from fastapi.testclient import TestClient
import pytest

from case_intelligence import portable_matter, portable_proof, workbench_assistant_investigations as inv
from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.case_assistant_verification import extract_nums
from case_intelligence.portable_restore import export_matter
from case_intelligence.workbench_assistant import _result_to_answer
from tests.test_binder_supplement import make_pair
from tests.test_matter_management import OWNER, _app, _create_matter, _csrf, _headers, _principal_id
from tests.test_matter_memory_projection import _confirmed
from tests.test_portable_restore import packet as packet
from tests.test_trial_review import linked as linked


class _SingleClaimModel:
    def __init__(self, doc_id: str):
        self._doc_id = doc_id

    def complete_turn(self, messages, *, tools):
        if messages[-1]["role"] != "tool":
            return AssistantTurn(tool_calls=(AssistantModelCall("c1", "read_source", {"document_id": self._doc_id}),))
        data = json.loads(messages[-1]["content"])
        page = data["pages"][0]
        cite = {
            "document_id": self._doc_id,
            "source_name": data["source_name"],
            "location": page["location"],
            "source_version_id": page["source_version_id"],
            "excerpt_digest": page["excerpt_digest"],
        }
        return AssistantTurn(content=json.dumps({
            "answerable": True,
            "summary": "A red van arrived.",
            "gaps": [],
            "competing_accounts": [],
            "findings": [{"text": "A red van arrived.", "citations": [cite], "calculation_ids": []}],
        }))


def test_dossier_memory_withholds_stale_assistant_claims_when_original_changes(linked):
    client, backend, matter, (_, call, *_) = linked
    bench = backend.bench
    store = bench.source_store(matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    result = CaseAssistant(_SingleClaimModel(call.document_id)).investigate("What arrived?", runtime)
    assert result.answerable and result.proof_bundle
    answer = _result_to_answer(bench, result, backend, "")
    convo = bench.workspace.get_conversation(matter.matter_id)
    bench.workspace.append_message(
        matter.matter_id, convo.conversation_id, "assistant", answer.content, payload=answer.payload,
    )
    url = f"/matters/{matter.slug}/dossier"
    headers = {"Accept": "application/json"}
    before = client.get(url, params=[("memory", "findings"), ("memory", "gaps")], headers=headers).json()["memory"]
    assert any(item.get("classification") == "machine finding" for item in before["findings"])
    assert not any(gap.get("kind") == "stale_proof" for gap in before["gaps"])

    # Remove the cited original; saved claims must be withheld into gaps and change revision.
    store.remove(call.document_id)
    after = client.get(url, params=[("memory", "findings"), ("memory", "gaps")], headers=headers).json()["memory"]
    assert not any(item.get("classification") == "machine finding" for item in after["findings"])
    assert any(gap.get("kind") == "stale_proof" for gap in after["gaps"])
    assert after["revision"] != before["revision"]


def test_restore_package_rejects_bad_csrf_before_spooling_and_spools_only_in_managed_storage(tmp_path, monkeypatch):
    app = _app(tmp_path)
    bench = app.state.workbench
    spool_dirs: list[Path | None] = []
    real_spool = tempfile.SpooledTemporaryFile

    def track_spool(*args, **kwargs):
        spool_dirs.append(Path(kwargs["dir"]) if kwargs.get("dir") is not None else None)
        return real_spool(*args, **kwargs)

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", track_spool)
    with TestClient(app, base_url="https://synthetic.example.test") as client:
        token = _csrf(client.get("/matters/new", headers=_headers(OWNER)).text)
        slug = _create_matter(client, principal=OWNER, csrf_token=token, name="Handoff source")
        actor = _principal_id(client, OWNER)
        matter = bench.matter(slug, actor)
        phrase = "sycamore lake synthetic handoff"
        payload = export_matter(bench, matter.matter_id, actor, phrase)
        spool_dirs.clear()

        # Missing CSRF must fail with 403 before creating any managed spool file.
        forged = client.post(
            "/matters/restore-package",
            headers=_headers(OWNER),
            data={"name": "Forged copy", "passphrase": phrase},
            files={"package": ("copy.exculpata-matter", payload)},
            follow_redirects=False,
        )
        assert forged.status_code == 403
        assert not any(d is not None for d in spool_dirs)

        # Valid CSRF spools strictly inside managed storage (never /tmp).
        spool_dirs.clear()
        fresh_csrf = _csrf(client.get("/matters/new", headers=_headers(OWNER)).text)
        restored = client.post(
            "/matters/restore-package",
            headers=_headers(OWNER),
            data={"csrf_token": fresh_csrf, "name": "Verified copy", "passphrase": phrase},
            files={"package": ("copy.exculpata-matter", payload)},
            follow_redirects=False,
        )
        assert restored.status_code == 303
        managed = [d for d in spool_dirs if d is not None]
        assert managed and all(d.is_relative_to(bench.storage.root) for d in managed)
        assert not any(p.name.startswith("handoff-upload-") for p in bench.storage.root.iterdir())


def test_argon2id_v2_uses_64mib_cost_and_bounds_unstripped_passphrase(monkeypatch):
    seen = {}
    real_argon2 = portable_matter.Argon2id

    class SpyArgon2:
        def __init__(self, **kwargs):
            seen.update(kwargs)
            self._inner = real_argon2(**kwargs)

        def derive(self, secret):
            return self._inner.derive(secret)

    monkeypatch.setattr(portable_matter, "Argon2id", SpyArgon2)
    sealed = portable_matter.seal_matter(b"synthetic payload", "sycamore lake synthetic handoff")
    assert seen["memory_cost"] == 65536
    assert seen["iterations"] == 12
    assert seen["lanes"] == 4
    assert portable_matter.open_matter(sealed, "sycamore lake synthetic handoff") == b"synthetic payload"

    # Unstripped whitespace padding over 1,024 chars must be rejected before KDF.
    with pytest.raises(ValueError, match="12 to 1,024"):
        portable_matter.seal_matter(b"synthetic payload", " " * 1020 + "valid-phrase")


def test_export_matter_holds_disk_reservation_until_stream_closes(packet):
    bench, source, actor, _, phrase, _ = packet
    stream = export_matter(bench, source.matter_id, actor, phrase, True)
    try:
        assert bench._preservation_reservations
    finally:
        stream.close()
    assert not bench._preservation_reservations


def test_scoped_evidence_graph_fails_closed_without_querying_neighborhood(linked, monkeypatch):
    _, backend, matter, _ = linked
    entity, _, _ = _confirmed(linked)
    monkeypatch.setattr(
        inv.EvidenceGraphService,
        "neighborhood",
        lambda *args, **kwargs: pytest.fail("neighborhood() must not run for out-of-scope entity_id"),
    )
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend, allowed_document_ids=frozenset())
    result = runtime.invoke("get_evidence_graph", {"entity_id": entity["entity_id"]})
    assert result["found"] is False
    assert result["entity_id"] == ""
    assert "total_records" not in result["neighborhood"]
    assert "records_omitted" not in result["neighborhood"]


def test_csv_extract_nums_strips_rendered_ordinals_on_mixed_excerpts():
    mixed = "Sheet summary\nRow 2: 1: Freight | 2: $1,250.50 | 3: ($2,000.00)\nNotes: 99"
    nums = extract_nums(mixed, source_name="ledger.csv")
    assert nums == {"1250.5", "-2000", "99"}


def test_cross_version_offline_binder_diff_accepts_older_verifier_script(linked, tmp_path, monkeypatch):
    _, new_root, chapter, added = make_pair(linked, tmp_path, monkeypatch)
    earlier = tmp_path / "earlier.zip"
    later = tmp_path / "later.zip"

    # Re-seal earlier.zip with a different historical verify_exculpata_proof.py and recomputed root.
    with zipfile.ZipFile(earlier) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    historical_script = files["verify_exculpata_proof.py"] + b"\n# historical version marker\n"
    files["verify_exculpata_proof.py"] = historical_script
    manifest = json.loads(files["manifest.json"])
    for row in manifest["files"]:
        if row["path"] == "verify_exculpata_proof.py":
            row["bytes"] = len(historical_script)
            row["sha256"] = hashlib.sha256(historical_script).hexdigest()
    manifest["total_bytes"] = sum(row["bytes"] for row in manifest["files"])
    proof = json.loads(files["proof.json"])
    records = [r for r in proof["records"] if r["kind"] != "private"]
    evidence = {
        k: v for k, v in manifest.items()
        if k not in ("total_bytes", "total_files", "evidence_sha256")
    }
    evidence["files"] = [
        e for e in manifest["files"]
        if e["path"] not in (portable_proof.INDEX_MEMBER, portable_proof.PROOF_MEMBER)
    ]
    manifest["evidence_sha256"] = hashlib.sha256(portable_proof.canonical(evidence)).hexdigest()
    proof_entry = [row for row in manifest["files"] if row["path"] == "proof.json"][0]
    for _ in range(3):
        commit = portable_proof.binder_commitment(manifest)
        new_proof = portable_proof.merkle_evidence(
            [*records, {"id": "binder", "kind": "private", "sha256": commit}],
        )
        proof_raw = portable_proof.canonical(new_proof)
        proof_entry["bytes"] = len(proof_raw)
        proof_entry["sha256"] = hashlib.sha256(proof_raw).hexdigest()
        manifest["total_bytes"] = sum(row["bytes"] for row in manifest["files"])
    files["proof.json"] = proof_raw
    files["manifest.json"] = portable_proof.canonical(manifest)

    rebuilt = tmp_path / "earlier_v1.zip"
    with zipfile.ZipFile(rebuilt, "w", compression=zipfile.ZIP_STORED) as out:
        for name, data in files.items():
            out.writestr(name, data)

    receipt = portable_proof.compare_binders(
        rebuilt, later, previous_root=new_proof["root_sha256"], root=new_root,
    )
    assert receipt["changes"]["exhibits"]["added"] == added
    assert receipt["changes"]["chapters"]["changed"] == [chapter]
