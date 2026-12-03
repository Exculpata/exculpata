"""Synthetic regressions for bounded answer persistence, section-count logging, and forced oversized synthesis."""
from __future__ import annotations

import json
import logging
import re
import time

from fastapi.testclient import TestClient

from case_intelligence.answer_payload_budget import (
    MAX_SAVED_ANSWER_PAYLOAD_CHARS,
    OVERFLOW_FALLBACK_NOTICE,
    compact_answer_payload,
    measure_payload_sections,
)
from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.workbench import create_workbench_app
from tests.test_review_tools import ACTOR, _matter


def test_section_count_logging_emits_counts_only_no_evidence_or_keys(caplog):
    secret_evidence = "CONFIDENTIAL_EVIDENCE_CANARY_9981"
    secret_key = "sk-synthetic-secret-token-7744"
    payload = {
        "kind": "generated",
        "answerable": True,
        "claims": [{"text": secret_evidence, "citations": [{"document_id": "doc-1", "location": "Page 1"}]}],
        "search_leads": [{"document_id": "doc-1", "source_name": "secret_memo.txt", "location": "Page 1", "excerpt": secret_evidence}],
        "case_assistant": {
            "receipts": [{"receipt_id": "calc-1", "operation": "sum", "expression": "sum(1, 2) = 3", "result": "3", "unit": "", "citations": [], "inputs": [{"value": "1", "source_refs": [{"document_id": "doc-1", "source_name": secret_key, "location": "Page 1"}]}] * 900}],
            "proposals": [{"proposal_id": "p-1", "title": "Proposal", "detail": secret_evidence * 30, "citations": []}],
            "trace": [{"call_id": f"c-{i}", "tool_name": "search_discovery", "status": "ok", "elapsed_ms": 5, "cited_count": 1, "error": secret_key} for i in range(60)],
            "gaps": [secret_evidence],
            "competing_accounts": [],
        },
    }
    assert measure_payload_sections(payload)["total"] > MAX_SAVED_ANSWER_PAYLOAD_CHARS

    with caplog.at_level(logging.INFO, logger="case_intelligence.payload_budget"):
        _, compacted, meta = compact_answer_payload("Short summary.", payload)

    serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
    assert len(serialized) <= MAX_SAVED_ANSWER_PAYLOAD_CHARS
    assert meta["compacted"] is True
    assert "case_assistant.receipts.inputs" in meta["trimmed_sections"]

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "total=" in log_text
    assert "sections=[" in log_text
    assert secret_evidence not in log_text
    assert secret_key not in log_text
    assert "secret_memo.txt" not in log_text


class _ForcedOversizedSynthesisClient:
    """Produces valid tool-inspected claims whose total serialized payload exceeds 100,000 chars."""

    available = True
    schema_server = "openai"

    def __init__(self) -> None:
        self.step = 0

    def complete_turn(self, messages, *, tools):
        self.step += 1
        if self.step == 1:
            return AssistantTurn(
                tool_calls=(AssistantModelCall("call-1", "search_discovery", {"query": "Harborline wire 185000", "mode": "hybrid"}),)
            )
        if self.step == 2:
            # Extract inspected document_id and version from tool output
            tool_payload = json.loads(str(messages[-1]["content"]))
            hit = tool_payload["hits"][0]
            doc_id = hit["document_id"]
            return AssistantTurn(
                tool_calls=(AssistantModelCall("call-2", "read_source", {"document_id": doc_id, "start_page": 1, "end_page": 1}),)
            )
        tool_payload = json.loads(str(messages[-1]["content"]))
        doc_id = tool_payload["document_id"]
        source_name = tool_payload["source_name"]
        page = tool_payload["pages"][0]
        cite = {
            "document_id": doc_id,
            "source_name": source_name,
            "location": page["location"],
            "source_version_id": page["source_version_id"],
        }
        # Generate 150 verified findings (~130,000 chars JSON + >20,000 chars content) to force synthesis overflow!
        filler = "Harborline Advisory wire terminal log confirms the transaction record in discovery. " * 10
        findings = [
            {"text": f"Finding entry: {filler}", "citations": [cite], "calculation_ids": []}
            for _ in range(150)
        ]
        proposals = [
            {
                "category": "disclosure_review",
                "subtype": "inconsistent_statement",
                "title": f"Disclosure review candidate item {i}",
                "detail": filler * 4,
                "citations": [cite],
                "calculation_ids": [],
            }
            for i in range(40)
        ]
        return AssistantTurn(
            content=json.dumps({
                "answerable": True,
                "summary": "Oversized synthesis run.",
                "findings": findings,
                "gaps": [],
                "competing_accounts": [],
                "proposals": proposals,
            })
        )


def test_forced_oversized_synthesis_saves_search_leads_and_survives_reload(tmp_path, monkeypatch, caplog):
    """Forced >100k synthesis does not fail finish_answer_job; page reload still displays excerpts and working source links."""
    monkeypatch.setenv("CASE_INTELLIGENCE_CASE_ASSISTANT", "1")
    app = create_workbench_app(
        tmp_path / "runtime",
        generator=_ForcedOversizedSynthesisClient(),
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    with TestClient(app) as client:
        slug = _matter(client, "Synthetic Oversized Synthesis Regression")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        upload = client.post(
            f"/matters/{slug}/uploads",
            files=[
                (
                    "files",
                    (
                        "wire_confirmation.txt",
                        b"Bank wire confirmation: Terminal T-09 released $185,000.00 to Harborline Advisory LLC on 2035-03-14.\n",
                        "text/plain",
                    ),
                ),
            ],
        )
        assert upload.status_code == 200
        page = client.get(f"/matters/{slug}")
        conv_id = re.search(r'name="conversation" value="([^"]+)"', page.text).group(1)

        with caplog.at_level(logging.INFO, logger="case_intelligence"):
            ask = client.post(
                f"/matters/{slug}/ask",
                data={
                    "conversation": conv_id,
                    "question": "Compare all Harborline Advisory $185,000.00 wire records.",
                    "request_key": "answer-request-" + "f" * 32,
                },
                headers={"Accept": "application/json"},
            )
            assert ask.status_code == 202
            status_url = ask.json()["status_url"]
            deadline = time.monotonic() + 10
            while True:
                st = client.get(status_url).json()
                if st["state"] in {"succeeded", "failed", "cancelled"}:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.02)

        assert st["state"] == "succeeded", st
        msgs = bench.workspace.messages(matter.matter_id, conv_id)
        saved = msgs[-1]
        raw_json = json.dumps(saved.payload, ensure_ascii=False, separators=(",", ":"))
        assert len(raw_json) <= MAX_SAVED_ANSWER_PAYLOAD_CHARS
        assert saved.payload["payload_compaction"]["synthesis_fallback"] is True
        assert saved.payload["missing_information"] == OVERFLOW_FALLBACK_NOTICE
        assert saved.payload["search_leads"]
        assert saved.payload["search_leads"][0]["source_name"] == "wire_confirmation.txt"

        # Reload the conversation page and verify excerpts and clickable links are still there and open cleanly!
        reloaded = client.get(f"/matters/{slug}", params={"conversation": conv_id})
        assert reloaded.status_code == 200
        assert "data-saved-search-leads" in reloaded.text
        assert "wire_confirmation.txt" in reloaded.text
        assert "$185,000.00" in reloaded.text
        open_href = saved.payload["search_leads"][0]["open_href"]
        opened = client.get(open_href)
        assert opened.status_code == 200
        plain_opened = re.sub(r"<[^>]+>", "", opened.text)
        assert "Harborline Advisory LLC" in plain_opened

        # Verify section count logging happened without leaking source text
        budget_logs = [
            rec.getMessage()
            for rec in caplog.records
            if "payload_budget" in rec.name
        ]
        assert budget_logs
        assert all("Harborline" not in line and "185,000" not in line for line in budget_logs)


def test_compaction_never_drops_distinct_citations_from_retained_claims() -> None:
    """Codex Round 2 P1 regression: compaction must never silently truncate citations on retained claims."""
    six_citations = [
        {
            "support_token": f"tok-{i}",
            "source_name": f"exhibit_{i}.txt",
            "location": f"Page {i}",
            "quote": f"Verified supporting quote {i}",
        }
        for i in range(1, 7)
    ]
    # Case A: Oversized optional trace pushes payload over budget, but claim + all 6 citations fit after trace trim.
    payload_with_trace = {
        "kind": "supported",
        "answerable": True,
        "introduction": "Supported answer.",
        "claims": [{"text": "Six exhibits independently establish the date.", "citations": list(six_citations)}],
        "case_assistant": {
            "trace": [{"step": i, "blob": "t" * 2000} for i in range(55)],
        },
        "search_leads": [{"document_id": "d1", "source_name": "exhibit_1.txt", "location": "Page 1", "excerpt": "Lead"}],
    }
    _, compacted_a, _ = compact_answer_payload("Supported answer.", payload_with_trace)
    assert compacted_a["payload_compaction"]["synthesis_fallback"] is False
    assert len(compacted_a["claims"]) == 1
    assert len(compacted_a["claims"][0]["citations"]) == 6
    assert [c["support_token"] for c in compacted_a["claims"][0]["citations"]] == [f"tok-{i}" for i in range(1, 7)]

    # Case B: Claims themselves exceed 100k even after optional trims -> withhold via synthesis_fallback instead of partial citations.
    huge_claims = [
        {
            "text": f"Claim {j} " + ("x" * 1800),
            "citations": [
                {
                    "support_token": f"tok-{j}-{i}",
                    "source_name": f"exhibit_{i}.txt",
                    "location": f"Page {i}",
                    "quote": "q" * 500,
                }
                for i in range(1, 7)
            ],
        }
        for j in range(30)
    ]
    payload_oversized_claims = {
        "kind": "supported",
        "answerable": True,
        "introduction": "Too large.",
        "claims": huge_claims,
        "search_leads": [{"document_id": "d1", "source_name": "exhibit_1.txt", "location": "Page 1", "excerpt": "Lead"}],
    }
    _, compacted_b, _ = compact_answer_payload("Too large.", payload_oversized_claims)
    assert compacted_b["payload_compaction"]["synthesis_fallback"] is True
    assert compacted_b["claims"] == []
    assert compacted_b["search_leads"]


def test_compaction_never_drops_distinct_citations_from_retained_proposals() -> None:
    """Codex Round 3 P1 regression on 4226464: retained proposals must never drop distinct citations."""
    five_citations = [
        {
            "support_token": f"ptok-{i}",
            "source_name": f"exhibit_{i}.txt",
            "location": f"Page {i}",
        }
        for i in range(1, 6)
    ]
    # Case A: Proposals fit after trimming long detail + trace -> all 5 distinct citations survive intact.
    payload_fit = {
        "kind": "supported",
        "answerable": True,
        "introduction": "Supported answer.",
        "claims": [{"text": "Supported claim.", "citations": [five_citations[0]]}],
        "case_assistant": {
            "trace": [{"tool_name": "read", "status": "ok", "error": "e" * 300} for _ in range(80)],
            "proposals": [
                {
                    "title": f"Proposal {j}",
                    "detail": "d" * 4_500,
                    "citations": list(five_citations),
                }
                for j in range(18)
            ],
        },
        "search_leads": [{"document_id": "d1", "source_name": "exhibit_1.txt", "location": "Page 1", "excerpt": "Lead"}],
    }
    _, compacted_a, _ = compact_answer_payload("Supported answer.", payload_fit)
    assert compacted_a["payload_compaction"]["synthesis_fallback"] is False
    retained_props = compacted_a["case_assistant"]["proposals"]
    assert len(retained_props) == 18
    assert all(len(prop["citations"]) == 5 for prop in retained_props)

    # Case B: Proposals still exceed budget even after detail trim -> omit whole proposals cleanly instead of dropping citations.
    payload_drop = {
        "kind": "supported",
        "answerable": True,
        "introduction": "Supported answer.",
        "claims": [{"text": "Supported claim.", "citations": [five_citations[0]]}],
        "case_assistant": {
            "proposals": [
                {
                    "title": f"Proposal {j}",
                    "detail": "d" * 600,
                    "citations": [
                        {
                            "support_token": f"ptok-{j}-{i}",
                            "source_name": f"exhibit_{i}.txt",
                            "location": f"Page {i}",
                        }
                        for i in range(1, 15)
                    ],
                }
                for j in range(60)
            ],
        },
        "search_leads": [{"document_id": "d1", "source_name": "exhibit_1.txt", "location": "Page 1", "excerpt": "Lead"}],
    }
    _, compacted_b, _ = compact_answer_payload("Supported answer.", payload_drop)
    assert compacted_b["case_assistant"]["proposals"] == []
    assert compacted_b["case_assistant"]["proposals_omitted_for_size"] == 60


