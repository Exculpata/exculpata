"""Independent source replay against resealed synthetic excerpts and locators."""
from __future__ import annotations

from copy import deepcopy
from email.message import EmailMessage
import hashlib
import io
import json
from pathlib import Path

import pytest

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from case_intelligence.pilot_uploads import DOCUMENT_MEDIA_TYPES, PilotStore
from case_intelligence.proof_bundle import proof_root, verify_proof_bundle
from tests.test_milestone_a_workbench import _docx
from tests.test_review_tools import CleanScanner, _xlsx
from tests.test_saved_answer_report_support import ACTOR, cedar as cedar
from tests.test_trial_gauntlet_proof import _ask
from tests.test_workbench_assistant import _minimal_partial_pdf


def test_resealing_a_fake_pdf_passage_or_location_cannot_recreate_the_original(cedar):
    _, bench, matter, docs = cedar
    doc = docs["pdf"]
    originals = {doc.document_id: bench.source_store(matter).source_path(doc.document_id)}
    proof = _ask(bench, matter, doc, "original").proof_bundle
    assert verify_proof_bundle(proof, originals)
    for edits in ({"location": "Page 42"}, {"unit_number": 42}, {"excerpt": "Invented 18 and 12 psi."},
                  {"bbox": ["0", "0", "1", "1"], "bbox_basis": "pdf"}, {"bbox_basis": "ocr"}):
        changed = deepcopy(proof)
        span = changed["spans"][0]
        span.update(edits)
        span["excerpt_digest"] = hashlib.sha256(span["excerpt"].encode()).hexdigest()
        fields = ["case-intelligence-support-v1", matter.matter_id, doc.document_id, doc.version_id,
                  span["chunk_id"], span["excerpt_digest"]]
        span["support_token"] = hashlib.sha256("\x00".join(fields).encode()).hexdigest()[:40]
        changed["root_sha256"] = proof_root(changed)
        assert not verify_proof_bundle(changed, originals), edits


def _mail():
    mail = EmailMessage()
    mail["Subject"] = "Gate account"
    mail.set_content("Reported bicycle.")
    mail.add_attachment(b"Confirmation logged", maintype="text", subtype="plain", filename="dispatch.txt")
    return mail.as_bytes()


@pytest.mark.parametrize("name,build", [
    ("log.txt", lambda: b"\n" * 20 + b"At gate.\r\nOn foot.\r\n"),
    ("mail.eml", _mail),
    ("report.pdf", _minimal_partial_pdf),
    ("account.docx", lambda: _docx("Noted a red bicycle.")),
    ("amounts.csv", lambda: b"date,amount\n2026-01-02,(250)"),
    ("amounts.tsv", lambda: b"date\tamount\n2026-01-02\t250"),
    ("amounts.xlsx", _xlsx),
])
def test_unanchored_native_replay_preserves_ingestion_units(tmp_path, monkeypatch, name, build):
    from case_intelligence.proof_extraction import iter_native_units, verify_extracted_spans

    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "off")
    store = PilotStore(tmp_path / "synthetic", malware_scanner=CleanScanner())
    raw = build()
    try:
        doc, _ = store.store_stream(name, DOCUMENT_MEDIA_TYPES[Path(name).suffix], io.BytesIO(raw))
        row = dict(document_id=doc.document_id, source_name=name, source_version_id=doc.version_id,
                   media_type=doc.media_type, page_count=doc.page_count, original_sha256=doc.digest,
                   units=doc.page_count if name.endswith('.pdf') else len(doc.parsed_units()))
        assert list(iter_native_units(row, raw)) == [(u.number, u.text) for u in doc.parsed_units()]
        spans = []
        for index, unit in enumerate(doc.parsed_units(), 1):
            location = f"Page {unit.number}"
            if name.endswith(".docx"):
                location = f"Section {unit.number}"
            elif unit.line_start:
                location = unit.location
            spans.append(dict(document_id=doc.document_id, excerpt=unit.text, unit_number=unit.number,
                              line_start=unit.line_start, line_end=unit.line_end, location=location,
                              evidence_kind="document", chunk_id=f"chunk-{index}"))
        if name.endswith(".eml"):
            from case_intelligence.extended_extract import extract_email_attachments
            attachment, = extract_email_attachments(store.source_path(doc.document_id)).attachments
            spans.append(dict(
                document_id=doc.document_id, excerpt="Confirmation logged", unit_number=1, line_start=None,
                line_end=None, evidence_kind="document", chunk_id=f"attachment-{attachment.part_index}-1",
                location=f"Attachment dispatch.txt (part {attachment.part_index}) · Lines 1–1",
            ))
        originals = {doc.document_id: raw}
        assert verify_extracted_spans([row], spans, originals, anchored=False)
        if name.endswith(".txt"):
            with pytest.raises(ValueError, match="population"):
                list(iter_native_units({**row, "page_count": 1}, raw))
            path = store.source_path(doc.document_id)
            link = tmp_path / "linked"
            link.symlink_to(path)
            assert verify_extracted_spans([row], spans, {doc.document_id: path}, anchored=False)
            assert not verify_extracted_spans([row], spans, {doc.document_id: link}, anchored=False)
            assert not verify_extracted_spans([{**row, "original_sha256": "0" * 64}], spans,
                                              {doc.document_id: path}, anchored=False)
        for field, value in (("excerpt", "Invented"), ("location", "Page 72"), ("chunk_id", "chunk-774"),
                             ("line_end", 99), ("unit_number", 109)):
            changed = [*spans[:-1], {**spans[-1], field: value}]
            assert not verify_extracted_spans([row], changed, originals, anchored=False), field
    finally:
        store.close()


class _TranscriptReader:
    def complete_turn(self, messages, *, tools):
        if messages[-1]["role"] != "tool":
            return AssistantTurn(tool_calls=(
                AssistantModelCall("recall", "search_discovery", {"query": "replacement", "mode": "exact"}),
            ))
        hit, = json.loads(messages[-1]["content"])["hits"]
        ref = {key: hit[key] for key in ("document_id", "source_name", "location", "source_version_id")}
        text = "The machine transcript mentions a sensor replacement."
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": text,
            "findings": [{"text": text, "citations": [ref], "calculation_ids": []}],
            "gaps": [], "competing_accounts": [],
        }))


def test_transcript_replay_requires_the_separately_held_root(cedar):
    _, bench, matter, docs = cedar
    doc = docs["transcript"]
    originals = {doc.document_id: bench.source_store(matter).source_path(doc.document_id)}
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, WorkbenchToolBackend(bench, ACTOR))
    proof = CaseAssistant(_TranscriptReader()).investigate("Was replacement mentioned?", runtime).proof_bundle
    assert proof["spans"][0]["evidence_kind"] == "transcript"
    assert not verify_proof_bundle(proof, originals)
    assert verify_proof_bundle(proof, originals, expected_root=proof["root_sha256"])
