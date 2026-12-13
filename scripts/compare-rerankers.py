#!/usr/bin/env python3
"""Paired, offline v2 PostgreSQL reranker evaluation. Never substitute a fallback."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from statistics import fmean
import subprocess
import sys

from case_intelligence import defense_eval as bench, tier_evals

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "0aa1ec4220514f1f4b8e1127fe9887267a39b466"
K = 8


def pins(catalog):
    return {item["role"]: (item["model_id"], item["revision"])
            for item in catalog["models"] if item["role"] in {"embedding", "reranker"}}


def measure(suite, retrieve):
    """Give each answerable question equal weight. Use binary passage relevance for nDCG."""
    rows = []
    for question in suite.questions:
        scope = [item for item in suite.passages if item.matter_id == question.matter_id]
        ranked = tuple(retrieve(scope, question.text, K))
        if len(ranked) > K or len(set(ranked)) != len(ranked) or not set(ranked) <= set(scope):
            raise ValueError("Retrieval escaped the scored matter, duplicated hits or exceeded k")
        facts = [{s.passage_id for s in fact.supports} for fact in question.required_facts]
        if not facts:
            continue
        hits = [item.passage_id for item in ranked]
        relevant = set.union(*facts)
        gain = sum(1 / math.log2(rank + 1) for rank, key in enumerate(hits, 1) if key in relevant)
        ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(K, len(relevant)) + 1))
        rows.append({"question": question.question_id, "ranked": hits,
                     "recall": len(relevant.intersection(hits)) / len(relevant),
                     "complete": all(not group.isdisjoint(hits) for group in facts), "ndcg": gain / ideal})
    return {**{name: fmean(row[name] for row in rows) for name in ("recall", "ndcg", "complete")},
            "applicable": len(rows), "total": len(suite.questions), "questions": rows}


def gate(before, after):
    if [r["question"] for r in before["questions"]] != [r["question"] for r in after["questions"]]:
        raise ValueError("Unpaired question sets")
    return all(after[metric] + 0.02 + 1e-12 >= before[metric] for metric in ("recall", "complete"))


def compare():
    from sentence_transformers import SentenceTransformer, CrossEncoder

    prior = pins(json.loads(subprocess.check_output(
        ["git", "show", BASELINE + ":config/models.json"], cwd=ROOT, timeout=20,
    )))
    current = pins(json.loads((ROOT / "config/models.json").read_bytes()))
    suite = bench.load_suite()
    if (prior["embedding"] != current["embedding"] or prior["reranker"] == current["reranker"]
            or suite.fingerprint != bench.REVIEWED_SUITE_FINGERPRINT):
        raise ValueError("The comparison requires the reviewed v2 suite and one changed reranker")
    options = dict(local_files_only=True, device="cpu", trust_remote_code=False)
    repo, revision = current["embedding"]
    embedder = tier_evals._Embedding(SentenceTransformer(repo, revision=revision, **options))
    floors = dict(minimum_dense_score=bench._LEARNED_DENSE_FLOOR, minimum_rerank_score=bench._LEARNED_RERANK_FLOOR)
    records = {}
    for label, pair in (("before", prior), ("after", current)):
        name, revision = pair["reranker"]
        reranker = tier_evals._Reranker(CrossEncoder(name, revision=revision, **options))
        with bench.PostgresHybridRetriever(suite, adapters=(embedder, reranker, floors)) as retrieve:
            records[label] = dict(revision=revision, **measure(suite, retrieve))
    return dict(k=K, baseline=BASELINE, fingerprint=suite.fingerprint, embedding=current["embedding"],
                **records, accepted=gate(**records))


if __name__ == "__main__":
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        result = compare()
    except Exception as exc:
        print(json.dumps({"accepted": False, "status": "unmeasured", "error": type(exc).__name__}))
        sys.exit(2)
    print(json.dumps(result, sort_keys=True))
    sys.exit(0 if result["accepted"] else 1)
