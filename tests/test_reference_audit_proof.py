"""Replayed reference audits use the selected originals, including uncited ones."""
from copy import deepcopy
import io
import json

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.proof_bundle import proof_root, verify_proof_bundle
from case_intelligence.workbench_assistant import WorkbenchToolBackend, _result_to_answer
from tests.test_review_tools import CleanScanner
from tests.test_saved_answer_report_support import ACTOR, cedar  # noqa: F401
from tests.test_visual_evidence_studio import _text_pdf_bytes


class AuditReader:
    def complete_turn(self, messages, *, tools):
        if messages[-1]["role"] != "tool":
            return AssistantTurn(tool_calls=(AssistantModelCall("audit", "audit_missing_references", {"limit": 1}),))
        data = json.loads(messages[-1]["content"])
        assert data["missing_reference_count"] == 4 and data["unavailable_count"] == 1
        assert data["out_of_scope_reference_count"] == 1
        first = data["source_refs"][0]
        text = "The reference audit identified 4 missing Bates labels and 1 unavailable source."
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": text, "gaps": [], "competing_accounts": [],
            "findings": [{"text": text, "citations": [first],
                          "calculation_ids": [data["calculation"]["receipt_id"]]}],
        }))


def test_reference_audit_replays_all_selected_documents_without_exporting_outside_names(cedar):
    client, bench, matter, _ = cedar
    store = bench.source_store(matter)
    store.malware_scanner = CleanScanner()

    def add(name, kind, body):
        doc, _ = store.store_stream(name, kind, io.BytesIO(body), retain_extraction_failure=True)
        bench.index_document(matter, doc.document_id)
        return doc.document_id

    admitted = add("WRK0100.txt", "text/plain", b"Synthetic admitted receipt.")
    outside = add("WRK0150_restricted.txt", "text/plain", b"Restricted marker ART0900.")
    scope = frozenset({
        admitted,
        add("report.txt", "text/plain", b"See WRK-0100, WRK-0150, ART0200 and ART0300."),
        add("list.csv", "text/csv", b"item,reference\n1,ART-0200\n2,ART0400"),
        add("memo.pdf", "application/pdf", _text_pdf_bytes("Supplement refers to ART0500.")),
        add("contact.eml", "message/rfc822", b"Subject: Follow up\r\n\r\nSee art0300.\r\n"),
        add("unavailable.pdf", "application/pdf", b"%PDF-1.4\n%%damaged"),
    })
    backend = WorkbenchToolBackend(bench, ACTOR)
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, backend, allowed_document_ids=scope)
    result = CaseAssistant(AuditReader()).investigate("Audit exhibit references.", runtime)
    assert result.answerable and result.proof_bundle
    bundle = result.proof_bundle
    encoded = json.dumps(bundle)
    assert outside not in encoded and "restricted.txt" not in encoded and "ART0900" not in encoded
    originals = {key: store.source_path(key) for key in scope}
    root = bundle["root_sha256"]
    assert not verify_proof_bundle(bundle, originals)
    assert verify_proof_bundle(bundle, originals, expected_root=root)
    assert verify_proof_bundle(bundle, {key: path.read_bytes() for key, path in originals.items()}, expected_root=root)
    assert not verify_proof_bundle(
        bundle, {key: path for key, path in originals.items() if key != admitted}, expected_root=root
    )
    for forgery in ("count", "outside", "swap", "assignment", "unit", "witness", "omit"):
        edited = deepcopy(bundle)
        receipt = edited["receipts"][0]
        if forgery == "count":
            receipt["inputs"][0]["value"] = "0"
            receipt["result"] = "1"
        elif forgery == "outside":
            receipt["audit"]["outside"].append("ART0200")
            receipt["inputs"][0]["value"] = "3"
            receipt["result"] = "4"
        elif forgery == "swap":
            receipt["inputs"].reverse()
        elif forgery == "assignment":
            receipt["audit"]["bates"][admitted] = "ART0200–ART0500"
        elif forgery == "unit":
            receipt["unit"] = "sources"
        elif forgery == "witness":
            for item in receipt["inputs"]:
                item["spans"] = []
        else:
            del receipt["audit"]
        edited["root_sha256"] = proof_root(edited)
        assert not verify_proof_bundle(edited, originals, expected_root=edited["root_sha256"]), forgery

    answer = _result_to_answer(bench, result, backend, "")
    conversation = bench.workspace.get_conversation(matter.matter_id)
    saved = bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "assistant",
                                           answer.content, payload=answer.payload)
    route = (f"/matters/{matter.slug}/conversations/{conversation.conversation_id}/"
             f"messages/{saved.message_id}/proof")
    assert client.get(route).json() == bundle
    add("ART0200.txt", "text/plain", b"New admission outside the original selection.")
    assert client.get(route).status_code == 409
    assert verify_proof_bundle(bundle, originals, expected_root=root)
