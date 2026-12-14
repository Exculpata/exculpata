"""Source-backed synthetic proposals and selective disclosures for live schedule checks."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.matter_authority import authorize_matter, require_scope
from case_intelligence.portable_proof import disclose_evidence, merkle_evidence, verify_disclosure
from case_intelligence.proof_bundle import verify_proof_bundle
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from case_intelligence.workbench_proof import inventory_for


class _Proposal:
    def __init__(self, key, credit, fault):
        self.key, self.credit, self.fault = key, credit, fault
        self.source = None

    def complete_turn(self, messages, *, tools):
        last = messages[-1]
        if last["role"] != "tool":
            return AssistantTurn(tool_calls=(AssistantModelCall("r", "read_source", {"document_id": self.key}),))
        response = json.loads(last["content"])
        if last["tool_call_id"] == "r":
            page, = response["pages"]
            self.source = dict(page["source_ref"], excerpt_digest=page["excerpt_digest"])
            values = [str(self.credit), "3"]
            inputs = [dict(label="Amount", value=value, source_refs=[self.source]) for value in values]
            return AssistantTurn(tool_calls=(AssistantModelCall("c", "calculate", {
                "operation": "sum", "inputs": inputs}),))
        assert response["result"] == str(self.credit + 3)
        ref = dict(self.source)
        if self.fault == "version":
            ref["source_version_id"] = "expired"
        if self.fault == "location":
            ref["location"] = "Missing locator"
        text = f"Combined entries total {response['result']}."
        if self.fault == "number":
            text = "Combined entries total 983472."
        claim = dict(text=text, citations=[ref], calculation_ids=[response["receipt_id"]])
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": text, "findings": [claim],
            "gaps": [], "competing_accounts": [], "proposals": [],
        }))


def ask(case, document, amount, actor, *, fault=""):
    key = document.document_id
    backend = WorkbenchToolBackend(case.bench, actor)
    runtime = MatterToolRuntime(case.key, actor, backend, allowed_document_ids=frozenset({key}))
    agent = CaseAssistant(_Proposal(key, amount, fault))
    result = agent.investigate("What is the credit plus the fee?", runtime)
    if fault:
        assert not result.answerable and not result.findings and result.omitted_findings
        return None
    assert result.answerable and len(result.findings) == 1 and not result.omitted_findings
    finding, = result.findings
    ref, = finding.citations
    receipt, = finding.calculation_ids
    assert ref.source_version_id == document.version_id and ref.document_id == key
    assert result.receipts[receipt].result == str(amount + 3)
    bundle = result.proof_bundle
    assert bundle and bundle["matter_id"] == case.key and bundle["claims"]
    verify_answer(case, key, bundle, bundle["root_sha256"])
    return bundle


def verify_answer(case, key, bundle, expected_root):
    path = case.store.source_path(key, verify_digest=True)
    inventory = inventory_for(case.store, frozenset({key}))
    assert bundle["coverage"] == {"bound": [key], "partial": [], "unsearched": [], "unreadable": []}
    calculation, = bundle["receipts"]
    assert calculation["operation"] == "sum" and len(calculation["inputs"]) == 2
    assert all(arg["spans"] for arg in calculation["inputs"])
    assert bundle["spans"] and not bundle["ledger"] and not bundle["gaps"]
    assert bundle["inventory"] == inventory
    assert verify_proof_bundle(bundle, {key: path}, expected_root=expected_root, inventory=inventory)
    assert not verify_proof_bundle(bundle, {key: path.read_bytes() + b"!"}, expected_root=expected_root)


@dataclass(frozen=True)
class Disclosure:
    key: str
    root: str
    proof: dict

    def replay(self, case):
        raw = case.store.source_path(self.key, verify_digest=True)
        assert verify_disclosure(self.proof, {self.key: raw}, expected_root=self.root)
        assert not verify_disclosure(self.proof, {self.key: raw.read_bytes() + b"!"}, expected_root=self.root)
        assert not verify_disclosure(self.proof, {self.key: raw}, expected_root="0" * 64)


def selective(case, chosen, actor):
    scope = authorize_matter(case.peer, case.key, actor)
    rows = [dict(kind="original", id=d.document_id, sha256=d.digest, version=d.version_id,
                 path=f"originals/{d.document_id}", media_type=d.media_type) for d in case.store.documents.values()]
    note = case.peer.notebook_item(case.key, actor, case.note.item_id)
    private = dict(id="private-note", kind="private", sha256=sha256(note.body.encode()).hexdigest())
    full = merkle_evidence([*rows, private])
    opened = disclose_evidence(full, [chosen])
    disclosure = Disclosure(chosen, full["root_sha256"], opened)
    require_scope(scope, case.peer, case.key, actor)
    disclosure.replay(case)
    encoded = json.dumps(opened)
    assert opened["records"] == [row for row in rows if row["id"] == chosen]
    assert private["sha256"] not in encoded and private["id"] not in encoded and full["seed"] not in encoded
    assert all(row["id"] not in encoded for row in rows if row["id"] != chosen)
    try:
        disclose_evidence(full, [private["id"]])
    except ValueError:
        return disclosure
    raise AssertionError("The selective opening included private work")
