"""Bound one terminal full-text review to the existing shared synthesis engine."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib

from .hierarchical_synthesis import run_synthesis
from .store_records import WorkspaceProblem
from .synthesis_input import (
    VERSION as VERSION, ADMISSION, encoded_bytes, OUTCOME_REASONS as OUTCOME_REASONS,
    _admitted_finding_text, input_notice as input_notice, _input_digest, validate_prepared,
    validate_job_input as validate_job_input,
)


class FullTextSynthesisService:
    def __init__(self, *, repository, resolve_originals, generator=None):
        self.repository, self.resolve_originals, self.generator = repository, resolve_originals, generator

    def prepare(self, matter_id, actor_id, run_id):
        captured = self.repository.capture(matter_id, actor_id, run_id)
        receipt, candidates = captured["receipt"], captured["candidates"]
        unique = {}
        for item in candidates:
            unique.setdefault((item["document_id"], item["unit_ordinal"]), item["locator"])
        selected_documents = {key[0] for key in unique}
        source_basis = {item["document_id"]: item["source_basis_digest"] for item in receipt["sources"] if item["document_id"] in selected_documents}
        source_versions = {item["document_id"]: item["source_version_id"] for item in receipt["sources"] if item["document_id"] in selected_documents}
        originals = self.resolve_originals(list(unique.values()), source_basis_digests=source_basis, source_versions=source_versions) if unique else []
        if len(originals) != len(unique):
            raise WorkspaceProblem("One or more saved findings have no original source.")
        original_by_unit = dict(zip(unique, originals, strict=True))
        prepared = {"full_text_synthesis_input": receipt, "passes": [], "evidence": []}
        outcomes = {cursor: [cursor, reason] for cursor, reason in receipt["outcomes"]}
        receipt["outcomes"] = list(outcomes.values())
        evidence_by_token = {}
        for candidate in candidates:
            source = original_by_unit[(candidate["document_id"], candidate["unit_ordinal"])]
            locator = candidate["locator"]
            if any(source.get(key) != locator.get(key) for key in ("matter_id", "document_id", "source_version_id", "support_token", "excerpt_digest", "chunk_id", "unit_number", "location")):
                raise WorkspaceProblem("A resolved original no longer matches its full-text locator.")
            if len(source["excerpt"]) != candidate["text_chars"] or len(source["excerpt"]) > ADMISSION["original_characters"]:
                raise WorkspaceProblem("An original exceeds the admitted full-text character limit or changed length.")
            if hashlib.sha256(source["excerpt"].encode()).hexdigest() != source["excerpt_digest"]:
                raise WorkspaceProblem("A resolved original has stale extraction digest metadata.")
            token, cursor = source["support_token"], candidate["cursor"]
            text = _admitted_finding_text(candidate, source)
            if text is None:
                outcomes[cursor][1] = "unsupported_finding"
                continue
            step = {"full_text_cursor": cursor, "finding_key": candidate["finding_key"],
                    "status": "supported", "text": text, "query": f"Saved full-text finding {cursor}",
                    "candidate_sources": 1,
                    "answer": {"answerable": True, "introduction": "", "missing_information": "", "limitation": None,
                               "claims": [{"text": text, "citations": [{key: source[key] for key in ("source_name", "location", "evidence_kind", "support_token")}]}]}}
            new_original = token not in evidence_by_token
            prepared["passes"].append(step)
            if new_original:
                prepared["evidence"].append(source)
            # Reserve room for fixed receipt fields added below. Whole findings
            # are omitted; source text and rationale are never silently sliced.
            if encoded_bytes(prepared) + 4_096 > ADMISSION["input_bytes"]:
                prepared["passes"].pop()
                if new_original:
                    prepared["evidence"].pop()
                outcomes[cursor][1] = "input_byte_limit"
            else:
                evidence_by_token[token] = source
                outcomes[cursor][1] = "admitted"
        receipt["counts"] = {"candidate_findings": len(outcomes), **dict(Counter(item[1] for item in outcomes.values()))}
        receipt["partial"] = bool(any(item[1] != "admitted" for item in outcomes.values()) or receipt["coverage"]["has_gaps"] or not prepared["passes"])
        receipt["input_digest"] = _input_digest(prepared)
        validate_prepared(prepared)
        return prepared

    def run(self, question, prepared, checkpoint, boundary, saved=None, **kwargs):
        receipt = validate_prepared(prepared)
        if question != receipt["question"]:
            raise WorkspaceProblem("Full-text synthesis must use the selected review's exact criterion.")
        if self.generator is None:
            raise RuntimeError("No synthesis generator was supplied.")
        boundary()
        return run_synthesis(question, prepared["passes"], prepared["evidence"], self.generator,
                             checkpoint, boundary, deepcopy(saved), **kwargs)
