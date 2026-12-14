"""Unitless DAT and image indexes stay independently bound to inventory calculations."""
from copy import deepcopy
import json

import pytest

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.proof_bundle import proof_root, verify_proof_bundle
from case_intelligence.workbench_assistant import _result_to_answer
from case_intelligence.workbench_proof import replay_saved_proof
from tests.omega_crucible_media import stack
from tests.test_discovery_compiler import admit, linked as linked
from tests.test_production_families import dat, HEADER, intake


class _Reader:
    def __init__(self, identifier):
        self.identifier = identifier

    def complete_turn(self, messages, *, tools):
        if messages[-1]["role"] != "tool":
            args = {"load_file_document_id": self.identifier}
            return AssistantTurn(tool_calls=(AssistantModelCall("count", "inspect_production", args),))
        data = json.loads(messages[-1]["content"])
        assert data["bates_gaps"]["computed"]
        text = f"The production has {data['total_sources']} sources."
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": text, "gaps": [], "competing_accounts": [],
            "findings": [{"text": text, "citations": [data["source_refs"][0]],
                          "calculation_ids": [data["calculation"]["receipt_id"]]}],
        }))


def _images(backend, matter):
    parent = admit(backend, matter, "gate.tif", stack(1), media_type="image/tiff")
    child = admit(backend, matter, "cart.tif", stack(2), media_type="image/tiff")
    body = dat([("G010", "G010", "G010", "G011"), ("G011", "G011", "G010", "G011")], HEADER[:4])
    load = admit(backend, matter, "pages.dat", body, media_type="text/plain")
    pages = b"G010,V1,gate.tif,Y,,,1\nG011,V1,cart.tif,Y,,,1\n"
    return parent, child, load, admit(backend, matter, "pages.opt", pages, media_type="text/plain")


@pytest.mark.parametrize("files", [intake, _images])
def test_production_counts_require_the_bound_load_and_index_attachments(linked, files):
    _, backend, matter, _ = linked
    parent, child, load, index = files(backend, matter)
    store = backend.bench.source_store(matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    result = CaseAssistant(_Reader(load.document_id)).investigate("Count this production.", runtime)
    assert result.answerable and result.proof_bundle
    bundle = result.proof_bundle
    receipt, = bundle["receipts"]
    evidence = receipt["production"]
    assert evidence["document_id"] == load.document_id
    family, = evidence["families"]
    assert family["index_document_id"] == index.document_id
    assert [m["document_id"] for m in family["members"]] == [parent.document_id, child.document_id]
    assert not any(span["document_id"] in (load.document_id, index.document_id) for span in bundle["spans"])
    originals = {key: store.source_path(key).read_bytes() for key in store.documents}
    root = bundle["root_sha256"]
    assert verify_proof_bundle(bundle, originals, expected_root=root)
    assert not verify_proof_bundle(bundle, originals)
    for doc in (load, index, parent, child):
        missing = {k: v for k, v in originals.items() if k != doc.document_id}
        assert not verify_proof_bundle(bundle, missing, expected_root=root)
    for key, wrong in (("index_sha256", "0" * 64), ("rows", [100, 101]), ("parent", "G012")):
        broken = deepcopy(bundle)
        broken["receipts"][0]["production"]["families"][0][key] = wrong
        broken["root_sha256"] = proof_root(broken)
        assert not verify_proof_bundle(broken, originals, expected_root=broken["root_sha256"])
    answer = _result_to_answer(backend.bench, result, backend, "")
    assert replay_saved_proof(backend.bench, matter, backend.actor_id, answer.payload) == bundle
