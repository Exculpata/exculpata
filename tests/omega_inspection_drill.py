"""Reproducible full-volume original inspection on generated exhibits only."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import resource
import subprocess
from tempfile import TemporaryDirectory
import time

from case_intelligence.discovery_forensics import inspect_artifact, inspect_document
from case_intelligence.pilot_uploads import PilotStore
from case_intelligence.upload_contracts import MAX_UPLOAD_CHUNK_BYTES
from tests.omega_crucible_media import document
from tests.test_review_tools import CleanScanner
from tests.test_trial_review import linked as linked


def receipt(result, start, **metrics):
    print(json.dumps(dict(
        synthetic=True, sha256=result["sha256"], status=result["status"], gaps=result["gaps"],
        elapsed_s=round(time.monotonic() - start, 2),
        rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2),
        child_mib=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 2),
        **metrics), sort_keys=True), flush=True)


def pdf():
    text = "Restricted afternoon exhibit number"
    pages = 240
    raw = document([[f"{text} {i}"] for i in range(1, pages + 1)], cover=231)
    start = time.monotonic()
    result = inspect_artifact("transmittal.pdf", raw, scanner=CleanScanner())
    receipt(result, start, coverage=result.get("coverage"),
            leads=[(item["kind"], item.get("page")) for item in result["findings"]])
    assert text not in json.dumps(result)
    assert result["coverage"]["inspected_pages"] == result["coverage"]["compared_pages"] == pages
    assert [row["page"] for row in result["findings"] if row["kind"] == "obscured_text"] == [231]


def generate_recording(path: Path, seconds: int):
    start = seconds - 7
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
        "-f", "lavfi", "-i", f"sine=frequency=350:sample_rate=8000:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=550:sample_rate=8000:duration={seconds}",
        "-f", "lavfi", "-i", f"color=size=96x64:rate=2:duration={seconds}",
        "-filter_complex", f"[1:a]aeval='if(between(t,{start},{start+3}),0,val(0))'[muted]",
        "-map", "0:a", "-map", "[muted]", "-map", "2:v", "-threads", "1",
        "-c:v", "ffv1", "-c:a", "pcm_s16le", "-fflags", "+bitexact",
        "-flags:v", "+bitexact", "-flags:a", "+bitexact", "-f", "matroska", str(path),
    ], check=True, timeout=300)


def admit_recording(store, path):
    item_id = "upload-item-" + "7" * 32
    size = path.stat().st_size
    digest = hashlib.sha256()
    offset = 0
    with path.open("rb") as source:
        while block := source.read(MAX_UPLOAD_CHUNK_BYTES):
            digest.update(block)
            offset = store.append_resumable_chunk(item_id, offset=offset, expected_size=size, chunk=block)
    doc = store.finalize_resumable_upload(item_id, display_name=path.name, relative_path=path.name,
                                          content_type="video/x-matroska", expected_size=size)
    assert doc.digest == digest.hexdigest() and doc.size == size
    return doc


def media(seconds=7200):
    with TemporaryDirectory(prefix="inspection-drill-") as temp:
        path = Path(temp) / "room.mkv"
        generate_recording(path, seconds)
        with closing(PilotStore(Path(temp) / "matter", malware_scan_mode="all",
                                malware_scanner=CleanScanner())) as store:
            start = time.monotonic()
            doc = admit_recording(store, path)
            ready = time.monotonic()
            result = inspect_document(store, doc)
            leads = [(r["kind"], r["track"], r["start_ms"], r["end_ms"]) for r in result["findings"]]
            receipt(result, start, inspection_s=round(time.monotonic() - ready, 2), bytes=doc.size,
                    duration_ms=doc.duration_ms, tracks=result.get("tracks"), leads=leads)
            assert doc.digest == result["sha256"] and result["source_version_id"] == doc.version_id
            assert not result["gaps"] and doc.duration_ms == seconds * 1000
            assert [t["index"] for t in result["tracks"]] == [0, 1, 2]
            assert all(t["inspected_ms"] == seconds * 1000 for t in result["tracks"])
            (kind, track, left, right), = leads
            assert kind == "digital_silence" and track == 1 and result["findings"][0]["video_tracks"] == [2]
            assert abs(left - (seconds - 7) * 1000) <= 10 and abs(right - (seconds - 4) * 1000) <= 10
            assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss < 192 * 1024


def test_two_hour_binder(linked, tmp_path):
    """Run explicitly with pytest on this module after the bounded decoder drill."""
    from case_intelligence.case_assistant import CaseAssistant
    from case_intelligence.case_assistant_tools import MatterToolRuntime
    from case_intelligence.source_roles import SourceRoleService
    from tests.test_compiled_binder import export

    _, backend, matter, _ = linked
    store = backend.bench.source_store(matter)
    store.malware_scanner = CleanScanner()
    path = tmp_path / "room.mkv"
    generate_recording(path, 7200)
    start = time.monotonic()
    doc = admit_recording(store, path)
    backend.bench._ensure_source_organizations(matter, store)
    SourceRoleService(backend.bench.workspace).update(
        matter.matter_id, backend.actor_id, store.action_token(doc), source_role="discovery_production",
        expected_revision=0, request_id="designate-recording",
    )
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend,
                                allowed_document_ids=frozenset([doc.document_id]))
    step = CaseAssistant.review_step(runtime, "inspect_artifact", {"document_id": doc.document_id})
    while step["status"] == "pending" and time.monotonic() - start < 900:
        assert step["gaps"] == ["inspection_pending"]
        step = CaseAssistant.review_step(runtime, "inspect_artifact", {"document_id": doc.document_id})
    assert not step["gaps"] and step["observations"]["tracks"] == 3
    assert step["source_refs"][-1]["sha256"] == doc.digest
    review, proof, originals = export(linked, tmp_path)
    inspected, = [row for row in review["inspections"] if row["document_id"] == doc.document_id]
    assert inspected["findings"] == step["review"]["findings"]
    assert inspected["tracks"] == step["review"]["tracks"]
    assert all(track["inspected_ms"] == 7_200_000 for track in inspected["tracks"])
    silence, = inspected["findings"]
    assert (silence["kind"], silence["track"], silence["start_ms"], silence["end_ms"]) == (
        "digital_silence", 1, 7_193_000, 7_196_000)
    assert hashlib.sha256(originals[doc.document_id]).hexdigest() == doc.digest
    receipt(inspected, start, bytes=doc.size, root=proof["root_sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exhibit", choices=("pdf", "media"))
    args = parser.parse_args()
    if args.exhibit == "pdf":
        pdf()
    else:
        media()
