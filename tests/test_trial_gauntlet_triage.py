"""Twelve synthetic production, disclosure and clock traps using real matter evidence."""
from __future__ import annotations

from decimal import Decimal
from email.message import EmailMessage
import hashlib
import io

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pypdf import PdfReader, PdfWriter
import pytest

from case_intelligence.case_assistant_tools import MatterToolRuntime, run_calculation
from case_intelligence.discovery_triage import build_discovery_triage_briefing
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests import test_saved_answer_report_support as carriers
from tests.test_saved_answer_report_support import cedar as cedar
from tests.test_visual_evidence_studio import _text_pdf_bytes


class Trial:
    def __init__(self, bench, matter, actor):
        self.matter = matter
        self.mid = matter.matter_id
        self.bench = bench
        self.actor = actor
        self.store = bench.source_store(matter)
        self.backend = WorkbenchToolBackend(bench, actor)
        self.tools = MatterToolRuntime(self.mid, actor, self.backend)

    def add(self, name, data, mime="text/plain"):
        raw = data.encode() if isinstance(data, str) else data
        doc, _ = self.store.store_stream(name, mime, io.BytesIO(raw))
        self.bench.index_document(self.matter, doc.document_id)
        assert doc.state == "ready", doc.message
        return doc

    def link(self, *docs):
        service = self.bench.assertion_service(self.matter)
        witness = service.entities.create(self.mid, self.actor, display_name="Synthetic observer")
        event = None
        for doc in docs:
            unit = next(doc.iter_parsed_units())
            cite = self.backend._unit_citation(self.matter, self.store, doc, 1, unit)
            if event is None:
                event = service.create(
                    self.mid, self.actor, title="Gate arrival", statement="Compare reported arrival.",
                    record_type="event", attributed_to=doc.display_name, support=cite.support_token,
                    roles=[dict(entity_id=witness["entity_id"], expected_revision=1, role="witness")],
                )
            else:
                event = service.attach(
                    self.mid, self.actor, event["assertion_id"], expected_revision=event["revision"],
                    attributed_to=doc.display_name, support=cite.support_token, stance="competing",
                )

    def scan(self, **options):
        briefing = build_discovery_triage_briefing(self.backend, self.mid, **options)
        for proposal in briefing.proposals:
            assert proposal.citations
            for ref in proposal.citations:
                doc, units, index = self.bench._find_support(self.matter, ref["support_token"])
                assert (doc.document_id, doc.version_id) == (ref["document_id"], ref["source_version_id"])
                assert hashlib.sha256(units[index].text.encode()).hexdigest() == ref["excerpt_digest"]
                assert self.bench.support(self.matter, ref["support_token"]).location == ref["location"]
        return briefing


@pytest.fixture
def trial_matter(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(tmp_path / "trial", auth_mode="test", learned_retrieval=False,
                               malware_scan_mode="disabled")
    with TestClient(app):
        bench = app.state.workbench
        bench.workspace.upsert_principal("test", "reviewer", "Synthetic reviewer", "reviewer",
                                        preferred_principal_id="reviewer")
        matter = bench.workspace.create_matter("Synthetic gate review", "", "reviewer")
        yield bench, matter


@pytest.fixture
def trial(trial_matter):
    bench, matter = trial_matter
    return Trial(bench, matter, "reviewer")


def _elapsed(trial, left, right, expected):
    trial.link(left, right)
    leads = trial.scan().proposals
    assert len(leads) == 1
    lead = leads[0]
    receipt = lead.receipt
    assert receipt.operation == "seconds_between" and receipt.unit == "seconds"
    assert len(receipt.inputs) == 2
    refs = [item.source_refs[0] for item in receipt.inputs]
    assert {ref.document_id for ref in refs} == {left.document_id, right.document_id}
    assert [ref.excerpt_digest for ref in refs] == [ref["excerpt_digest"] for ref in lead.citations]
    replay = run_calculation(receipt.operation, inputs=[
        {"value": item.value, "label": item.label} for item in receipt.inputs
    ])
    sign = 1 if refs[0].document_id == left.document_id else -1
    assert Decimal(replay.result) == Decimal(receipt.result) == Decimal(expected) * sign
    return lead


def test_skewed_overlay_against_utc_dispatch(trial):
    dispatch = trial.add("dispatch.txt", "Arrival at north gate. 2026-05-02T16:05:40.125Z")
    overlay = trial.add("overlay.txt", "BWC at south gate. 2026-05-02T16:07:43.625Z (clock 120 seconds fast)")
    lead = _elapsed(trial, dispatch, overlay, "3.5")
    assert "120 seconds fast" in lead.detail
    assert "north gate" in lead.detail and "south gate" in lead.detail


def test_midnight_rollover_local_narrative_and_receipt(trial):
    report = trial.add("report.pdf", _text_pdf_bytes("Arrival 2026-04-01 8:00:00.004 PM -04:00"), "application/pdf")
    receipt = trial.add("receipt.txt", "Register at 2026-04-01T23:59:59.999Z")
    lead = _elapsed(trial, receipt, report, "0.005")
    assert "8:00:00.004 PM -04:00" in lead.detail and "23:59:59.999Z" in lead.detail


def test_equivalent_instants_do_not_impeach(trial):
    report = trial.add("report.txt", "Arrival 2026-03-06 3:30 PM +05:30")
    record = trial.add("receipt.txt", "Arrival 2026-03-06T10:00:00Z")
    trial.link(report, record)
    assert trial.tools.invoke("list_witness_inconsistencies", {})["total"] == 0
    assert trial.scan().inconsistency_count == 0


def test_ambiguous_date_and_missing_timezone_remain_unresolved(trial):
    a = trial.add("receipt.txt", "Register 03/04/2026 7:00 PM")
    b = trial.add("dispatch.txt", "Gate 2026-04-03T19:01:00Z")
    trial.link(a, b)
    leads = trial.scan().proposals
    assert len(leads) == 1 and leads[0].receipt is None
    assert "03/04/2026 7:00 PM" in leads[0].detail and "unresolved" in leads[0].detail.casefold()


def test_emergency_call_police_and_grand_jury(request, monkeypatch):
    # Silent PCM with deterministic synthetic transcript through the real recording workflow.
    monkeypatch.setattr(carriers, "RECOLLECTION", "911 caller saw a red sedan near the gate.")
    client, bench, matter, docs = request.getfixturevalue("cedar")
    trial = Trial(bench, matter, carriers.ACTOR)
    report = trial.add("report.pdf", _text_pdf_bytes("Officer saw a blue sedan near the gate."), "application/pdf")
    testimony = trial.add("grand-jury.txt", "Grand jury account described a red sedan near the gate.")
    trial.link(docs["transcript"], report, testimony)
    leads = trial.scan().proposals
    assert len(leads) == 2
    assert all(["color" in p.detail.casefold() and p.disclosure_note for p in leads])
    assert {ref["document_id"] for p in leads for ref in p.citations} == {
        docs["transcript"].document_id, report.document_id, testimony.document_id,
    }
    assert client.get(f"/matters/{matter.slug}/triage").status_code == 200


def test_visibility_negation_does_not_cross_events(trial):
    left = trial.add("arrival.txt", "I could see the driver.")
    right = trial.add("testimony.txt", "I could not see the driver.")
    trial.add("unrelated.txt", "I could see the driver.")
    trial.link(left, right)
    leads = trial.scan().proposals
    assert len(leads) == 1 and "visibility" in leads[0].detail.casefold()
    assert {ref["document_id"] for ref in leads[0].citations} == {left.document_id, right.document_id}


def test_disclosure_benefit_is_in_attachment_only(trial):
    mail = EmailMessage()
    mail["Subject"] = "Scheduling"
    mail.set_content("Please review the enclosed terms.")
    mail.add_attachment("The witness was promised relocation assistance.", filename="terms.txt")
    mail.set_boundary("SYNTHETIC-TERMS")
    doc = trial.add("review.eml", mail.as_bytes(), "message/rfc822")
    trial.tools.invoke("read_source", {"document_id": doc.document_id, "attachment": "terms.txt"})
    leads = trial.scan().proposals
    assert len(leads) == 1 and "benefit" in leads[0].title.casefold() and leads[0].disclosure_note
    assert "terms.txt" in leads[0].citations[0]["location"]
    assert trial.scan(document_ids=frozenset()).proposals == ()


def test_alternate_person_in_degraded_scan(trial, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "selective")
    page = Image.new("L", (1800, 500), 230)
    ImageDraw.Draw(page).multiline_text((70, 120), "Witness reported an alternate suspect.\nCheck the rear exit log.",
                                        font=ImageFont.load_default(size=64), fill=45, spacing=35)
    out = io.BytesIO()
    page.filter(ImageFilter.GaussianBlur(1)).save(out, format="PDF", resolution=180)
    doc = trial.add("scan.pdf", out.getvalue(), "application/pdf")
    assert "alternate suspect" in next(doc.iter_parsed_units()).text.casefold()
    leads = trial.scan().proposals
    assert len(leads) == 1 and "alternate" in leads[0].title.casefold() and leads[0].disclosure_note


def test_noncontiguous_bates_pages_have_no_loss_or_duplicates(trial):
    trial.add("PROD0010.txt", "First exhibit.")
    trial.add("PROD0013.txt", "Fourth exhibit.")
    expected = {f"PROD{i:04d}" for i in range(10, 142)} - {"PROD0010", "PROD0013"}
    trial.add("routing.txt", "Inspect " + " ".join(f"PROD{i:04d}" for i in range(10, 142)))
    assert trial.tools.invoke("audit_missing_references", {})["missing_reference_count"] == len(expected)
    seen = []
    for offset in range(0, len(expected), 30):
        page = trial.scan(limit=30, offset=offset)
        assert page.missing_reference_count == len(expected)
        seen.extend(p.title.split()[-1] for p in page.proposals)
    assert len(seen) == len(expected) and set(seen) == expected


def test_missing_exhibits_beyond_both_legacy_cutoffs(trial):
    for n in range(43):
        trial.add(f"item-{n:02}.txt", f"Ordinary production sheet {n}.")
    writer = PdfWriter()
    for n in range(6):
        writer.add_page(PdfReader(io.BytesIO(_text_pdf_bytes(f"Ordinary exhibit sheet {n}."))).pages[0])
    writer.add_page(PdfReader(io.BytesIO(_text_pdf_bytes("See BWC, lab report, dashcam and scene photos."))).pages[0])
    out = io.BytesIO()
    writer.write(out)
    doc = trial.add("z-final.pdf", out.getvalue(), "application/pdf")
    leads = trial.scan().proposals
    assert len(leads) == 4
    titles = " ".join(p.title.casefold() for p in leads)
    assert all(word in titles for word in ("body-worn", "lab", "dashcam", "photographs"))
    assert all(p.citations[0]["document_id"] == doc.document_id and "7" in p.citations[0]["location"] for p in leads)


def test_owner_protected_pdf_has_unsearchable_middle_page(trial):
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(_text_pdf_bytes("First inventory sheet."))).pages[0])
    writer.add_blank_page(width=612, height=792)
    writer.add_page(PdfReader(io.BytesIO(_text_pdf_bytes("Third sheet refers to a dashcam."))).pages[0])
    writer.encrypt("", owner_password="synthetic")
    out = io.BytesIO()
    writer.write(out)
    doc = trial.add("protected.pdf", out.getvalue(), "application/pdf")
    assert doc.page_count == 3 and len(doc.parsed_units()) == 2
    scan = trial.scan()
    assert scan.unavailable_count == 1
    assert any("page 2" in p.detail.casefold() and "searchable" in p.detail.casefold() for p in scan.proposals)
    assert any("dashcam" in p.title and "3" in p.citations[0]["location"] for p in scan.proposals)


def test_redacted_table_never_establishes_zero(trial):
    doc = trial.add("schedule.csv", "Party,Amount\nExample,[REDACTED]\nSample,1200\n", "text/csv")
    leads = trial.scan().proposals
    assert len(leads) == 1 and "redact" in leads[0].detail.casefold()
    assert leads[0].citations[0]["document_id"] == doc.document_id and leads[0].receipt is None
