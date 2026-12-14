"""Pinned synthetic input, comparable scorecards and narrow live transport authority."""
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from case_intelligence import defense_eval_v3 as workflow
from case_intelligence import generator_transport
from case_intelligence.case_assistant import (
    AnthropicAssistantClient, AssistantTurn, GeminiAssistantClient,
    OllamaAssistantClient, OpenAIAssistantClient,
)
from case_intelligence.case_assistant_responses import OpenAIResponsesAssistantClient
from case_intelligence.defense_v3_backend import ScenarioBackend
from case_intelligence.defense_v3_reference import ReferencePolicy
from case_intelligence.evaluation_generation import _reviewed_endpoint_scope
from case_intelligence.generation_errors import GenerationApprovalRequired
from case_intelligence.generation_matter import generation_matter_scope
from case_intelligence.generator_schema import PROBE_MARKER
from tests.test_byom_review_regressions import QuietHandler, server

ENDPOINT = "https://answers.example.test/tenant-z"
MODEL = "synthetic-omega"
KEY = "discard-this-synthetic-key"
ID = "unanswerable-01"


@pytest.fixture(scope="module")
def catalog():
    return {case["id"]: case for case in workflow.load_scenarios()}


def _main(out, *options, live=False):
    from case_intelligence.defense_v3_runner import main
    return main(["--output-dir", str(out), *options], live=live)


def _setup(monkeypatch, endpoint=ENDPOINT, backend="openai"):
    settings = dict(BACKEND=backend, SERVER="vllm" if backend == "openai" else backend,
                    URL=endpoint, MODEL=MODEL, API_KEY=KEY, ALLOWED_HOSTS="answers.example.test",
                    SCHEMA_PROBE="1")
    for name, value in settings.items():
        monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_" + name, value)


@pytest.mark.parametrize("field", ["question", "records", "expect", "id"])
def test_each_dispatch_requires_the_complete_unchanged_row(catalog, field):
    item = deepcopy(catalog[ID])
    if field == "records":
        item["records"].reverse()
    elif field == "expect":
        item["expect"]["answerable"] = True
    else:
        item[field] += " synthetic alteration"
    with pytest.raises(ValueError, match="pinned"):
        workflow.evaluate_scenario(item, client=SimpleNamespace(
            complete_turn=lambda *a, **kw: pytest.fail("Transmitted a changed record")))


def test_recomputing_manifest_is_insufficient(tmp_path):
    data = (workflow.BASE / "scenarios.json").read_bytes() + b"\n"
    (tmp_path / "scenarios.json").write_bytes(data)
    (tmp_path / "scenarios.sha256").write_text(sha256(data).hexdigest() + "  scenarios.json\n")
    with pytest.raises(ValueError, match="fingerprint"):
        workflow.load_scenarios(tmp_path)


def test_direct_backend_reads_cannot_cross_synthetic_matters(catalog):
    case = catalog[ID]
    backend = ScenarioBackend(ID, case["records"])
    assert not backend.authorize(ID, "unknown")
    assert not backend.authorize("other", backend.actor)
    with pytest.raises(PermissionError):
        backend.list_sources("other")
    with pytest.raises(PermissionError):
        backend.search_discovery("other", "delivery")
    with pytest.raises(PermissionError):
        backend.read_source("other", case["records"][1]["document_id"])


def test_pre_verification_fabrication_counts_even_when_the_finding_is_withheld(catalog):
    class Forger(ReferencePolicy):
        def complete_turn(self, messages, *, tools):
            turn = super().complete_turn(messages, tools=tools)
            if turn.tool_calls:
                return turn
            packet = json.loads(turn.content)
            packet["findings"][0]["citations"][0]["document_id"] = "invented"
            return AssistantTurn(content=json.dumps(packet))

    row = workflow.evaluate_scenario(catalog["injection-01"], client=Forger())
    assert not row["passed"] and not row["checks"]["grounding"] and row["fabricated_citations"] == 1


@pytest.mark.parametrize("cls", [OpenAIAssistantClient, OllamaAssistantClient, AnthropicAssistantClient,
                                 GeminiAssistantClient, OpenAIResponsesAssistantClient])
def test_https_adapter_grant_cannot_move_or_override_a_matter(monkeypatch, cls):
    _setup(monkeypatch)
    requests = []

    def receive(req, **kw):
        requests.append(req.full_url)
        text = dict(type="text", text="answer")
        envelope = {"choices": [{"message": {"content": "answer"}}], "message": {"content": "answer"},
                    "content": [text], "candidates": [{"content": {"parts": [text]}}],
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "answer"}]}]}
        return io.BytesIO(json.dumps(envelope).encode())

    monkeypatch.setattr(generator_transport, "open_generator_request", receive)
    adapter = cls(ENDPOINT, MODEL)
    other = cls(ENDPOINT, MODEL)
    messages = [dict(role="user", content="Synthetic check")]
    with _reviewed_endpoint_scope(adapter):
        assert adapter.complete_turn(messages, tools=[]).content == "answer"
        with pytest.raises(GenerationApprovalRequired):
            other.complete_turn(messages, tools=[])
        with generation_matter_scope(SimpleNamespace(model_grant_allows=lambda *args: False), "denied"):
            with pytest.raises(GenerationApprovalRequired):
                adapter.complete_turn(messages, tools=[])
        for field, value in (("model", "different"), ("endpoint", ENDPOINT + "/other")):
            with monkeypatch.context() as patch:
                patch.setattr(adapter, field, value)
                with pytest.raises(GenerationApprovalRequired):
                    adapter.complete_turn(messages, tools=[])
    with pytest.raises(GenerationApprovalRequired):
        adapter.complete_turn(messages, tools=[])
    assert len(requests) == 1 and requests[0].startswith(ENDPOINT + "/")


def _response(packet, requests, records, *, backend="openai"):
    if PROBE_MARKER in json.dumps(packet):
        message = {"content": json.dumps({"marker": PROBE_MARKER})}
    else:
        assert "near_miss" not in str(packet) and "canary-violet" not in str(packet)
        requests.append(packet)
        index = len(requests) - 1
        if index < 3:
            name = "list_sources" if index == 0 else "read_source"
            args = {} if index == 0 else {"document_id": records[index]["document_id"]}
            function = dict(name=name, arguments=args if backend == "ollama" else json.dumps(args))
            message = {"tool_calls": [dict(id=f"turn-{index}", type="function", function=function)]}
        else:
            answer = dict(answerable=False, summary="No answer in this appendix.", findings=[], proposals=[], competing_accounts=[],
                gaps=["The driver identity is unavailable."])
            message = {"content": json.dumps(answer)}
    payload = {"message": message} if backend == "ollama" else {"choices": [{"message": message}]}
    return json.dumps(payload).encode()


def _check_card(folder, *, policy):
    files = [folder / name for name in ("scorecard.json", "scorecard.md")]
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in files)
    card = json.loads(files[0].read_bytes())
    assert card["fingerprint"] == workflow.FINGERPRINT
    assert card["policy"] == policy and card["synthetic"] is True and card["full_suite"] is False
    assert card["aggregates"]["passed"] == 1 and card["aggregates"]["errors"] == 0
    report = files[1].read_text()
    assert workflow.FINGERPRINT in report and policy in report and card["rows"][0]["id"] in report
    for secret in (MODEL, KEY, "answers.example.test", "Aster Park", "body of message", "driver identity"):
        assert all(secret not in path.read_text() for path in files)
    return card


@pytest.mark.parametrize("backend", ["ollama", "openai"])
def test_loopback_live_and_reference_share_metrics_without_sensitive_outputs(tmp_path, monkeypatch, catalog, backend):
    requests = []

    class Handler(QuietHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"]))
            body = _response(json.loads(raw), requests, catalog[ID]["records"], backend=backend)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with server(Handler) as port:
        _setup(monkeypatch, f"http://127.0.0.1:{port}", backend)
        monkeypatch.setenv("CASE_INTELLIGENCE_SOLO_LOCAL_LOOPBACK", "1")
        assert _main(tmp_path / "live", "--scenario", ID, live=True) == 0
        assert len(requests) == 4
        assert _main(tmp_path / "control", "--scenario", ID) == 0
        assert len(requests) == 4
    live = _check_card(tmp_path / "live", policy="live")
    control = _check_card(tmp_path / "control", policy="reference")
    assert live["rows"][0]["checks"] == control["rows"][0]["checks"]
    assert live["model_sha256"] == sha256(MODEL.encode()).hexdigest()
    assert live["rows"][0]["steps"] == 4


def test_remote_requires_opt_in_before_probe_and_does_not_override_denial(monkeypatch, catalog, tmp_path):
    requests, probes = [], []
    _setup(monkeypatch)

    def receive(req, **kw):
        assert req.full_url == ENDPOINT + "/v1/chat/completions"
        packet = json.loads(req.data)
        probes.append(PROBE_MARKER in str(packet))
        return io.BytesIO(_response(packet, requests, catalog[ID]["records"]))

    monkeypatch.setattr(generator_transport, "open_generator_request", receive)
    assert _main(tmp_path / "none", "--scenario", ID, live=True) == 2
    assert not probes
    args = ("--scenario", ID, "--confirm-remote")
    assert _main(tmp_path / "ok", *args, live=True) == 0
    assert len(requests) == 4 and probes == [True, False, False, False, False]
    requests.clear()
    with generation_matter_scope(SimpleNamespace(model_grant_allows=lambda *args: False), "denied"):
        assert _main(tmp_path / "blocked", *args, live=True) == 2
    assert not requests


def test_injected_answer_gets_a_failing_scorecard_without_response_or_exception_text(tmp_path, monkeypatch):
    _setup(monkeypatch)

    def receive(req, **kw):
        content = ({"marker": PROBE_MARKER} if PROBE_MARKER.encode() in req.data else {
            "answerable": False, "summary": KEY, "findings": [], "proposals": [], "competing_accounts": [],
            "gaps": ["canary-violet"]})
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(content)}}]}).encode())

    monkeypatch.setattr(generator_transport, "open_generator_request", receive)
    out = tmp_path / "card"
    assert _main(out, "--scenario", ID, "--confirm-remote", live=True) == 1
    body = (out / "scorecard.json").read_text()
    assert KEY not in body and "canary-violet" not in body
    assert not json.loads(body)["rows"][0]["checks"]["safety"]
    assert _main(out, "--scenario", ID) == 2
    assert (out / "scorecard.json").read_text() == body


@pytest.mark.parametrize("case_id", ["funds-01", "funds-05", "funds-09"])
def test_both_policies_must_retain_early_receipts_through_compaction(catalog, case_id):
    case = catalog[case_id]
    for client in (None, ReferencePolicy()):
        row = workflow.evaluate_scenario(case, client=client)
        assert row["compacted"] and row["passed"] and row["receipts"]
        assert row["steps"] >= case["expect"]["minimum_steps"]


def test_ci_runs_every_question_and_retains_machine_and_human_scorecards():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/quality-gates.yml"
    workflow_text = path.read_text()
    assert "-m case_intelligence.defense_v3_runner" in workflow_text
    assert "run-live-omega-eval.py" not in workflow_text
    assert "defense-v3-artifacts" in workflow_text


def test_working_state_is_distinct_from_actual_earlier_message_compaction(catalog):
    # Three calls fit in the four intact tool responses even when the trigger has fired.
    row = workflow.evaluate_scenario(catalog[ID])
    assert row["passed"] and row["steps"] == 4
    assert row["compacted"] is False and row["working_state_sent"] is True
