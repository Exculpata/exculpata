"""Real tool rounds, deliberately tiny context, revocation and tainted input."""
from __future__ import annotations

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import AssistantAccessError, MatterToolRuntime
from case_intelligence.workbench_search import assistant_max_turns
from tests.test_case_assistant import _ScriptedStockModel
from tests.test_case_assistant_tools import _stock_backend


def test_operator_can_budget_forty_turns_even_with_a_local_backend(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "40")
    for server in ("openai", "ollama", "vllm", "anthropic", "gemini"):
        assert assistant_max_turns(SimpleNamespace(schema_server=server)) == 40


class Reconstruct:
    """The final model has forgotten its previous results. It only sees the current request."""

    def __init__(self):
        self.start = _ScriptedStockModel()
        self.turn = 0

    def complete_turn(self, messages, *, tools):
        self.turn += 1
        if self.turn <= 4:
            return self.start.complete_turn(messages, tools=tools)
        if self.turn < 40:
            return AssistantTurn(tool_calls=(AssistantModelCall(f"later-{self.turn}", "list_sources",
                                                                dict(limit=3, offset=self.turn * 3)),))
        last = json.loads(messages[-1]["content"])
        state = last["working_state"]
        assert state["coverage"]["unavailable"] == 1 and state["gaps"]
        assert len(state["coverage"]["checks"]) == 44
        assert all("excerpt" not in ref for ref in state["inspected"])
        assert not any(t.get("role") == "system" and "stock-" in str(t["content"]) for t in messages)
        pct = state["verified_receipts"]["calc-2"]["result"]
        refs = [ref for ref in state["inspected"] if ref["document_id"].startswith("stock-")]
        receipt_refs = state["verified_receipts"]["calc-2"]["source_indices"]
        citations = [{k: refs[index][k] for k in ("document_id", "source_name", "source_version_id", "location")}
                     for index in receipt_refs]
        return AssistantTurn(content=json.dumps(dict(answerable=True, findings=[
            dict(text=f"Combined holdings reached {pct}%.", citations=citations, calculation_ids=["calc-1", "calc-2"])
        ], gaps=[], working_state={"verified_receipts": {"forged": "999"}})))


def test_model_can_recover_digests_and_verified_arithmetic_from_compacted_context():
    runtime = MatterToolRuntime("matter-stock", "defender-1", _stock_backend(), max_calls=60)
    result = CaseAssistant(Reconstruct(), compaction_char_budget=4000).investigate("Check the buyback", runtime)
    assert result.answerable and result.turns_used == 40 and not result.omitted_findings
    state = result.working_state
    assert set(state["verified_receipts"]) == {"calc-1", "calc-2"}
    assert "forged" not in json.dumps(state)
    for ref in state["inspected"]:
        key = tuple(ref[k] for k in ("document_id", "location", "source_version_id"))
        assert ref["view_sha256"] == sha256(result.inspected_texts[key].encode()).hexdigest()
    assert len({check["step"] for check in state["coverage"]["checks"]}) == 44


@pytest.mark.parametrize("stage", ["before_model", "after_model", "before_followup", "format_repair"])
def test_revocation_never_replays_a_working_state_to_the_next_provider_call(stage):
    backend = _stock_backend()
    runtime = MatterToolRuntime("matter-stock", "defender-1", backend)
    calls = []
    if stage == "before_model":
        backend.authorized.clear()

    class Client:
        def complete_turn(self, messages, *, tools):
            calls.append(messages)
            if stage in {"after_model", "format_repair"}:
                backend.authorized.clear()
                if stage == "format_repair":
                    return AssistantTurn(content="malformed")
            if stage == "before_followup" and len(calls) == 1:
                return AssistantTurn(tool_calls=(AssistantModelCall("one", "list_sources", {"limit": 2}),))
            return AssistantTurn(content='{"answerable":false,"gaps":[]}')

    def progress(_, label):
        if stage == "before_followup" and "step 2" in label:
            backend.authorized.clear()

    with pytest.raises(AssistantAccessError):
        CaseAssistant(Client()).investigate("Check", runtime, stage_callback=progress)
    assert len(calls) == (0 if stage == "before_model" else 1)


def test_ungrounded_calculation_never_enters_a_compacted_receipt():
    class Inputs:
        count = 0

        def complete_turn(self, messages, *, tools):
            self.count += 1
            if self.count == 1:
                return AssistantTurn(tool_calls=(AssistantModelCall("a", "search_discovery", {"query": "shares"}),))
            if self.count == 2:
                ref = json.loads(messages[-1]["content"])["hits"][0]
                cites = [{k: ref[k] for k in ("document_id", "source_name", "location", "source_version_id")}]
                return AssistantTurn(tool_calls=(AssistantModelCall("b", "calculate", dict(
                    operation="sum", inputs=[dict(label="guess", value="99872385462", source_refs=cites)])),))
            if self.count < 9:
                return AssistantTurn(tool_calls=(AssistantModelCall(f"c{self.count}", "list_sources", {"limit": 10}),))
            state = json.loads(messages[-1]["content"])["working_state"]
            assert state["verified_receipts"] == {} and "99872385462" not in json.dumps(state)
            return AssistantTurn(content='{"answerable":false,"gaps":[]}')

    runtime = MatterToolRuntime("matter-stock", "defender-1", _stock_backend())
    result = CaseAssistant(Inputs(), compaction_char_budget=4000).investigate("Check the figures", runtime)
    assert not result.receipts and not result.working_state["verified_receipts"]
    assert "calc-1" in runtime.receipts
