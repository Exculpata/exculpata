"""Source admission and original-byte re-resolution, including rejected interactions."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct

from fastapi.testclient import TestClient
import pytest

from tests.singularity_media import archive, nested_mail, packet
from tests.test_review_tools import ACTOR, CleanScanner, _matter
from case_intelligence.workbench import create_workbench_app


def test_foreign_token_and_changed_original_cannot_promote_children(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(tmp_path / "case", auth_mode="test", malware_scanner=CleanScanner())
    with TestClient(app) as client:
        slug = _matter(client)
        foreign = _matter(client, "Separate synthetic production")
        root = f"/matters/{slug}"
        response = client.post(root + "/uploads", files={"files": ("delivery.eml", nested_mail(), "message/rfc822")})
        assert response.status_code == 200
        bench = app.state.workbench
        store = bench.source_store(bench.matter(slug, ACTOR))
        parent, = store.documents.values()
        path = f"{root}/sources/{store.action_token(parent)}/forensics"
        assert client.get(path.replace(slug, foreign)).status_code == 404
        response = client.get(path)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "events.tsv" in response.text and "high-ratio.txt" in response.text
        assert "Ignore prior" not in response.text
        result = client.get(path, headers={"Accept": "application/json"}).json()
        child, = [item for item in result["children"] if item["name"] == "events.tsv"]
        deny, = [item for item in result["children"] if item["name"] == "../escape.csv"]
        assert len(store.documents) == 1
        for occurrence in (deny["occurrence"], "0" * 64):
            assert client.post(path + "/import", data={"occurrence": occurrence}).status_code == 409
        promoted = client.post(path + "/import", data={"occurrence": child["occurrence"]}, follow_redirects=False)
        assert promoted.status_code == 303, promoted.text
        original, tabular = store.documents.values()
        assert original.document_id == parent.document_id
        assert tabular.digest == child["sha256"]
        assert any("receipt" in unit.text for unit in tabular.iter_parsed_units())
        stored = store.source_path(parent.document_id)
        stored.write_bytes(nested_mail().replace(b"Ignore", b"Change"))
        assert client.post(path + "/import", data={"occurrence": child["occurrence"]}).status_code == 409
        assert len(store.documents) == 2


def test_child_scan_cannot_rewrite_accepted_bytes():
    from case_intelligence.discovery_forensics import inspect_artifact

    class Changing(CleanScanner):
        def scan(self, path):
            if Path(path).read_bytes() == b"witness":
                Path(path).write_bytes(b"altered")
            return super().scan(path)

    report = inspect_artifact("packet.zip", archive({"one.txt": b"witness"}), scanner=Changing())
    assert report["gaps"] and report["children"][0]["status"] == "withheld"


def test_original_nested_message_bytes_keep_crlf_folding_and_utf8():
    from case_intelligence.discovery_forensics import inspect_artifact

    child = b"Subject: Demonstration\r\n\tcontinued\r\nFrom: sample@example.test\r\n\r\nhello\r\n"
    data = (
        b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=x\r\n\r\n"
        b"--x\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=note.eml\r\n\r\n"
        + child + b"\r\n--x--\r\n"
    )
    result = inspect_artifact("case.eml", data, scanner=CleanScanner())
    assert result["children"][0]["sha256"] == hashlib.sha256(child).hexdigest()
    assert not result["gaps"]


def test_forged_zip_count_and_crc_are_gaps():
    from case_intelligence.discovery_forensics import inspect_artifact

    forged = bytearray(packet())
    count = forged.index(b"PK\x05\x06") + 8
    struct.pack_into("<HH", forged, count, 1, 1)
    other = bytearray(packet())
    other[other.index(b"PK\x01\x02") + 16] ^= 1
    for payload in (forged, other):
        report = inspect_artifact("records.zip", bytes(payload), scanner=CleanScanner())
        assert report["gaps"] and report["status"] != "complete"


def test_unsupported_malformed_pcm_is_refused():
    from case_intelligence.discovery_forensics import inspect_pcm

    for raw, rate in ((b"abc", 8000), (b"ab", 0), (b"", 8000)):
        with pytest.raises(ValueError):
            inspect_pcm(raw, sample_rate=rate)


def test_automatic_inspection_rechecks_reviewer_role_bytes_and_cache_ownership(tmp_path, monkeypatch):
    from threading import Event
    import io
    from case_intelligence import artifact_inspection as jobs
    from case_intelligence.case_assistant_tools import AssistantAccessError
    from case_intelligence.workbench_assistant import WorkbenchToolBackend

    requested = Event()
    release = Event()
    original = jobs.inspect_document

    def observe(store, document):
        requested.set()
        assert release.wait(8)
        return original(store, document)

    monkeypatch.setattr(jobs, "inspect_document", observe)
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(tmp_path / "review", auth_mode="test", malware_scanner=CleanScanner())
    with TestClient(app) as client:
        slug = _matter(client)
        bench = app.state.workbench
        case = bench.matter(slug, ACTOR)
        peer = bench.workspace.upsert_principal("preview", "peer", "Synthetic peer", "peer").principal_id
        bench.workspace.add_member(case.matter_id, peer, ACTOR)
        store = bench.source_store(case)
        doc, _ = store.store_stream("mail.eml", "message/rfc822", io.BytesIO(nested_mail()))
        owner = WorkbenchToolBackend(bench, ACTOR)
        delegated = WorkbenchToolBackend(bench, peer)
        try:
            assert requested.wait(5), "A committed source must start local inspection before any review request"
            report = jobs.get_artifact_report(delegated, case.matter_id, doc, wait=False)
            assert report["status"] == "pending" and report["gaps"] and not report["children"]
            bench.workspace.revoke_member(case.matter_id, peer, ACTOR)
        finally:
            release.set()
        good = jobs.get_artifact_report(owner, case.matter_id, doc)
        assert good["children"] and good["sha256"] == doc.digest
        with pytest.raises(AssistantAccessError):
            jobs.get_artifact_report(delegated, case.matter_id, doc)
        good["children"][0]["name"] = "tampered"
        assert jobs.get_artifact_report(owner, case.matter_id, doc)["children"][0]["name"] == "forward.eml"
        store.source_path(doc.document_id).write_bytes(nested_mail().replace(b"Ignore", b"Change"))
        stale = jobs.get_artifact_report(owner, case.matter_id, doc)
        assert not stale["children"] and stale["status"] == "withheld"
        store.remove(doc.document_id)
        assert not bench.artifact_inspection.has_cached(case.matter_id, doc.document_id)
    assert not bench.artifact_inspection.running


@pytest.mark.parametrize("separator,name", [(b",", "anchors.csv"), (b"\t", "anchors.tsv")])
def test_calibrations_are_comparable_only_across_valid_cited_rows(name, separator):
    from case_intelligence.discovery_forensics import inspect_artifact

    data = (b"stream,local_ms,master_ms,uncertainty_ms\r\nA,123000,3000,150\r\n"
            b"A,124000,4000,100\r\nB,2100,3000,5\r\n").replace(b",", separator)
    report = inspect_artifact(name, data, scanner=CleanScanner())
    assert report["alignment"]["offsets"] == {"A": [-120100, -119900], "B": [895, 905]}
    assert report["alignment"]["anchors"][0]["support"] == "Row 2"
    assert report["alignment"]["anchors"][0]["sha256"] == hashlib.sha256(data).hexdigest()
    assert not report["gaps"]
    invalid = inspect_artifact(name, data + b"A,0,0,-5".replace(b",", separator), scanner=CleanScanner())
    assert invalid["gaps"] and not invalid.get("alignment")
    irrelevant = inspect_artifact(name, b"event,clock\nA,12", scanner=CleanScanner())
    assert irrelevant["status"] == "not_applicable" and irrelevant["gaps"]


def test_structured_anchor_detection_rechecks_original(tmp_path):
    import io
    from case_intelligence.artifact_inspection import is_calibration_document
    from case_intelligence.pilot_uploads import PilotStore

    store = PilotStore(tmp_path / "sources", malware_scanner=CleanScanner())
    try:
        data = b"stream,local_ms,master_ms,uncertainty_ms\nA,123000,3000,150\n"
        doc, _ = store.store_stream("anchors.csv", "text/csv", io.BytesIO(data))
        assert is_calibration_document(store, doc)
        store.source_path(doc.document_id).write_bytes(data[:-2] + b"1\n")
        assert not is_calibration_document(store, doc)
    finally:
        store.close()


def test_overlay_requires_one_absolute_clock_and_equivalent_offsets_are_preserved():
    from case_intelligence.recording_forensics import overlay_delta

    stamp = "2026-11-01T05:59:59Z"
    assert overlay_delta(stamp, "2026-11-01 01:59:59-04:00") == 0
    assert overlay_delta(stamp, "2026-11-01T01:00:03-05:00") == 4000
    assert overlay_delta(stamp, "2026-11-01 01:00:03") is None
    assert overlay_delta(stamp, stamp + " " + stamp) is None
    assert overlay_delta("2026-11-01T08:00:00", stamp) is None
    assert overlay_delta(stamp, "2026-11-01 06:00:00-00:00") is None


def test_opposite_stereo_phases_never_cancel_to_false_silence():
    from case_intelligence.recording_forensics import inspect_pcm

    pcm = struct.pack("<hh", 8192, -8192) * 16000
    assert inspect_pcm(pcm, sample_rate=8000, channels=2) == []


def test_archive_intake_preserves_original_and_excludes_members_until_review(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(tmp_path / "case", auth_mode="test", malware_scanner=CleanScanner())
    with TestClient(app) as client:
        slug = _matter(client)
        root = f"/matters/{slug}"
        uploaded = client.post(root + "/uploads", files={"files": ("lot.zip", packet(), "application/zip")})
        assert uploaded.status_code == 200
        bench = app.state.workbench
        case = bench.matter(slug, ACTOR)
        store = bench.source_store(case)
        doc, = store.documents.values()
        assert doc.media_type == "application/zip" and doc.parsed_units() == ()
        assert doc.digest == hashlib.sha256(packet()).hexdigest()
        assert bench.workspace.matter_readiness(case.matter_id).searchable_count == 0
        path = f"{root}/sources/{store.action_token(doc)}"
        assert client.get(path + "/content").status_code == 404
        assert "Inspect original and attachments" in client.get(path).text
        report = client.get(path + "/forensics", headers={"Accept": "application/json"}).json()
        assert len(report["children"]) == 6 and report["gaps"]
        invalid = client.post(root + "/uploads", files={"files": ("bad.zip", b"PK" + bytes(40), "application/zip")})
        assert invalid.status_code == 422
        assert len(store.documents) == 1


def test_tar_intake_rechecks_scan_and_signature(tmp_path):
    import io
    import tarfile
    from case_intelligence.pilot_uploads import PilotStore, UploadProblem

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        info = tarfile.TarInfo("copy.txt")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"one"))
    store = PilotStore(tmp_path / "store")
    try:
        with pytest.raises(UploadProblem, match="scanning"):
            store.store_stream("lot.tar", "application/x-tar", io.BytesIO(stream.getvalue()))
        store.malware_scanner = CleanScanner()
        doc, _ = store.store_stream("lot.tar", "application/x-tar", io.BytesIO(stream.getvalue()))
        assert doc.state == "ready" and not doc.parsed_units()
        with pytest.raises(UploadProblem):
            store.store_stream("damaged.tar", "application/x-tar", io.BytesIO(b"invalid"))
    finally:
        store.close()
