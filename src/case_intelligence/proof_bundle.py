"""Portable, model-free replay of a Case Assistant evidence record.

The root is a commitment, not a signature. Keep it separately to authenticate
the recorded population, extraction and claim wording against a hostile editor.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
import hashlib
import hmac
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Mapping

from .case_assistant_calculations import ALLOWED_CALC_OPS, run_calculation
from .case_assistant_table_ops import parse_decimal_value
from .case_assistant_verification import (
    date_input_grounded, evidence_text, extract_nums, is_directive, norm_num,
    text_numbers_grounded, time_input_grounded,
)


from .proof_serialization import (
    ProofBundle as ProofBundle, SCHEMA as SCHEMA, canonical as canonical,
    pack_proof as pack_proof, proof_root as proof_root, unpack_proof as unpack_proof,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")
Original = Path | bytes


def coverage_manifest(inventory, spans):
    """Only a retained, verifiable unit counts as covered. Search hits alone never count."""
    seen = defaultdict(set)
    for span in spans:
        seen[span["document_id"]].add(span["chunk_id"])
    result = {"unreadable": [], "unsearched": [], "partial": [], "bound": []}
    for row in inventory:
        key = row["document_id"]
        if row["status"] != "ready":
            result["unreadable"].append(key)
        elif not seen[key]:
            result["unsearched"].append(key)
        else:
            result["bound"].append(key)
            if (len(seen[key]) < row["units"] or any(not x.startswith("chunk-") for x in seen[key])
                    or row["media_type"] == "message/rfc822"):
                result["partial"].append(key)
    return result


def coverage_gaps(inventory, coverage, ledger):
    names = {r["document_id"]: r["source_name"] for r in inventory}
    gaps = []
    for key in coverage["unreadable"]:
        gaps.append(f"Unavailable or unreadable source: {names[key]}")
    if count := len(coverage["unsearched"]):
        subject = "One source has" if count == 1 else f"{count} sources have"
        gaps.append(f"{subject} no passage in this proof. Search coverage is unconfirmed.")
    if count := len(coverage["partial"]):
        subject = "One source has" if count == 1 else f"{count} sources have"
        gaps.append(f"{subject} partial passage or attachment coverage.")
    for query in ledger:
        gaps.extend(query["gaps"])
    return list(dict.fromkeys(gaps))


def _require(condition):
    if not condition:
        raise ValueError("Evidence proof mismatch.")


def _digest(original: Original) -> str:
    if isinstance(original, bytes):
        return hashlib.sha256(original).hexdigest()
    _require(isinstance(original, Path) and not original.is_symlink() and original.is_file())
    with original.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _verify_span(span, row, matter_id):
    _require(row["status"] == "ready" or span["chunk_id"].startswith("img-p"))
    for key in ("document_id", "source_name", "source_version_id", "original_sha256"):
        _require(span[key] == row[key])
    _require(span["location"] and span["excerpt"] and span["chunk_id"])
    _require(hashlib.sha256(span["excerpt"].encode()).hexdigest() == span["excerpt_digest"])
    fields = [matter_id, row["document_id"], row["source_version_id"], span["chunk_id"]]
    if span["evidence_kind"] == "transcript":
        fields.insert(0, "case-intelligence-transcript-support-v2")
        fields.extend(str(span[k]) if span[k] is not None else "" for k in ("line_start", "line_end"))
    else:
        fields.insert(0, "case-intelligence-support-v1")
        fields.append(row["original_sha256"] if span["chunk_id"].startswith("img-p") else span["excerpt_digest"])
    _require(hashlib.sha256("\x00".join(fields).encode()).hexdigest()[:40] == span["support_token"])
    if "bbox" in span:
        x0, y0, x1, y1 = map(Decimal, span["bbox"])
        _require(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)


def _refs(indices, spans):
    _require(type(indices) is list and indices and len(set(indices)) == len(indices))
    _require(all(type(i) is int and 0 <= i < len(spans) for i in indices))
    return [spans[i] for i in indices]


def _production_inputs(inputs, inventory, spans, originals, binding, anchored):
    from .production_summary import (
        _resolve_dat_rows, compute_bates_gaps, map_documents, parse_dat_load_file, parse_load_file,
    )

    counts = Counter(r["media_type"] for r in inventory)
    known = {
        "total_sources": len(inventory),
        "recorded_pdf_pages": sum(r["page_count"] for r in inventory if r["media_type"] == "application/pdf"),
        "unavailable_count": sum(r["status"] != "ready" for r in inventory),
        **{f"media:{key}": count for key, count in counts.items()},
    }
    load_input = next((x for x in inputs if x["label"].startswith("bates_")), None)
    if load_input:
        docs = [SimpleNamespace(**row, version_id=row["source_version_id"], state=row["status"])
                for row in inventory]
        if binding is not None:
            from .production_proof import replay_production
            _require(anchored)
            key = binding["document_id"]
            rows = replay_production(binding, inventory, originals)
        else:
            key = spans[load_input["spans"][0]]["document_id"]
            load = next(d for d in docs if d.document_id == key)
            original = originals[key]
            if load.relative_path.lower().endswith(".dat"):
                _require(isinstance(original, Path))
                rows = _resolve_dat_rows(docs, parse_dat_load_file(original), load)
            else:
                rows = parse_load_file(original if isinstance(original, bytes) else original.read_bytes())
        facts = compute_bates_gaps(map_documents(docs, rows, key))
        known.update({f"bates_{k}": sum(f.kind == k for f in facts) for k in ("missing", "possible")})
        known.update({f"bates_fact:{i}": f.text for i, f in enumerate(facts, 1)})
    elif binding is not None:
        raise ValueError("A production binding requires its Bates calculation.")
    labels = {item["label"] for item in inputs}
    _require(len(labels) == len(inputs))
    _require({"total_sources", "recorded_pdf_pages", "unavailable_count"} <= labels)
    _require(all(str(known[i["label"]]) == i["value"] for i in inputs))
    return str(len(inventory))


def receipt_unit(operation):
    return {"percent": "%", "seconds_between": "seconds", "minutes_between": "minutes",
            "days_between": "days", "count": "rows", "reference_audit": "gaps"}.get(operation, "")


def _replay(receipt, prior, spans, inventory, originals, *, anchored, pending_tables):
    op, inputs, precision = receipt["operation"], receipt["inputs"], receipt["precision"]
    _require(type(inputs) is list and inputs and type(precision) is int and -1 <= precision <= 12)
    _require(receipt["unit"] == receipt_unit(op))
    if "table" in receipt or op in {"count", "avg", "min", "max"}:
        from .case_assistant_tools import replay_table_receipt
        return replay_table_receipt(receipt, spans, inventory, originals, cache=pending_tables)
    _require(not pending_tables)
    if op not in {"reference_audit", "production_summary"}:
        _require(all(item["label"] == str(i) for i, item in enumerate(inputs)))
    if op == "reference_audit":
        from .reference_audit_proof import replay_reference_audit
        return replay_reference_audit(receipt, inventory, spans, originals, anchored=anchored)
    for item in inputs:
        value, upstream = item["value"], item["receipt_id"]
        _require(isinstance(value, str) and value)
        if upstream:
            _require(not item["spans"] and prior[upstream]["result"] == value and op in ALLOWED_CALC_OPS)
            continue
        sources = _refs(item["spans"], spans)
        texts = [evidence_text(s["excerpt"]) for s in sources]
        if op in ("seconds_between", "minutes_between"):
            _require(time_input_grounded(value, texts))
        elif op == "days_between":
            _require(date_input_grounded(value, texts))
        elif op not in ("production_summary", "reference_audit", "count"):
            _require(any(norm_num(value) in extract_nums(t, source_name=s["source_name"])
                         for t, s in zip(texts, sources, strict=True)))
    if receipt["receipt_id"].startswith("clock-"):
        from .case_assistant_calculations import SourceRef
        from .evidence_clocks import compare_clocks
        clocks = [spans[i["spans"][0]] for i in inputs]
        refs = [SourceRef(*(s[k] for k in ("document_id", "source_name", "location", "source_version_id",
                                          "excerpt_digest"))) for s in clocks]
        clock = compare_clocks(*(s["excerpt"] for s in clocks), *refs).receipt
        _require(clock and op == clock.operation and clock.receipt_id == receipt["receipt_id"])
        _require([i.value for i in clock.inputs] == [i["value"] for i in inputs])
    values = [i["value"] for i in inputs]
    if op in ALLOWED_CALC_OPS:
        return run_calculation(op, inputs=[{"value": v, "label": str(i)} for i, v in enumerate(values)],
                               precision=precision).result
    if op == "production_summary":
        return _production_inputs(inputs, inventory, spans, originals, receipt.get("production"), anchored)
    raise ValueError("Unsupported receipt.")


def _check_ledger(queries, spans, receipts):
    from .case_assistant_ledger import ledger_from_spans

    verified = set()
    for query in queries:
        sources = _refs(query["spans"], spans)
        rows = [{k: s[k] for k in ("document_id", "source_name", "location", "source_version_id", "excerpt_digest")}
                | {"text": s["excerpt"]} for s in sources]
        _, gaps, replayed = ledger_from_spans(rows, account=query["account"], first_receipt=query["first_receipt"])
        _require(gaps == query["gaps"])
        for expected in replayed:
            item = receipts[expected.receipt_id]
            _require(expected.receipt_id not in verified and "table" not in item)
            verified.add(expected.receipt_id)
            _require((item["operation"], item["result"], item["precision"]) ==
                     (expected.operation, expected.result, expected.precision))
            _require(len(item["inputs"]) == len(expected.inputs))
            for stored, leaf in zip(item["inputs"], expected.inputs, strict=True):
                _require(stored["value"] == leaf.value and stored["receipt_id"] == leaf.receipt_id)
                _require([(spans[i]["document_id"], spans[i]["excerpt_digest"]) for i in stored["spans"]] ==
                         [(ref.document_id, ref.excerpt_digest) for ref in leaf.source_refs])

    return verified


def _verify_claim(claim, spans, receipts):
    cited = _refs(claim["spans"], spans)
    texts = [evidence_text(s["excerpt"]) for s in cited]
    _require(claim["text"].strip() and not is_directive(claim["text"]) and all(texts))
    allowed = set().union(*(extract_nums(t, source_name=s["source_name"])
                            for t, s in zip(texts, cited, strict=True)))
    dates = []
    for key in claim["calculation_ids"]:
        receipt = receipts[key]
        allowed.add(norm_num(receipt["result"]))
        with localcontext() as ctx:
            ctx.prec = 64
            running = Decimal(0)
            for item in receipt["inputs"]:
                value = item["value"]
                if receipt["operation"] in ("production_summary", "reference_audit"):
                    allowed.update(extract_nums(value))
                elif receipt["operation"] != "count":
                    allowed.add(norm_num(value))
                if receipt["operation"].endswith("_between"):
                    dates.append(value)
                    allowed.update(extract_nums(value))
                if receipt["operation"] == "running_balance":
                    running += parse_decimal_value(value, "amount")
                    allowed.add(norm_num(format(running, "f")))
    if claim.get("visual_image_digests"):
        _require("machine-derived" in claim["text"].casefold() and not claim["calculation_ids"])
        _require(len(cited) == len(claim["visual_image_digests"]))
        for span, digest in zip(cited, claim["visual_image_digests"], strict=True):
            _require(span["chunk_id"].startswith("img-p") and _DIGEST.fullmatch(digest))
    else:
        _require(text_numbers_grounded(claim["text"], allowed, texts, extra_date_texts=dates))


def verify_proof_bundle(bundle: Mapping, originals: Mapping[str, Original], *,
                        expected_root: str | None = None, inventory: list[dict] | None = None) -> bool:
    """Replay a JSON proof using caller-supplied originals, never paths supplied by discovery."""
    if isinstance(bundle, Mapping) and bundle.get("schema") == "exculpata.proof.v2":
        return bool(expected_root and inventory is None and verify_disclosure(
            bundle, originals, expected_root=expected_root))
    try:
        _require(set(bundle) == set(ProofBundle.__annotations__) and bundle["schema"] == SCHEMA)
        _require(bundle["matter_id"] and hmac.compare_digest(proof_root(bundle), bundle["root_sha256"]))
        if expected_root is not None:
            _require(hmac.compare_digest(expected_root, bundle["root_sha256"]))
        population = bundle["inventory"]
        if inventory is not None:
            _require(canonical(population) == canonical(inventory))
        for key in ("inventory", "spans", "claims", "receipts", "ledger", "gaps"):
            _require(type(bundle[key]) is list)
        by_id = {r["document_id"]: r for r in population}
        _require(len(by_id) == len(population))
        for key, row in by_id.items():
            _require(key and row["source_version_id"] and _DIGEST.fullmatch(row["original_sha256"]))
            _require(type(row["units"]) is int and row["units"] >= 0)
            if key in originals:
                _require(_digest(originals[key]) == row["original_sha256"])
        spans = bundle["spans"]
        _require(len({s["support_token"] for s in spans}) == len(spans))
        for span in spans:
            _require(span["document_id"] in originals)
            _verify_span(span, by_id[span["document_id"]], bundle["matter_id"])
        from .proof_extraction import verify_extracted_spans
        _require(verify_extracted_spans(population, spans, originals, anchored=expected_root is not None))
        if expected_root is None:
            _require(not any(c.get("visual_image_digests") for c in bundle["claims"]))
        coverage = coverage_manifest(population, spans)
        _require(coverage == bundle["coverage"])
        _require(bundle["gaps"] == coverage_gaps(population, coverage, bundle["ledger"]))
        prior, pending_tables = {}, {}
        for receipt in bundle["receipts"]:
            key = receipt["receipt_id"]
            _require(isinstance(key, str) and key and key not in prior)
            if "production" in receipt:
                _require(receipt["operation"] == "production_summary" and type(receipt["production"]) is dict)
            _require(receipt["result"] == _replay(
                receipt, prior, spans, population, originals, anchored=expected_root is not None,
                pending_tables=pending_tables,
            ))
            prior[key] = receipt
        _require(not pending_tables)
        ledger_ids = _check_ledger(bundle["ledger"], spans, prior)
        _require(all(r["precision"] != -1 or "table" in r or key in ledger_ids for key, r in prior.items()))
        for claim in bundle["claims"]:
            _verify_claim(claim, spans, prior)
        return True
    except (ValueError, KeyError, IndexError, OSError, AttributeError, ArithmeticError, TypeError,
            StopIteration, RuntimeError, csv.Error):
        return False


# Keep saved v1 answers replayable and expose the same v2 implementation
# that is delivered to recipients without the application or any dependencies.
from .portable_proof import (
    disclose_evidence as disclose_evidence,
    merkle_evidence as merkle_evidence,
    verify_disclosure as verify_disclosure,
)
