"""Investigation exports bound to their evidence ledger and saved synthesis receipts."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_PRODUCT
import hashlib
import json
import re
from typing import Mapping
from .saved_notices import (
    GENERATED_REVIEW_NOTICE, answer_introduction, answer_limitation, modality_coverage_notice,
    research_content, rejected_answer_notice,
)
from .model_export_notes import append_model_notes, apply_model_fields
from .branding import PRODUCT_NAME
from .export_contracts import (
    ExportArtifact, ExportBlock, ExportProblem, JSON_MEDIA_TYPE, MAX_EXPORT_TEXT_CHARS,
)
from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
from .store_records import MatterRecord, ResearchJobRecord, is_full_text_synthesis
from .export_rendering import _now, safe_file_stem, _plain, _source_excerpt, _artifact


def _validate_research_export_scope(
    matter: MatterRecord,
    job: ResearchJobRecord,
    result: Mapping[str, object],
) -> None:
    """Bind every derived investigation citation to its matter evidence ledger."""

    if job.matter_id != matter.matter_id:
        raise ExportProblem("Investigation export crossed a matter boundary.")
    if is_full_text_synthesis(job.plan, job.result) or is_full_text_synthesis(job.plan, result):
        from .synthesis_input import validate_job_input, input_notice
        try:
            receipt = validate_job_input(job, result)
            if result.get("coverage", {}).get("notice") != input_notice(receipt):
                raise ValueError("The full-text synthesis no longer matches its frozen review basis.")
        except (ValueError, KeyError, TypeError) as exc:
            raise ExportProblem("The full-text synthesis provenance or omission receipt is invalid.") from exc
    evidence = result.get("evidence")
    if not isinstance(evidence, list):
        raise ExportProblem("The investigation evidence ledger is invalid.")
    ledger: dict[str, Mapping[str, object]] = {}
    for item in evidence:
        if not isinstance(item, Mapping):
            raise ExportProblem("The investigation evidence ledger is invalid.")
        matter_id = _plain(item.get("matter_id"))
        token = _plain(item.get("support_token"))
        excerpt_value = item.get("excerpt")
        excerpt = excerpt_value if isinstance(excerpt_value, str) else ""
        excerpt_digest = _plain(item.get("excerpt_digest"))
        chunk_id = _plain(item.get("chunk_id"))
        unit_number = item.get("unit_number")
        line_start = item.get("line_start")
        line_end = item.get("line_end")
        required = (
            _plain(item.get("document_id")),
            _plain(item.get("source_version_id")),
            _plain(item.get("source_name")),
            _plain(item.get("location")),
            _plain(excerpt),
            _plain(item.get("evidence_kind")),
        )
        if matter_id != matter.matter_id:
            raise ExportProblem("Investigation export crossed a matter boundary.")
        optional_lines_are_valid = all(
            value is None
            or (
                isinstance(value, int)
                and not isinstance(value, bool)
                and value >= 0
            )
            for value in (line_start, line_end)
        )
        line_range_is_valid = (
            (line_start is None and line_end is None)
            or (
                line_start is not None
                and line_end is not None
                and line_end >= line_start
            )
        )
        if (
            not re.fullmatch(r"[0-9a-f]{40}", token)
            or not all(required)
            or token in ledger
            or not re.fullmatch(r"[0-9a-f]{64}", excerpt_digest)
            or excerpt_digest != hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
            or not chunk_id
            or isinstance(unit_number, bool)
            or not isinstance(unit_number, int)
            or unit_number < 1
            or not optional_lines_are_valid
            or not line_range_is_valid
        ):
            raise ExportProblem("The investigation evidence ledger is invalid.")
        if required[-1] not in {"document", "transcript"}:
            raise ExportProblem("The investigation evidence ledger is invalid.")
        ledger[token] = item

    if job.plan.get("planner_version") == 1:
        from .search_proposals import initial_query, validate_proposal
        source_text = {token: str(source["excerpt"]) for token, source in ledger.items()}
        seed_pending = True
        admitted_passages = 0
        for step in result.get("passes", []):
            if not isinstance(step, Mapping):
                raise ExportProblem("The investigation search record is invalid.")
            outcome = step.get("retrieval_outcome")
            hits = step.get("hit_count")
            selected = step.get("selected_passages")
            new_evidence = step.get("new_evidence")
            candidates = step.get("candidate_passages")
            candidate_sources = step.get("candidate_sources")
            analyzed = step.get("analyzed_units")
            counts = (selected, new_evidence, candidates, candidate_sources, analyzed)
            valid = all(type(value) is int and value >= 0 for value in counts)
            if (not valid or not isinstance(outcome, str) or not isinstance(step.get("status"), str)
                    or selected != new_evidence or analyzed > selected or candidate_sources > candidates):
                raise ExportProblem("The investigation search outcome counters are invalid.")
            if outcome == "unavailable":
                valid = (hits is None and candidates == selected == candidate_sources == 0
                         and step.get("status") == "retrieval_unavailable" and "answer" not in step)
            elif type(hits) is int and hits >= 0 and candidates == hits and selected <= hits:
                valid = (
                    (outcome == "zero_hits" and hits == selected == 0 and step.get("status") == "gap" and "answer" not in step)
                    or (outcome == "no_new_evidence" and hits > 0 and selected == 0 and step.get("status") == "duplicate" and "answer" not in step)
                    or (outcome == "new_evidence" and hits >= selected > 0
                        and step.get("status") in {"supported", "gap", "needs_review"})
                )
                valid = valid and (candidate_sources > 0 if hits else candidate_sources == 0)
            else:
                valid = False
            if not valid:
                raise ExportProblem("The investigation search outcome counters are invalid.")
            admitted_passages += new_evidence
            if seed_pending:
                if (step.get("query") != initial_query(job.question)
                        or step.get("reason") != "Initial reviewer question."
                        or step.get("motivating_support_token") or step.get("anchor")):
                    raise ExportProblem("The initial investigation search does not match its question.")
                seed_pending = (step.get("retrieval_outcome") == "unavailable"
                                and step.get("status") == "retrieval_unavailable"
                                and step.get("hit_count") is None
                                and step.get("selected_passages") == 0)
            elif validate_proposal({"query": step.get("query"), "anchor": step.get("anchor"),
                                    "reason": step.get("reason"), "support_token": step.get("motivating_support_token")}, source_text) is None:
                raise ExportProblem("An investigation search has no matching source-backed reason.")
        if admitted_passages != len(ledger):
            raise ExportProblem("The investigation search counts do not match its evidence ledger.")
        for proposal in result.get("pending_searches", []):
            if validate_proposal(proposal, source_text) is None:
                raise ExportProblem("An investigation proposal has no matching source-backed reason.")

    def validate_citation(value: object) -> None:
        if not isinstance(value, Mapping):
            raise ExportProblem("An investigation citation is invalid.")
        token = _plain(value.get("support_token"))
        source_name = _plain(value.get("source_name"))
        location = _plain(value.get("location"))
        evidence_kind = _plain(value.get("evidence_kind"))
        source = ledger.get(token)
        if (
            source is None
            or not source_name
            or not location
            or not evidence_kind
            or source_name != _plain(source.get("source_name"))
            or location != _plain(source.get("location"))
            or evidence_kind != _plain(source.get("evidence_kind"))
        ):
            raise ExportProblem(
                "An investigation citation did not match its evidence ledger."
            )
        for key in ("matter_id", "document_id", "source_version_id"):
            supplied = value.get(key)
            if supplied not in (None, "") and _plain(supplied) != _plain(source.get(key)):
                raise ExportProblem(
                    "An investigation citation did not match its evidence ledger."
                )
        supplied_excerpt = value.get("excerpt")
        if supplied_excerpt not in (None, "") and supplied_excerpt != source.get("excerpt"):
            raise ExportProblem(
                "An investigation citation did not match its evidence ledger."
            )

    def validate_citation_list(value: object) -> int:
        if not isinstance(value, list):
            raise ExportProblem("Investigation citations are invalid.")
        for citation in value:
            validate_citation(citation)
        return len(value)

    def validate_answer(value: object) -> tuple[int, str]:
        if not isinstance(value, Mapping):
            raise ExportProblem("The investigation answer is invalid.")
        if not isinstance(value.get("answerable"), bool):
            raise ExportProblem("The investigation answer is invalid.")
        introduction = value.get("introduction", "")
        missing_information = value.get("missing_information", "")
        if not isinstance(introduction, str) or not isinstance(
            missing_information, str
        ):
            raise ExportProblem("The investigation answer is invalid.")
        citation_count = 0
        claims = value.get("claims", [])
        if not isinstance(claims, list):
            raise ExportProblem("The investigation answer is invalid.")
        claim_texts: list[str] = []
        for claim in claims:
            if not isinstance(claim, Mapping) or not isinstance(
                claim.get("text", ""), str
            ):
                raise ExportProblem("The investigation answer is invalid.")
            claim_texts.append(str(claim.get("text", "")))
            citation_count += validate_citation_list(claim.get("citations", []))
        limitation = value.get("limitation")
        limitation_text = ""
        if limitation is not None:
            if not isinstance(limitation, Mapping) or not isinstance(
                limitation.get("text", ""), str
            ):
                raise ExportProblem("The investigation answer is invalid.")
            limitation_text = str(limitation.get("text", ""))
            citation_count += validate_citation_list(
                limitation.get("citations", [])
            )
        if "source_matches" in value:
            citation_count += validate_citation_list(value.get("source_matches"))
        if value.get("answerable") and citation_count == 0:
            raise ExportProblem("The investigation answer has no exact source support.")
        if value.get("answerable"):
            parts = [introduction, *claim_texts]
            if limitation is not None:
                parts.append(f"Limitation: {limitation_text}")
            answer_text = "\n".join(part for part in parts if part)
        else:
            answer_text = missing_information or introduction
        return citation_count, answer_text

    answer = result.get("answer")
    if answer is None:
        raise ExportProblem("The investigation answer is invalid.")
    _answer_citations, answer_text = validate_answer(answer)
    if result.get("summary") != answer_text:
        raise ExportProblem(
            "The investigation synthesis does not match its saved answer."
        )
    hierarchy = result.get("hierarchical_synthesis")
    if hierarchy is not None or job.plan.get("synthesis_version") == 1:
        from .synthesis_receipts import validate_state, synthesis_answer
        try:
            validate_state(hierarchy, result.get("passes", []), evidence, final=True)
            expected = synthesis_answer(hierarchy, evidence)
            if result["answer"].get("evidence_notice", "") != expected.evidence_notice:
                raise ValueError("The synthesis lost its evidence caution.")
            if result.get("summary") != expected.text:
                raise ValueError("Final synthesis differs from its saved matter sections.")
            actual_claims = result["answer"]["claims"]
            if len(actual_claims) != len(expected.claims):
                raise ValueError("Final claims differ from the synthesis checkpoint.")
            for actual, claim in zip(actual_claims, expected.claims, strict=True):
                tokens = [evidence[int(identifier[1:]) - 1]["support_token"] for identifier in claim.evidence_ids]
                if actual["text"] != claim.text or [item["support_token"] for item in actual["citations"]] != tokens:
                    raise ValueError("Final claim lost its intermediate-to-original support.")
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise ExportProblem("The hierarchical synthesis provenance is invalid.") from exc
    passes = result.get("passes", [])
    if not isinstance(passes, list):
        raise ExportProblem("The investigation findings are invalid.")
    for item in passes:
        if not isinstance(item, Mapping):
            raise ExportProblem("The investigation findings are invalid.")
        citation_count = 0
        if "answer" in item:
            answer_citations, pass_text = validate_answer(item.get("answer"))
            citation_count += answer_citations
            if item.get("text") != pass_text:
                raise ExportProblem(
                    "An investigation finding does not match its saved answer."
                )
        else:
            expected_text = {
                "gap": "No searchable passage matched this part of the research plan.",
                "duplicate": "No new passage was selected from this search.",
                "retrieval_unavailable": "Retrieval was unavailable; this search does not establish zero hits.",
                "needs_review": (
                    "Potential passages were found, but this research step did not "
                    "produce a source-verified finding."
                ),
            }.get(item.get("status"))
            if expected_text is None or item.get("text") != expected_text:
                raise ExportProblem(
                    "An investigation finding does not match its verified result."
                )
        if "citations" in item:
            citation_count += validate_citation_list(item.get("citations"))
        if item.get("status") == "supported" and citation_count == 0:
            raise ExportProblem(
                "An investigation finding has no exact source support."
            )


def validate_research_basis(matter: MatterRecord, job: ResearchJobRecord) -> None:
    """Check saved findings and summary against the exact ledger before reuse."""
    _validate_research_export_scope(matter, job, job.result)


def export_research(
    matter: MatterRecord,
    job: ResearchJobRecord,
    format_name: str,
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
) -> ExportArtifact:
    """Export one durable research run with its evidence and coverage ledger."""

    created = exported_at or _now()
    stem = safe_file_stem(f"{matter.display_name}-{job.title}-investigation")
    result = dict(job.result)
    _validate_research_export_scope(matter, job, result)
    if format_name == "json":
        def mapping_items(value: object) -> tuple[Mapping[str, object], ...]:
            if not isinstance(value, list):
                return ()
            return tuple(item for item in value if isinstance(item, Mapping))

        def safe_citation(value: object) -> dict[str, object] | None:
            if not isinstance(value, Mapping):
                return None
            source_name = _plain(value.get("source_name"))
            location = _plain(value.get("location"))
            if not source_name or not location:
                return None
            kind = _plain(value.get("evidence_kind")).casefold()
            citation: dict[str, object] = {
                "source": source_name,
                "location": location,
                "source_type": "Spoken" if kind == "transcript" else "Written",
            }
            excerpt = _source_excerpt(value.get("excerpt"))
            if excerpt:
                citation["excerpt"] = excerpt
            if "hierarchical_synthesis" in result:
                original = next((item for item in result["evidence"]
                                 if item["support_token"] == value.get("support_token")), None)
                if original is not None:
                    # Portable identity joins claims to the exported source ledger,
                    # without exporting an application action token or route.
                    identity = json.dumps({key: original[key] for key in (
                        "document_id", "source_version_id", "chunk_id", "unit_number",
                        "line_start", "line_end", "excerpt_digest", "evidence_kind")}, sort_keys=True)
                    citation["citation_id"] = "citation-" + hashlib.sha256(identity.encode()).hexdigest()
                    citation["version"] = original["source_version_id"]
            return citation

        safe_answer: dict[str, object] = {}
        answer = result.get("answer")
        if isinstance(answer, Mapping):
            claims: list[dict[str, object]] = []
            for claim in mapping_items(answer.get("claims")):
                sources = tuple(
                    safe
                    for citation in mapping_items(claim.get("citations"))
                    if (safe := safe_citation(citation)) is not None
                )
                claims.append(
                    {
                        "text": _plain(claim.get("text")),
                        "sources": sources,
                    }
                )
            safe_answer = {
                "outcome": "Supported" if answer.get("answerable") else "Not supported",
                "introduction": answer_introduction(_plain(answer.get("introduction"))),
                "claims": claims,
                "missing_information": _plain(rejected_answer_notice(answer.get("missing_information"))) if answer.get("answerable") is False else _plain(answer.get("missing_information")),
                "evidence_notice": _plain(answer.get("evidence_notice")),
            }
            apply_model_fields(safe_answer, answer)
            limitation = answer.get("limitation")
            if isinstance(limitation, Mapping):
                safe_answer["limitation"] = {
                    "text": _plain(answer_limitation(answer)),
                    "sources": tuple(
                        safe
                        for citation in mapping_items(limitation.get("citations"))
                        if (safe := safe_citation(citation)) is not None
                    ),
                }
            modality = answer.get("modality_coverage")
            if isinstance(modality, Mapping):
                safe_answer["requested_source_coverage"] = {
                    "result": "Complete"
                    if modality.get("mode") == "complete"
                    else "Partial",
                    "notice": _plain(modality_coverage_notice(modality.get("notice"))),
                }

        coverage = result.get("coverage")
        safe_coverage: dict[str, object] = {}
        if isinstance(coverage, Mapping):
            safe_coverage = {
                "focused_searches": int(coverage.get("search_pass_count") or 0),
                "passages_considered": int(
                    coverage.get("candidate_passage_count") or 0
                ),
                "supporting_passages": int(
                    coverage.get("evidence_passage_count") or 0
                ),
                "supporting_sources": int(
                    coverage.get("evidence_source_count") or 0
                ),
                "scope": "One frozen full-text review" if coverage.get("scope") == "full_text_run" else "Selected source set"
                if coverage.get("scope") == "source_set"
                else "All searchable sources",
                "notice": _plain(coverage.get("notice")),
            }
        findings = []
        def motivating_source(token):
            return next((safe_citation(source) for source in mapping_items(result.get("evidence"))
                         if token and source.get("support_token") == token), None)

        for item in mapping_items(result.get("passes")):
            findings.append(
                {
                    "search": _plain(item.get("query")),
                    "reason": _plain(item.get("reason")),
                    "retrieval_outcome": _plain(item.get("retrieval_outcome")),
                    "hit_count": item.get("hit_count"),
                    "selected_passages": item.get("selected_passages"),
                    "motivating_source": motivating_source(item.get("motivating_support_token")),
                    "status": _plain(item.get("status")).replace("_", " ").title(),
                    "finding": _plain(research_content(item.get("text"), item.get("answer"))),
                }
            )
        supporting_sources = tuple(
            safe
            for citation in mapping_items(result.get("evidence"))
            if (safe := safe_citation(citation)) is not None
        )
        hierarchy = result.get("hierarchical_synthesis")
        safe_hierarchy = None
        if isinstance(hierarchy, Mapping):
            from .synthesis_receipts import portable_hierarchy
            safe_hierarchy = portable_hierarchy(hierarchy, result["evidence"], safe_citation)
        body = json.dumps(
            {
                "product": f"{LEGACY_PRODUCT}",
                "exported_at": created,
                "matter": {"name": matter.display_name},
                **({"presentation_notice": presentation_notice} if presentation_notice else {}),
                "investigation": {
                    "review_notice": GENERATED_REVIEW_NOTICE,
                    "title": job.title,
                    "question": job.question,
                    "status": job.state.replace("_", " ").title(),
                    "created_at": job.created_at,
                    "finished_at": job.finished_at,
                    "synthesis": _plain(research_content(result.get("summary"), result.get("answer"))),
                    "answer": safe_answer,
                    "coverage": safe_coverage,
                    "review_budget": job.review_budget,
                    "review_budget_description": job.review_budget_description,
                    **({"hierarchical_synthesis": safe_hierarchy} if safe_hierarchy is not None else {}),
                    **({"full_text_synthesis_input": result["full_text_synthesis_input"]}
                       if "full_text_synthesis_input" in result else {}),
                    "findings": findings,
                    "unsearched_proposals": [
                        {"search": _plain(item.get("query")), "reason": _plain(item.get("reason")),
                         "motivating_source": motivating_source(item.get("support_token"))}
                        for item in mapping_items(result.get("pending_searches"))
                    ],
                    "supporting_sources": supporting_sources,
                },
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        if len(body) > MAX_EXPORT_TEXT_CHARS:
            raise ExportProblem("This research run is too large to export as one JSON file.")
        return ExportArtifact(body, JSON_MEDIA_TYPE, stem + ".json")
    blocks: list[ExportBlock] = [
        ExportBlock(job.title, "title"),
        ExportBlock(matter.display_name, "subtitle"),
        ExportBlock(f"Investigation exported from {PRODUCT_NAME} at {created}.", "metadata"),
        ExportBlock("Research question", "heading1"),
        ExportBlock(job.question),
    ]
    blocks.append(ExportBlock(job.review_budget_description, "note"))
    if presentation_notice:
        blocks.append(ExportBlock(presentation_notice, "note"))
    if "full_text_synthesis_input" in result:
        from .synthesis_input import input_notice
        receipt = result["full_text_synthesis_input"]
        blocks.append(ExportBlock("Frozen full-text review input", "heading1"))
        blocks.append(ExportBlock(input_notice(receipt), "note"))
        blocks.append(ExportBlock(f"Review {receipt['run_id']} · criterion version {receipt['criterion_version_id']}", "metadata"))
        blocks.append(ExportBlock(f"Input version {receipt['version']} · snapshot {receipt['snapshot_digest']} · human decision revision {receipt['decision_revision_digest']}", "metadata"))
        blocks.append(ExportBlock(receipt["human_decisions"]["notice"], "note"))
        blocks.append(ExportBlock("Complete input receipt", "heading2"))
        blocks.append(ExportBlock(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2), "metadata"))
    summary = _plain(research_content(result.get("summary"), result.get("answer")))
    if summary:
        blocks.extend((
            ExportBlock("Generated synthesis · needs review", "heading1"),
            ExportBlock(GENERATED_REVIEW_NOTICE, "note"),
            ExportBlock(summary),
        ))
        append_model_notes(blocks, result.get("answer"), ExportBlock)
    evidence_notice = _plain((result.get("answer") or {}).get("evidence_notice"))
    if evidence_notice:
        blocks.append(ExportBlock(evidence_notice, "note"))
    modality = (result.get("answer") or {}).get("modality_coverage")
    if isinstance(modality, Mapping):
        notice = _plain(modality_coverage_notice(modality.get("notice")))
        if notice:
            blocks.append(ExportBlock(f"Requested source coverage: {notice}", "note"))
    hierarchy = result.get("hierarchical_synthesis")
    if isinstance(hierarchy, Mapping):
        from .synthesis_receipts import synthesis_notice, LEGACY_FINDING_NOTICE
        blocks.append(ExportBlock("Synthesis checkpoints", "heading1"))
        blocks.append(ExportBlock(synthesis_notice(hierarchy), "note"))
        if hierarchy["version"] == 1:
            blocks.append(ExportBlock(LEGACY_FINDING_NOTICE, "note"))
        for level in ("issue", "matter"):
            for node in hierarchy[level]:
                blocks.append(ExportBlock(f"{level.title()} section {node['id']} — {node['state']}", "heading2"))
                if "omitted_parents" in node:
                    blocks.append(ExportBlock("Parent findings omitted or not confirmed retained: "
                        + (", ".join(node["omitted_parents"]) or "none"), "metadata"))
                for claim in node["claims"]:
                    blocks.append(ExportBlock(claim["text"]))
                    blocks.append(ExportBlock("Derived through: " + ", ".join(claim["parents"]), "metadata"))
                    for token in claim["support_tokens"]:
                        source = next(item for item in result["evidence"] if item["support_token"] == token)
                        blocks.append(ExportBlock(f"{source['source_name']} — {source['location']} (version {source['source_version_id']})", "citation"))
    coverage = result.get("coverage")
    if isinstance(coverage, Mapping):
        blocks.append(ExportBlock("Coverage", "heading1"))
        for label, key in (
            ("Search passes", "search_pass_count"),
            ("Passages considered", "candidate_passage_count"),
            ("Supporting passages", "evidence_passage_count"),
            ("Distinct evidence sources", "evidence_source_count"),
        ):
            blocks.append(ExportBlock(f"{label}: {coverage.get(key, 0)}", "bullet"))
        notice = _plain(coverage.get("notice"))
        if notice:
            blocks.append(ExportBlock(notice, "note"))
    passes = result.get("passes")
    if isinstance(passes, list):
        blocks.append(ExportBlock("Research findings", "heading1"))
        for index, item in enumerate(passes, 1):
            if not isinstance(item, Mapping):
                continue
            blocks.append(ExportBlock(f"{index}. {_plain(item.get('query'))}", "heading1"))
            if item.get("reason"):
                blocks.append(ExportBlock(_plain(item["reason"]), "note"))
            token = item.get("motivating_support_token")
            for source in result.get("evidence", []):
                if token and source.get("support_token") == token:
                    blocks.append(ExportBlock(f"Search motivated by: {_plain(source.get('source_name'))} — {_plain(source.get('location'))}", "citation"))
            blocks.append(ExportBlock(_plain(research_content(item.get("text"), item.get("answer"))) or "No supported finding.", "normal"))
    pending = result.get("pending_searches")
    if isinstance(pending, list) and pending:
        blocks.append(ExportBlock("Unsearched proposals", "heading1"))
        for item in pending:
            if not isinstance(item, Mapping):
                continue
            blocks.append(ExportBlock(_plain(item.get("query")), "heading2"))
            blocks.append(ExportBlock(_plain(item.get("reason")), "note"))
            for source in result.get("evidence", []):
                if source.get("support_token") == item.get("support_token"):
                    blocks.append(ExportBlock(f"Search motivated by: {_plain(source.get('source_name'))} — {_plain(source.get('location'))}", "citation"))
    evidence = result.get("evidence")
    if isinstance(evidence, list):
        blocks.append(ExportBlock("Supporting sources", "heading1"))
        for index, item in enumerate(evidence, 1):
            if not isinstance(item, Mapping):
                continue
            source = _plain(item.get("source_name"))
            location = _plain(item.get("location"))
            blocks.append(ExportBlock(f"{index}. {source} — {location}", "citation"))
            excerpt = _plain(item.get("excerpt"))
            if excerpt:
                blocks.append(ExportBlock(excerpt, "citation"))
    blocks.append(
        ExportBlock(
            "This investigation is limited to selected search passages; it did not check every source. Verify cited passages before relying on it.",
            "footer",
        )
    )
    return _artifact(tuple(blocks), stem=stem, format_name=format_name, created_at=created)
