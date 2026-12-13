"""One offline, revision-attested reranker across local and Compose profiles."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pytest

from case_intelligence import model_portfolio, review_bench_v2, retrieval_worker
from case_intelligence.review_bench_v2 import Candidate, LazySentenceTransformerReranker

ROOT = Path(__file__).resolve().parents[1]
MODEL = "ibm-granite/granite-embedding-reranker-english-r2"
REVISION = "d09d3d6971b689bf9c23839e45a470874d46e13a"


def test_installation_defaults_identical_and_operator_overrides_preserved():
    row, = (item for item in json.loads((ROOT / "config/models.json").read_text())["models"]
            if item["role"] == "reranker")
    assert row["model_id"] == review_bench_v2.DEFAULT_RERANKER_MODEL == MODEL
    assert row["revision"] == model_portfolio.APPROVED_RERANKER_REVISION == REVISION
    assert row["license"] == "Apache-2.0" and row["gated"] is False
    for suffix, value in (("MODEL", MODEL), ("REVISION", REVISION)):
        variable = "RERANKER_" + suffix
        assert f"EXCULPATA_{variable}={value}" in (ROOT / ".env.example").read_text().splitlines()
        entry, = (line.strip() for line in (ROOT / "compose.yaml").read_text().splitlines()
                  if line.strip().startswith("CASE_REVIEW_" + variable + ":"))
        assert "${EXCULPATA_" + variable + ":-${" in entry
        assert entry.endswith("_" + variable + ":-" + value + "}}")


def test_all_operator_profiles_describe_the_reviewed_family():
    profiles = json.loads((ROOT / "config/model_profiles.json").read_text())["profiles"]
    assert len(profiles) >= 9
    assert all("Granite English R2 reranker" in profile["embed_rerank"] for profile in profiles)


@pytest.fixture
def calls(monkeypatch):
    observed = []
    def recording_loader(name, **options):
        observed.append((name, options))
        return SimpleNamespace(predict=lambda pairs: [float(i) for i in range(len(pairs))])

    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(CrossEncoder=recording_loader))
    monkeypatch.setenv("CASE_REVIEW_MODEL_DEVICE", "cpu")
    monkeypatch.setenv("CASE_REVIEW_ENABLE_MODELS", "1")
    monkeypatch.delenv("CASE_REVIEW_RERANKER_MODEL", raising=False)
    monkeypatch.delenv("CASE_REVIEW_RERANKER_REVISION", raising=False)
    monkeypatch.delenv("CASE_REVIEW_MODEL_LOCAL_ONLY", raising=False)
    return observed


def test_review_bench_loads_exact_revision_once_offline(calls):
    model = LazySentenceTransformerReranker.from_environment()
    items = [Candidate("matter", "document", str(i), "notes", i, "Gate") for i in (1, 2)]
    for _ in range(2):
        assert [r.page_number for r in model.rerank("Gate", items)] == [2, 1]
    assert calls == [(MODEL, dict(local_files_only=True, trust_remote_code=False, device="cpu", revision=REVISION))]


def test_worker_attests_the_actual_offline_load(calls, monkeypatch):
    monkeypatch.setattr(retrieval_worker, "_reranker", None)
    assert retrieval_worker.health()["reranker_loaded"] is False
    retrieval_worker._reranker_model()
    info = retrieval_worker.health()
    assert info["reranker_loaded"] is True
    assert (info["reranker_model"], info["reranker_revision"]) == (MODEL, REVISION)
    assert calls == [(MODEL, dict(local_files_only=True, trust_remote_code=False, device="cpu", revision=REVISION))]


def comparison():
    import runpy
    return runpy.run_path(str(ROOT / "scripts/compare-rerankers.py"))


@pytest.mark.parametrize("drop,passes", [(0, True), (.0199, True), (.02, True), (.02001, False), (.2, False)])
@pytest.mark.parametrize("metric", ["complete", "recall"])
def test_stop_rule_uses_unrounded_rates_for_both_measures(metric, drop, passes):
    gate = comparison()["gate"]
    before = dict(recall=.78, complete=.73, questions=[dict(question="Q")])
    after = {**before, metric: before[metric] - drop}
    assert gate(before, after) is passes
    with pytest.raises(ValueError, match="Unpaired"):
        gate(before, {**after, "questions": [dict(question="R")]})


def test_comparison_rewards_relevant_order_and_verifies_matter():
    from case_intelligence import defense_eval as bench
    import math

    measure = comparison()["measure"]
    fact = SimpleNamespace(supports=[SimpleNamespace(passage_id="yes")])
    question = SimpleNamespace(matter_id="synthetic", text="Gate?", question_id="Q", required_facts=[fact])
    scope = [bench.Passage(key, "synthetic", "", "", "", "", "") for key in ("no", "yes")]
    suite = SimpleNamespace(questions=[question], passages=scope)
    card = measure(suite, lambda items, *_: items)
    assert card["recall"] == card["complete"] == 1
    assert card["ndcg"] == pytest.approx(1 / math.log2(3))
    assert measure(suite, lambda items, *_: reversed(items))["ndcg"] == 1
    assert measure(suite, lambda *_: ())["recall"] == 0
    outside = bench.Passage("yes", "other", "", "", "", "", "")
    for invalid in ([outside], [scope[0], scope[0]]):
        with pytest.raises(ValueError, match="Retrieval"):
            measure(suite, lambda *_, rows=invalid: rows)
