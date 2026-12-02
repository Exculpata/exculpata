"""Synthetic regressions for 100X Defense Harness Phase 1."""
from __future__ import annotations

import io
import json

from fastapi.testclient import TestClient

from case_intelligence.case_assistant import AssistantTurn, CaseAssistant, OpenAIAssistantClient
from case_intelligence.case_assistant_tools import MatterToolRuntime, openai_tool_schemas
from case_intelligence.solo_runtime import (
    SoloConfig,
    build_solo_app,
    seed_solo_demo_matter,
    sync_solo_production_index,
)
from case_intelligence.workbench_assistant import WorkbenchToolBackend


def test_openai_assistant_client_sends_strict_final_schema_and_prompt_cache_key():
    sent_payloads: list[dict[str, object]] = []

    class _FakeResponse:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    class _FakeOpener:
        def open(self, request, *, timeout):
            sent_payloads.append(json.loads(request.data.decode("utf-8")))
            body = json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "answerable": False,
                            "summary": "No verified findings.",
                            "findings": [],
                            "gaps": [],
                            "competing_accounts": [],
                            "proposals": [],
                        })
                    }
                }]
            }).encode("utf-8")
            return _FakeResponse(body)

    client = OpenAIAssistantClient(
        "http://127.0.0.1:8790",
        "gpt-4o",
        opener=_FakeOpener(),
        schema_server="openai",
        prompt_cache_key="exculpata-deadbeef01234567",
    )
    # Tool turn: sends tools + prompt_cache_key, omits response_format.
    client.complete_turn([{"role": "user", "content": "Check ledger"}], tools=openai_tool_schemas())
    assert "tools" in sent_payloads[0]
    assert "response_format" not in sent_payloads[0]
    assert sent_payloads[0]["prompt_cache_key"] == "exculpata-deadbeef01234567"

    # Final synthesis turn (tools=()): sends strict response_format + prompt_cache_key.
    client.complete_turn([{"role": "user", "content": "Return JSON"}], tools=())
    assert "tools" not in sent_payloads[1]
    assert sent_payloads[1]["response_format"]["type"] == "json_schema"
    assert sent_payloads[1]["response_format"]["json_schema"]["name"] == "case_assistant_answer"
    assert sent_payloads[1]["response_format"]["json_schema"]["strict"] is True
    assert sent_payloads[1]["prompt_cache_key"] == "exculpata-deadbeef01234567"


def test_case_assistant_repairs_non_json_prose_with_strict_final_turn():
    calls: list[int] = []

    class _ProseThenJsonClient:
        def complete_turn(self, messages, *, tools):
            calls.append(len(tools))
            if len(calls) == 1:
                return AssistantTurn(content="Here is a prose summary without JSON.", tool_calls=())
            return AssistantTurn(
                content=json.dumps({
                    "answerable": False,
                    "summary": "Repaired structured abstention.",
                    "findings": [],
                    "gaps": ["DEF000011 missing from production."],
                    "competing_accounts": [],
                    "proposals": [],
                }),
                tool_calls=(),
            )

    class _EmptyBackend:
        def authorize(self, matter_id, actor_id):
            return True

    runtime = MatterToolRuntime("m-1", "actor-1", _EmptyBackend())
    result = CaseAssistant(_ProseThenJsonClient()).investigate("Audit missing exhibits", runtime)
    assert len(calls) == 2
    assert calls[0] > 0
    assert calls[1] == 0
    assert "DEF000011 missing from production." in result.gaps


def test_defense_harness_tools_on_meridian_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-p1", port=8786, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        matter = bench.workspace.list_matters("development-taylor-morgan")[0]
        backend = WorkbenchToolBackend(bench, "development-taylor-morgan")
        runtime = MatterToolRuntime(matter.matter_id, "development-taylor-morgan", backend)

        # 1. audit_missing_references detects DEF000011 & DEF000012 cited in text but absent from production.
        audit = runtime.invoke("audit_missing_references", {}, call_id="c-audit")
        normalized = {item["normalized_bates"] for item in audit["missing_references"]}
        assert "DEF000011" in normalized
        assert "DEF000012" in normalized
        assert audit["unavailable_count"] == 1
        assert audit["calculation"]["operation"] == "reference_audit"
        assert int(audit["calculation"]["result"]) >= 3

        # 2. get_case_knowledge(section="purpose") returns matter descriptor.
        purpose = runtime.invoke("get_case_knowledge", {"section": "purpose"}, call_id="c-purpose")
        assert purpose["purpose"]["display_name"] == "Meridian Coastal Holdings"

        # 3. get_evidence_graph & list_witness_inconsistencies execute cleanly.
        graph = runtime.invoke("get_evidence_graph", {"name_query": "Maren Holt"}, call_id="c-graph")
        assert "found" in graph
        incons = runtime.invoke("list_witness_inconsistencies", {}, call_id="c-incons")
        assert "inconsistencies" in incons
