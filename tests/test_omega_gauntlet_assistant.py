"""Saved human decisions stay inspectable. Compaction never creates evidence."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

import pytest

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn, CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from tests.test_case_assistant import _ScriptedStockModel
from tests.test_case_assistant_tools import _stock_backend
from tests.test_entity_workspace import setup as entity_setup
from tests.test_matter_notebook import ACTOR


def _view(store, matter, actor=ACTOR, **options):
    from case_intelligence.matter_memory import project_memory

    return project_memory(store, matter.matter_id, actor, **options)


def _records(tmp_path):
    store, matter, entities = entity_setup(tmp_path)
    mid = matter.matter_id
    store.update_matter_purpose(mid, ACTOR, objective="Reconstruct arrival", background="Context only",
                                expected_revision=0, request_id="juniper-purpose")
    human = entities.create(mid, ACTOR, display_name="Elm", aliases="E. North", status="confirmed", support="a" * 40)
    proposed = entities.create(mid, ACTOR, display_name="Unresolved Elm", status="suggested")
    note, _ = store.create_notebook_item(mid, ACTOR, item_type="note", status="needs_review",
                                         title="Gate", body="Check the side gate")
    return store, matter, entities, human, proposed, note


def test_projection_reads_authority_without_installing_or_writing_tables(tmp_path):
    ws, matter, _, human, candidate, note = _records(tmp_path)
    with closing(ws):
        start = ws.connection.total_changes
        schema = tuple(ws.connection.execute("SELECT name FROM sqlite_master ORDER BY name"))
        result = _view(ws, matter)
        assert ws.connection.total_changes == start
        assert tuple(ws.connection.execute("SELECT name FROM sqlite_master ORDER BY name")) == schema
        assert result["purpose"]["objective"] == "Reconstruct arrival"
        assert result["purpose"]["evidence"] is False
        saved, = result["confirmed"]
        assert saved["entity_id"] == human["entity_id"] and saved["aliases"] == ["E. North"]
        assert saved["mentions"][0]["support_token"] == "a" * 40
        assert result["candidates"][0]["entity_id"] == candidate["entity_id"]
        assert result["notes"][0]["item_id"] == note.item_id and result["notes"][0]["evidence"] is False


@pytest.mark.parametrize("section", ["purpose", "notes", "confirmed", "candidates"])
def test_exclusion_removes_context_without_deleting_or_reclassifying(section, tmp_path):
    ws, matter, *_ = _records(tmp_path)
    with closing(ws):
        full = _view(ws, matter)
        result = _view(ws, matter, exclude={section}, expected_revision=full["revision"])
        assert section not in result and section in result["excluded"]
        assert _view(ws, matter) == full
        chosen = _view(ws, matter, include={section})
        assert chosen[section] == full[section]
        assert not ({"purpose", "notes", "confirmed", "candidates"} - {section}) & chosen.keys()


@pytest.mark.parametrize("change", ["purpose", "note", "review", "alias"])
def test_context_receipt_expires_even_if_identity_is_unchanged(change, tmp_path):
    from case_intelligence.matter_memory import MemoryConflict

    ws, matter, entities, human, candidate, note = _records(tmp_path)
    mid = matter.matter_id
    with closing(ws):
        revision = _view(ws, matter)["revision"]
        if change == "purpose":
            ws.update_matter_purpose(mid, ACTOR, objective="Time", background="",
                                     expected_revision=1, request_id="next-purpose")
        elif change == "note":
            ws.update_notebook_item(mid, ACTOR, note.item_id, expected_updated_at=note.updated_at,
                                    item_type="note", status="disputed", title="Correction", body="Read again")
        elif change == "review":
            entities.update(mid, ACTOR, candidate["entity_id"], expected_revision=1,
                            display_name="Fern", status="confirmed")
        else:
            entities.update(mid, ACTOR, human["entity_id"], expected_revision=1,
                            display_name="Elm", aliases="E. South", status="confirmed")
        with pytest.raises(MemoryConflict):
            _view(ws, matter, expected_revision=revision)
        assert _view(ws, matter)["revision"] != revision


def test_cross_matter_memory_read_cannot_reuse_another_members_revision(tmp_path):
    ws, matter, *_ = _records(tmp_path)
    with closing(ws):
        other = ws.upsert_principal("test", "other", "Other", "other").principal_id
        ws.create_matter("Other", "Separate", other)
        with pytest.raises(PermissionError):
            _view(ws, matter, other, expected_revision=_view(ws, matter)["revision"])


class LongInvestigation:
    def __init__(self, steps):
        self.driver = _ScriptedStockModel(inject_hallucination=True, fabricate_citation=True)
        self.steps = steps
        self.at = 0
        self.finish = None

    def complete_turn(self, messages, *, tools):
        self.at += 1
        if self.at <= 4:
            return self.driver.complete_turn(messages, tools=tools)
        if self.at == 5:
            self.finish = self.driver.complete_turn(messages, tools=tools)
        if self.at == self.steps:
            return self.finish
        return AssistantTurn(tool_calls=(AssistantModelCall(f"follow-{self.at}", "list_sources",
                                                             {"offset": self.at, "limit": 8}),))


@pytest.mark.parametrize("turns", [25, 31, 40])
def test_long_compaction_preserves_early_cited_arithmetic_and_gaps(turns):
    client = LongInvestigation(turns)
    runtime = MatterToolRuntime("matter-stock", "defender-1", _stock_backend(), max_calls=64)
    result = CaseAssistant(client, compaction_char_budget=4000).investigate("Check holdings", runtime)
    assert result.turns_used == turns and result.answerable and result.omitted_findings == 2
    assert set(result.receipts) == {"calc-1", "calc-2"} and result.gaps
    state = result.working_state
    assert set(state["verified_receipts"]) == set(result.receipts)
    assert state["gaps"] and state["coverage"]["unavailable"] == 1
    assert all(len(row["sha256"]) == 64 for row in state["inspected"])
    assert {c.document_id for c in result.citations} <= {row["document_id"] for row in state["inspected"]}
    assert "fake-999" not in json.dumps(state)


@pytest.mark.parametrize("topic", ["bank", "funds", "carrier", "office", "revisions", "media",
                                   "supplement", "attachments", "injection", "unanswerable"])
def test_fingerprinted_v3_has_distinct_adversarial_workflows(topic):
    from case_intelligence.defense_eval_v3 import load_scenarios, evaluate_scenario

    root = Path(__file__).resolve().parents[1]
    base = root / "benchmarks/defense-workflow/v3"
    assert sha256((base / "scenarios.json").read_bytes()).hexdigest() == (base / "scenarios.sha256").read_text().split()[0]
    cases = load_scenarios(base)
    assert len({item["question"] for item in cases}) == len(cases) >= 100
    chosen = [item for item in cases if item["topic"] == topic]
    assert len(chosen) >= 5
    result = evaluate_scenario(chosen[0])
    assert result["passed"] and result["steps"] >= 2 and result["fabricated_citations"] == 0
    assert result["citations"] or result["gaps"]
    assert (root / "scripts/run-live-omega-eval.py").is_file()
