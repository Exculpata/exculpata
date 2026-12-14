"""Validate and export every-source review decisions, preserving the original support."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_PRODUCT, LEGACY_STEM
import csv
import io
import json
import re
from typing import Mapping, Sequence
from .branding import PRODUCT_NAME
from .export_contracts import (
    CSV_MEDIA_TYPE, ExportArtifact, ExportBlock, ExportProblem, JSON_MEDIA_TYPE,
    MAX_READABLE_REVIEW_DECISIONS, MAX_WORKFLOW_EXPORT_BYTES,
)
from .store_records import (
    MatterRecord, ReviewCriterionRecord, ReviewCriterionVersionRecord, ReviewDecisionRecord,
    ReviewRunRecord, SourceCatalogRecord,
)
from .export_rendering import (
    _now, safe_file_stem, _plain, _staff_label, _source_excerpt, _csv_safe, _artifact,
)
from .saved_notices import review_rejection_notice
from .legacy_names import name_value
from .evidence_contracts import UNVALIDATED_MODEL_LABEL


_PORTABLE_REVIEW_METRICS = (
    "sample_total",
    "reviewed_total",
    "adjudicated_total",
    "uncertain_total",
    "unscored_total",
    "true_positive",
    "false_positive",
    "false_negative",
    "true_negative",
    "precision",
    "recall",
    "elusion",
    "richness",
    "error_rate",
)


def _portable_review_citation(value: object) -> dict[str, str] | None:
    """Whitelist the fields needed to resolve exported every-source support."""

    if not isinstance(value, Mapping):
        return None
    citation = {
        "source_name": _plain(value.get("source_name")),
        "location": _plain(value.get("location")),
        "excerpt": _source_excerpt(value.get("excerpt")),
    }
    if not citation["source_name"] or not citation["location"]:
        return None
    return citation


def _portable_review_citations(values: object) -> tuple[dict[str, str], ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return ()
    return tuple(
        citation
        for value in values
        if (citation := _portable_review_citation(value)) is not None
    )


def _review_citation_text(citation: Mapping[str, str]) -> str:
    return " — ".join(
        part
        for part in (
            citation.get("source_name", ""),
            citation.get("location", ""),
            _plain(citation.get("excerpt", "")),
        )
        if part
    )


def _validate_review_export_scope(
    matter: MatterRecord,
    criterion: ReviewCriterionRecord,
    version: ReviewCriterionVersionRecord,
    run: ReviewRunRecord,
    decisions: Sequence[ReviewDecisionRecord],
    *, frozen_text_sources: Sequence[SourceCatalogRecord] | None = None,
) -> None:
    if (
        criterion.matter_id != matter.matter_id
        or version.matter_id != matter.matter_id
        or run.matter_id != matter.matter_id
        or version.criterion_id != criterion.criterion_id
        or run.criterion_id != criterion.criterion_id
        or run.criterion_version_id != version.criterion_version_id
    ):
        raise ExportProblem("The source check crossed a matter boundary.")
    frozen = {}
    for source in frozen_text_sources or ():
        if source.matter_id != matter.matter_id or source.document_id in frozen:
            raise ExportProblem("The frozen text-review source catalog could not be resolved.")
        frozen[source.document_id] = source
    for item in decisions:
        if item.matter_id != matter.matter_id or item.run_id != run.run_id:
            raise ExportProblem("The source check crossed a matter boundary.")
        if item.machine_decision == "included" and not item.citations:
            raise ExportProblem(
                "An included source-check decision has no exact source support."
            )
        for citation in item.citations:
            if not isinstance(citation, Mapping):
                raise ExportProblem("A source-check citation is invalid.")
            source_name = _plain(citation.get("source_name"))
            location = _plain(citation.get("location"))
            excerpt = _plain(citation.get("excerpt"))
            support_token = _plain(citation.get("support_token"))
            excerpt_digest = _plain(citation.get("excerpt_digest"))
            chunk_id = _plain(citation.get("chunk_id"))
            unit_number = citation.get("unit_number")
            evidence_kind = _plain(citation.get("evidence_kind"))
            if (
                not source_name
                or not location
                or (not excerpt and frozen_text_sources is None)
                or not re.fullmatch(r"[0-9a-f]{40}", support_token)
                or not re.fullmatch(r"[0-9a-f]{64}", excerpt_digest)
                or not chunk_id
                or isinstance(unit_number, bool)
                or not isinstance(unit_number, int)
                or unit_number < 1
                or evidence_kind not in {"document", "transcript"}
            ):
                raise ExportProblem(
                    "A source-check citation does not have an exact location."
                )
            if frozen_text_sources is not None:
                source = frozen.get(item.document_id)
                if (source is None or source.source_state != "ready"
                        or source.version_id != item.source_version_id
                        or source.display_name != item.source_name
                        or source.content_basis_digest != item.source_basis_digest
                        or citation.get("locator_kind") != "text_unit"
                        or type(citation.get("unit_ordinal")) is not int
                        or citation["unit_ordinal"] < 1
                        or not re.fullmatch(r"[0-9a-f]{64}", _plain(citation.get("unit_digest")))
                        or excerpt or not item.error_message):
                    raise ExportProblem("A saved text-review location does not match the frozen source catalog.")
            if (
                _plain(citation.get("matter_id")) != matter.matter_id
                or _plain(citation.get("document_id")) != item.document_id
                or _plain(citation.get("source_version_id"))
                != item.source_version_id
                or source_name != item.source_name
            ):
                raise ExportProblem("A source-check citation did not match its source.")


def export_full_review(
    matter: MatterRecord,
    criterion: ReviewCriterionRecord,
    version: ReviewCriterionVersionRecord,
    run: ReviewRunRecord,
    decisions: Sequence[ReviewDecisionRecord],
    metrics: Mapping[str, object],
    format_name: str,
    *,
    exported_at: str | None = None,
    frozen_text_sources: Sequence[SourceCatalogRecord] | None = None,
) -> ExportArtifact:
    """Export a frozen every-source check without portable internal identifiers."""

    model_notice = UNVALIDATED_MODEL_LABEL
    created = exported_at or _now()
    _validate_review_export_scope(matter, criterion, version, run, decisions,
        frozen_text_sources=frozen_text_sources)
    stem = safe_file_stem(f"{matter.display_name}-{criterion.title}-source-check")
    if format_name == "csv":
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(
            (
                "Ordinal", "Source", "Type", f"{LEGACY_PRODUCT} label", "Rationale",
                "Cited support", "Needs attention", "Validation sample",
                "Staff decision", "Staff note", "Reviewed at",
            )
        )
        for item in decisions:
            citations = _portable_review_citations(item.citations)
            writer.writerow(
                (
                    item.ordinal,
                    _csv_safe(item.source_name),
                    _csv_safe(item.source_kind),
                    _staff_label(item.machine_decision),
                    _csv_safe(model_notice + ": " + review_rejection_notice(item.rationale)),
                    _csv_safe(
                        "; ".join(_review_citation_text(citation) for citation in citations)
                    ),
                    _csv_safe(review_rejection_notice(item.error_message)),
                    "yes" if item.validation_sample else "no",
                    _staff_label(item.human_decision),
                    _csv_safe(item.human_note),
                    item.reviewed_at or "",
                )
            )
        body = ("\ufeff" + output.getvalue()).encode("utf-8")
        if len(body) > MAX_WORKFLOW_EXPORT_BYTES:
            raise ExportProblem("This review is too large to export as one CSV file.")
        return ExportArtifact(body, CSV_MEDIA_TYPE, stem + ".csv")
    if format_name == "json":
        body = json.dumps(
            {
                "schema": name_value("format_source_check_v1"),
                "product": f"{LEGACY_PRODUCT}",
                "exported_at": created,
                "model_notice": model_notice,
                "matter": {"name": matter.display_name},
                "criterion": {
                    "title": criterion.title,
                    "version": version.version_number,
                    "instructions": version.instructions,
                    "include_guidance": version.include_guidance,
                    "exclude_guidance": version.exclude_guidance,
                },
                "check": {
                    "scope": "Every source"
                    if run.run_kind == "full"
                    else "Representative sample",
                    "status": _staff_label(run.state),
                    "snapshot_count": run.snapshot_count,
                    "reviewed_count": run.reviewed_count,
                    "included_count": run.included_count,
                    "excluded_count": run.excluded_count,
                    "attention_count": run.attention_count,
                    "created_at": run.created_at,
                    "finished_at": run.finished_at,
                },
                "validation_metrics": {
                    key: metrics.get(key) for key in _PORTABLE_REVIEW_METRICS
                },
                "decisions": [
                    {
                        "ordinal": item.ordinal,
                        "source_name": item.source_name,
                        "source_kind": item.source_kind,
                        f"{LEGACY_STEM}_label": _staff_label(item.machine_decision),
                        "rationale": review_rejection_notice(item.rationale),
                        "citations": _portable_review_citations(item.citations),
                        "attention_note": review_rejection_notice(item.error_message),
                        "validation_sample": bool(item.validation_sample),
                        "staff_decision": _staff_label(item.human_decision),
                        "staff_note": item.human_note,
                        "reviewed_at": item.reviewed_at,
                    }
                    for item in decisions
                ],
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        if len(body) > MAX_WORKFLOW_EXPORT_BYTES:
            raise ExportProblem("This review is too large to export as one JSON file.")
        return ExportArtifact(body, JSON_MEDIA_TYPE, stem + ".json")
    blocks: list[ExportBlock] = [
        ExportBlock(criterion.title, "title"),
        ExportBlock(model_notice, "note"),
        ExportBlock(matter.display_name, "subtitle"),
        ExportBlock(
            f"Every-source check v{version.version_number} exported from {PRODUCT_NAME} at {created}.",
            "metadata",
        ),
        ExportBlock("Saved criterion", "heading1"),
        ExportBlock(version.instructions),
        ExportBlock("Check totals", "heading1"),
        ExportBlock(f"Frozen searchable population: {run.snapshot_count:,}", "bullet"),
        ExportBlock(f"Included: {run.included_count:,}", "bullet"),
        ExportBlock(f"Not identified: {run.excluded_count:,}", "bullet"),
        ExportBlock(f"Needs attention: {run.attention_count:,}", "bullet"),
        ExportBlock("Human validation", "heading1"),
        ExportBlock(
            f"{metrics.get('reviewed_total', 0)} of {metrics.get('sample_total', 0)} sampled decisions reviewed.",
            "normal",
        ),
    ]
    for label, key in (
        ("Precision", "precision"), ("Recall", "recall"),
        ("Elusion", "elusion"), ("Richness", "richness"), ("Error rate", "error_rate"),
    ):
        value = metrics.get(key)
        blocks.append(
            ExportBlock(f"{label}: {'not yet defined' if value is None else f'{float(value):.1%}'}", "bullet")
        )
    blocks.append(ExportBlock("Source decisions", "heading1"))
    readable_decisions = decisions[:MAX_READABLE_REVIEW_DECISIONS]
    if len(decisions) > len(readable_decisions):
        blocks.append(
            ExportBlock(
                f"This readable summary includes the first {len(readable_decisions):,} of "
                f"{len(decisions):,} source decisions. Use the complete CSV or JSON export "
                "for the full every-source ledger.",
                "note",
            )
        )
    for item in readable_decisions:
        blocks.append(
            ExportBlock(
                f"{item.ordinal}. {item.source_name} — {item.machine_decision.replace('_', ' ').title()}",
                "heading1",
            )
        )
        if item.rationale:
            blocks.append(ExportBlock(review_rejection_notice(item.rationale)))
        if item.human_decision:
            blocks.append(
                ExportBlock(
                    f"Human validation: {item.human_decision.replace('_', ' ').title()}"
                    + (f" — {item.human_note}" if item.human_note else ""),
                    "note",
                )
            )
        for citation in item.citations:
            portable_citation = _portable_review_citation(citation)
            if portable_citation is None:
                continue
            blocks.append(
                ExportBlock(
                    f"Source: {_review_citation_text(portable_citation)}",
                    "citation",
                )
            )
    blocks.append(
        ExportBlock(
            "Exculpata labels do not replace attorney or reviewer judgment. Preserve the criterion version, validate a representative sample, and verify source support.",
            "footer",
        )
    )
    return _artifact(tuple(blocks), stem=stem, format_name=format_name, created_at=created)
