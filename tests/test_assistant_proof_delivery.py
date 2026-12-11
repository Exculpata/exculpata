"""Read-back, proof projection and changed-original rejection through the authorized application."""
from copy import deepcopy

import pytest

from case_intelligence.proof_bundle import pack_proof, proof_root, unpack_proof, verify_proof_bundle
from case_intelligence.workbench_assistant import WorkbenchToolBackend, _result_to_answer
from tests.test_saved_answer_report_support import ACTOR, cedar as cedar
from tests.test_trial_gauntlet_proof import _Inquiry
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.case_assistant import CaseAssistant


def test_download_rejects_changed_evidence_without_replacing_history(cedar):
    client, bench, matter, docs = cedar
    document = docs["pdf"]
    backend = WorkbenchToolBackend(bench, ACTOR)
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, backend)
    result = CaseAssistant(_Inquiry(document, "chain")).investigate("Compare the two readings", runtime)
    answer = _result_to_answer(bench, result, backend, "")
    conversation = bench.workspace.get_conversation(matter.matter_id)
    saved = bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "assistant",
                                           answer.content, payload=answer.payload)
    route = (f"/matters/{matter.slug}/conversations/{conversation.conversation_id}/"
             f"messages/{saved.message_id}/proof")
    root = result.proof_bundle["root_sha256"]
    response = client.get(route)
    assert response.status_code == 200 and response.json() == result.proof_bundle
    assert root in client.get(f"/matters/{matter.slug}/assistant").text
    assert "no-store" in response.headers["cache-control"]
    assert client.get(route.replace(saved.message_id, "other")).status_code == 404
    source = bench.source_store(matter).source_path(document.document_id)
    assert verify_proof_bundle(response.json(), {document.document_id: source}, expected_root=root)
    source.write_bytes(source.read_bytes().replace(b"18 psi", b"87 psi"))
    assert client.get(route).status_code == 409
    current = client.get(f"/matters/{matter.slug}/assistant")
    assert "Evidence changed" in current.text and "50%" not in current.text and root not in current.text
    assert bench.workspace.messages(matter.matter_id, conversation.conversation_id)[-1] == saved


def test_proof_compaction_is_lossless_and_detects_replacement():
    payload = {"inventory": ["test"] * 6_000}
    payload["root_sha256"] = proof_root(payload)
    packed = pack_proof(payload)
    assert packed["encoding"] == "zlib+base64"
    assert unpack_proof(packed) == payload
    broken = deepcopy(packed)
    broken["root_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        unpack_proof(broken)
    with pytest.raises(ValueError):
        unpack_proof(dict(packed, data=packed["data"][:-8]))


def test_saved_copy_cannot_swap_dependencies_change_arithmetic_or_hide_gaps(cedar):
    from case_intelligence.workbench_proof import replay_saved_proof

    _, bench, matter, docs = cedar
    backend = WorkbenchToolBackend(bench, ACTOR)
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, backend)
    result = CaseAssistant(_Inquiry(docs["pdf"], "chain")).investigate("Compare readings", runtime)
    payload = _result_to_answer(bench, result, backend, "").payload
    assert replay_saved_proof(bench, matter, ACTOR, payload)["gaps"]
    for change in ("gap", "calculation", "token", "result", "expression"):
        edited = deepcopy(payload)
        claim = edited["claims"][0]
        assistant = edited["case_assistant"]
        if change == "gap":
            assistant["gaps"] = []
        elif change == "calculation":
            claim["calculation_ids"] = []
        elif change == "token":
            claim["citations"][0]["support_token"] = "0" * 40
        else:
            assistant["receipts"][-1][change] = "171"
        with pytest.raises(ValueError):
            replay_saved_proof(bench, matter, ACTOR, edited)


def test_only_tools_can_attach_provenance_or_issue_receipts(cedar):
    from dataclasses import asdict

    from case_intelligence.case_assistant import verify_assistant_answer
    from case_intelligence.case_assistant_tools import AssistantToolError

    _, bench, matter, docs = cedar
    backend = WorkbenchToolBackend(bench, ACTOR)
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, backend)
    page = runtime.invoke("read_source", {"document_id": docs["pdf"].document_id})["pages"][0]
    ref = runtime.inspected_refs[0]
    for authority in ("matter_id", "actor_id", "original_sha256", "support_token", "receipt_id", "bbox"):
        foreign = {**asdict(ref), authority: "replacement"}
        result = verify_assistant_answer(
            {"answerable": True, "findings": [{"text": "Two readings.", "citations": [foreign]}]},
            runtime, {(ref.document_id, ref.location, ref.source_version_id): page["text"]}, [],
            turns_used=1, elapsed_ms=1, budget_exhausted=False,
        )
        assert not result.answerable and not result.findings
        with pytest.raises(AssistantToolError):
            runtime.invoke("calculate", {"operation": "sum", "inputs": [
                {"label": "reading", "value": "18", "source_refs": [foreign]},
            ]})
    assert not runtime.receipts
