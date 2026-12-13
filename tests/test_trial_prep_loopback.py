"""Synthetic loopback drill. Only the model turns, transcript and scanner are scripted."""

from __future__ import annotations

from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import time
import zipfile

import httpx
from PIL import Image, ImageChops
import pytest

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn
from case_intelligence.local_tools import resolve_binary
from case_intelligence.workbench import create_workbench_app
from tests.test_identity_membership_audit import _login
from tests.test_matter_media_workflow import ACTOR, ImmediateMediaProcessor
from tests.test_milestone_a_workbench import _answer_and_wait, _create_matter
from tests.test_review_tools import CleanScanner
from tests.test_verify_exculpata import verifier as verifier
from tests.test_visual_evidence_studio import _text_pdf_bytes


REPORT = "Blue bicycle at east gate, reported 2026-04-01T09:01:12Z"
RECORDING = "Red bicycle at east gate, recorded 2026-04-01T09:01:42Z"


class _VideoTranscript(ImmediateMediaProcessor):
    def submit(self, owner, source, media_type, source_sha256):
        assert media_type == "video/mp4"
        assert hashlib.sha256(source.read_bytes()).hexdigest() == source_sha256
        job_id = "job_" + "1" * 32
        view = {
            "id": job_id, "job_id": job_id, "status": "review_ready",
            "stage": {"code": "exporting", "label": "Exporting", "progress": 1.0},
            "source_sha256": source_sha256, "size_bytes": source.stat().st_size,
        }
        with self._lock:
            self.jobs[(owner, job_id)] = view
        return view

    def transcript(self, owner, external_job_id):
        result = super().transcript(owner, external_job_id)
        segment = {**result["segments"][0], "start": 0.5, "end": 2.5,
                   "text": RECORDING, "model_text": RECORDING}
        return {**result, "segments": [segment]}


class _CompareClocks:
    """Drive actual retrieval and calculator tools. Read both clocks from the responses."""

    available = True

    def complete_turn(self, messages, *, tools):
        tool_results = [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
        if not tool_results:
            return AssistantTurn(tool_calls=(AssistantModelCall(
                "accounts", "search_discovery", {"query": "bicycle", "mode": "exact"},
            ),))
        hits = sorted(tool_results[0]["hits"], key=lambda hit: hit["evidence_kind"])
        assert [h["evidence_kind"] for h in hits] == ["document", "transcript"]
        refs = [{k: hit[k] for k in ("document_id", "source_name", "location",
                                     "source_version_id", "excerpt_digest")} for hit in hits]
        if len(tool_results) == 1:
            inputs = []
            for hit, ref in zip(hits, refs, strict=True):
                clock = re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", hit["excerpt"])
                assert clock
                inputs.append({"label": hit["evidence_kind"], "value": clock.group(), "source_refs": [ref]})
            return AssistantTurn(tool_calls=(AssistantModelCall(
                "elapsed", "calculate", {"operation": "seconds_between", "inputs": inputs},
            ),))
        receipt = tool_results[1]
        text = f"The report and machine transcript state east gate times {receipt['result']} seconds apart."
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": text,
            "findings": [{"text": text, "citations": refs, "calculation_ids": [receipt["receipt_id"]]}],
            "gaps": [], "competing_accounts": [],
        }))


def _upload(tmp_path, client, bench, matter):
    video = tmp_path / "synthetic.mp4"
    subprocess.run([
        resolve_binary("ffmpeg"), "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=20:duration=3",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=3",
        "-threads", "1", "-c:v", "libx264", "-c:a", "aac", str(video),
    ], check=True, timeout=30)
    base = f"/matters/{matter.slug}"
    uploads = [
        ("Narrative.pdf", _text_pdf_bytes(REPORT), "application/pdf"),
        ("Camera.mp4", video.read_bytes(), "video/mp4"),
        ("Log.csv", b"category,event\ntransport,Arrival\n", "text/csv"),
    ]
    response = client.post(f"{base}/uploads", files=[("files", row) for row in uploads], follow_redirects=False)
    assert response.status_code == 303, response.text
    store = bench.source_store(matter)
    deadline = time.monotonic() + 30
    continued = False
    while time.monotonic() < deadline:
        docs = {doc.media_type: doc for doc in store.documents.values()}
        camera = docs["video/mp4"]
        if camera.state == "needs_review" and not continued:
            job = bench.workspace.media_job(matter.matter_id, camera.document_id, camera.version_id)
            if job and job.state == "cancelled" and job.preflight.get("inspection_id"):
                # The synthetic MP4 contains silent audio. Exercise the actual review gate.
                response = client.post(f"{base}/sources/{store.action_token(camera)}/recording-check",
                                       data={"action": "continue", "inspection_id": job.preflight["inspection_id"]},
                                       follow_redirects=False)
                assert response.status_code == 303, response.text
                continued = True
        if all(d.state == "ready" for d in docs.values()):
            status = client.get(f"{base}/processing-status").json()
            if status["can_query"] and status["searchable_count"] == len(uploads):
                return docs
        time.sleep(0.05)
    pytest.fail(str([(doc.display_name, doc.state, doc.message) for doc in docs.values()]))


def _compare(client, bench, matter, docs, payload):
    base = f"/matters/{matter.slug}"
    store = bench.source_store(matter)
    report, camera = docs["application/pdf"], docs["video/mp4"]
    left, right = store.action_token(report), store.action_token(camera)
    claim, = payload["claims"]
    assert len(claim["citations"]) == 2
    citations = {ref["document_id"]: ref for ref in claim["citations"]}
    paper, media = citations[report.document_id], citations[camera.document_id]
    image_path = f"{base}/support/{paper['support_token']}/page-image"
    original = client.get(image_path)
    marked = client.get(image_path, params={"focus": "Blue bicycle", "highlight": 1})
    assert original.status_code == marked.status_code == 200
    assert marked.headers["X-Original-SHA256"] == report.digest
    assert marked.headers["X-Citation-Basis"] == "pdf"
    assert marked.headers["X-Excerpt-Digest"] == paper["excerpt_digest"]
    box = tuple(map(float, marked.headers["X-Citation-Bbox"].split(",")))
    plain = Image.open(io.BytesIO(original.content))
    overlay = Image.open(io.BytesIO(marked.content))
    assert plain.format == overlay.format == "PNG"
    changed = ImageChops.difference(plain.convert("RGB"), overlay.convert("RGB")).getbbox()
    assert changed == pytest.approx(tuple(x * s for x, s in zip(box, plain.size * 2, strict=True)), abs=4)
    compare = client.get(f"{base}/compare", params={"left": left, "right": right, "left_q": "Blue bicycle"})
    assert compare.status_code == 200
    for marker in ("<video", "data-clock-receipt", 'data-delta-seconds="30"', 'data-start-ms="500"',
                   "data-segment-start", "data-card-pin", RECORDING):
        assert marker in compare.text, marker
    clip = client.post(f"{base}/sources/{right}/clips", follow_redirects=False, data={
        "title": "East gate recording", "start_ms": 500, "end_ms": 2500,
    })
    assert clip.status_code == 303 and "error=" not in clip.headers["location"]
    card = client.post(f"{base}/compare/card", data={
        "left_support": paper["support_token"], "left_digest": paper["excerpt_digest"],
        "left_focus": "Blue bicycle",
        "right_support": media["support_token"], "right_digest": media["excerpt_digest"],
        "title": "East gate accounts", "body": "Check timing and bicycle color against originals.",
    })
    assert card.status_code == 201 and card.json()["item_id"], card.text
    print(f"HTTP highlighted PNG {plain.size}, box {box}, MP4 at 500 ms, delta 30 s, dual card saved")
    return box


def _offline(directory: Path, response, live_proof, docs, box):
    from case_intelligence.courtroom_integrity import verify_courtroom_binder
    from case_intelligence.proof_bundle import verify_proof_bundle

    manifest_hash = response.headers["X-Courtroom-Manifest-SHA256"]
    root = response.headers["X-Exculpata-Root-SHA256"]
    print(f"Synthetic trusted binder root {root}")
    exported = directory.with_suffix(".zip")
    exported.write_bytes(response.content)
    with zipfile.ZipFile(exported) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert all((directory / name).resolve().is_relative_to(directory) for name in names)
        archive.extractall(directory)
    manifest_raw = (directory / "manifest.json").read_bytes()
    assert hashlib.sha256(manifest_raw).hexdigest() == manifest_hash
    manifest = json.loads(manifest_raw)
    assert manifest["clip_count"] == manifest["proof_count"] == 1
    slide, = [s for s in manifest["deck"] if len(s["panels"]) == 2]
    assert slide["clock"]["receipt"]["result"] == "30"
    paper, media = slide["panels"]
    assert paper["bbox_basis"] == "pdf" and paper["excerpt"] == "Blue bicycle"
    assert tuple(map(float, paper["bbox"])) == pytest.approx(box, abs=0.000001)
    assert media["trimmed"] and (media["start_ms"], media["end_ms"]) == (500, 2500)
    files = manifest["files"]
    assert {item["path"] for item in files} == set(names) - {"manifest.json"}
    originals = {}
    for item in files:
        path = directory / item["path"]
        assert path.stat().st_size == item["bytes"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        if item["path"].startswith("originals/"):
            originals[item["document_id"]] = path
    assert set(originals) == {doc.document_id for doc in docs.values()}
    assert any((directory / "previews").glob("*.png"))
    clip, = (directory / "clips").glob("*.mp4")
    frames = subprocess.check_output([
        resolve_binary("ffprobe"), "-v", "error", "-select_streams", "v:0",
        "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(clip),
    ], timeout=15)
    assert int(frames) == 40
    proof_file, = (directory / "proofs").glob("*.json")
    proof = json.loads(proof_file.read_bytes())
    assert proof == live_proof
    assert proof["coverage"]["unsearched"] == [docs["text/csv"].document_id]
    assert verify_proof_bundle(proof, originals, expected_root=live_proof["root_sha256"])
    assert verify_courtroom_binder(directory, expected_sha256=manifest_hash)
    original = originals[docs["application/pdf"].document_id]
    saved = original.read_bytes()
    try:
        original.write_bytes(b"!" + saved[1:])
        assert not verify_proof_bundle(proof, originals, expected_root=live_proof["root_sha256"])
        assert not verify_courtroom_binder(directory, expected_sha256=manifest_hash)
    finally:
        original.write_bytes(saved)
    print(f"Offline verified {len(files)} files, {len(originals)} originals, 40 frames, "
          f"proof {proof['root_sha256']}, manifest {manifest_hash}. Tampered bytes rejected.")


def test_trial_prep_loopback_and_disconnected_binder(tmp_path, monkeypatch, verifier):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_CASE_ASSISTANT", "1")
    app = create_workbench_app(tmp_path / "runtime", generator=_CompareClocks(),
                               media_processor=_VideoTranscript(), media_poll_seconds=0.02,
                               auth_mode="preview", secure_cookie=False, learned_retrieval=False,
                               background_ingestion=False, malware_scanner=CleanScanner())
    with closing(app.state.workbench) as bench, verifier["serve_loopback"](app, timeout=15) as url:
        with httpx.Client(base_url=url, follow_redirects=True, trust_env=False, timeout=45) as client:
            _, csrf = _login(client, "taylor-morgan", "/matters/new")
            client.headers["X-CSRF-Token"] = csrf
            slug = _create_matter(client, "Synthetic gate review")
            matter = bench.matter(slug, ACTOR)
            docs = _upload(tmp_path, client, bench, matter)
            conversation = bench.workspace.get_conversation(matter.matter_id).conversation_id
            _, page = _answer_and_wait(client, slug, conversation, "How far apart are the reported bicycle times?")
            assert page.status_code == 200 and "30 seconds apart" in page.text
            payload = bench.workspace.messages(matter.matter_id, conversation)[-1].payload
            receipt, = payload["case_assistant"]["receipts"]
            assert receipt["operation"] == "seconds_between" and receipt["result"] == "30"
            box = _compare(client, bench, matter, docs, payload)
            response = client.get(f"/matters/{slug}/courtroom-binder")
            assert response.status_code == 200 and response.headers["Content-Type"] == "application/zip"
    # Both the Uvicorn thread and application workers have stopped. Only extracted bytes are used.
    _offline(tmp_path / "binder", response, payload["case_assistant"]["proof_bundle"], docs, box)
