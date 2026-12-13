"""Final work-product preparation under the existing matter response lease."""
from __future__ import annotations

from .app_context import auth_context, response_lease_matter, transfer_matter_response_lease
from .app_context import query_url as _query_url
import json
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from typing import Mapping, Sequence
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from .text_review_repository import FullTextReviewLedger
from .full_text_review import iter_text_export, review_export_snapshot
from .media_evidence import export_media_summary, export_transcript, transcript_processing_notices
from .evidence_contracts import format_timestamp
from .intake_receipts import IntakeReceipts
from .intake_receipt_exports import export_intake_receipt
from .upload_contracts import is_media_type
from .store_records import (
    MatterRecord, NotebookItemRecord, NotebookReferenceRecord, SourceCatalogRecord, WorkspaceProblem,
)
from .export_contracts import ExportArtifact, ExportProblem, MAX_BUNDLE_UNCOMPRESSED_BYTES
from .full_review_exports import export_full_review
from .work_product_exports import export_matter_bundle

from .source_roles import export_source_inventory

MAX_FINAL_BUNDLE_LEDGER_ITEMS = 500
MAX_FINAL_BUNDLE_REPORTS = 500
MAX_FINAL_BUNDLE_REPORT_ROWS = 10_000
MAX_FINAL_BUNDLE_REPORT_BYTES = 32 * 1024 * 1024


def export_media_work_product(
    workspace,
    matter: MatterRecord,
    catalog: Sequence[SourceCatalogRecord],
) -> tuple[dict[str, object], ...]:
    exports: list[dict[str, object]] = []
    prepared_bytes = 0
    for document in catalog:
        if not is_media_type(document.media_type):
            continue
        transcript = workspace.media_transcript(
            matter.matter_id, document.document_id, document.version_id
        )
        if transcript is None:
            continue
        segments = workspace.transcript_segments(
            matter.matter_id, document.document_id, document.version_id
        )
        clips = workspace.media_clips(
            matter.matter_id, document.document_id, document.version_id
        )
        summary = workspace.media_summary(
            matter.matter_id, document.document_id, document.version_id
        )
        summary_markdown = None
        summary_coverage: Mapping[str, object] | None = None
        if summary is not None and summary.state == "ready":
            try:
                summary_markdown = export_media_summary(
                    document.display_name, summary, segments, "markdown"
                ).body
                coverage = summary.payload.get("coverage")
                if isinstance(coverage, Mapping):
                    summary_coverage = dict(coverage)
            except ValueError:
                summary_markdown = None
                summary_coverage = None
        markdown = export_transcript(
            document.display_name, segments, "markdown", notices=transcript_processing_notices(transcript)
        ).body
        srt = export_transcript(document.display_name, segments, "srt").body
        json_body = export_transcript(
            document.display_name, segments, "json", notices=transcript_processing_notices(transcript)
        ).body
        projected_bytes = prepared_bytes + sum(
            len(body)
            for body in (markdown, srt, json_body, summary_markdown or b"")
        )
        if projected_bytes > MAX_BUNDLE_UNCOMPRESSED_BYTES:
            raise ExportProblem(
                "This bundle is too large to prepare at once. Export transcripts individually."
            )
        exports.append(
            {
                "matter_id": matter.matter_id,
                "source_name": document.display_name,
                "source_kind": "Video" if document.has_video else "Audio",
                "review_state": transcript.review_state,
                "segment_count": len(segments),
                "markdown": markdown,
                "srt": srt,
                "json": json_body,
                "summary_markdown": summary_markdown,
                "summary_coverage": summary_coverage,
                "clips": [
                    {
                        "title": clip.title,
                        "start": format_timestamp(
                            clip.start_ms, include_millis=True
                        ).replace(",", "."),
                        "end": format_timestamp(
                            clip.end_ms, include_millis=True
                        ).replace(",", "."),
                        "created_at": clip.created_at,
                    }
                    for clip in clips
                ],
            }
        )
        prepared_bytes = projected_bytes
    return tuple(exports)

def notebook_export_entries(
    workspace,
    matter: MatterRecord,
    actor_id: str,
    *,
    item_id: str | None = None,
    include_dismissed: bool = True,
    administrator_override: bool = False,
) -> tuple[tuple[NotebookItemRecord, tuple[NotebookReferenceRecord, ...]], ...]:
    items = (
        (
            workspace.notebook_item(
                matter.matter_id,
                actor_id,
                item_id,
                administrator_override=administrator_override,
            ),
        )
        if item_id is not None
        else workspace.all_notebook_items(
            matter.matter_id,
            actor_id,
            include_dismissed=include_dismissed,
            administrator_override=administrator_override,
        )
    )
    return tuple(
        (
            item,
            workspace.notebook_references(
                matter.matter_id,
                actor_id,
                item.item_id,
                administrator_override=administrator_override,
            ),
        )
        for item in items
    )


def install_bundle_routes(
    app, *, workspace, templates, audit, base_context, download_response,
    require_matter_bundle_response_lease, freeze_sources, export_reports, export_research,
    hydrate_decisions, current_model_notice,
):
    """Use exactly the same scoped preparation for readiness and the final download."""
    def prepare_matter_work_product(
        request: Request, slug: str, *, report_issues: list[dict[str, str]] | None = None,
    ) -> ExportArtifact:
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            read_actor_id = context.principal_id
            source_catalog = workspace.source_catalog_for_export(
                matter.matter_id,
                read_actor_id,
                administrator_override=administrator_override,
            )
            lifecycle = workspace.matter_lifecycle(matter.matter_id)
            frozen_source_catalog: tuple[SourceCatalogRecord, ...] | None = None
            if lifecycle.state == "purge_failed":
                freeze_sources(
                    matter, lifecycle, source_catalog
                )
                frozen_source_catalog = source_catalog
            conversations = tuple(
                (
                    conversation,
                    workspace.messages(
                        matter.matter_id, conversation.conversation_id
                    ),
                )
                for conversation in workspace.conversations(matter.matter_id)
            )
            additional_work_product: list[dict[str, object]] = []
            additional_work_product_bytes = 0
            saved_report_files: list[dict[str, object]] = []
            exported_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

            def add_work_product(
                *, kind: str, path: str, artifact: ExportArtifact
            ) -> None:
                nonlocal additional_work_product_bytes
                projected = additional_work_product_bytes + len(artifact.body)
                if projected > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                    raise ExportProblem(
                        "This bundle is too large to prepare at once. Export completed work individually."
                    )
                additional_work_product.append(
                    {"kind": kind, "path": path, "body": artifact.body}
                )
                additional_work_product_bytes = projected

            saved_reports = workspace.reports_for_final_bundle(
                matter.matter_id,
                read_actor_id,
                maximum=MAX_FINAL_BUNDLE_REPORTS,
                maximum_rows=MAX_FINAL_BUNDLE_REPORT_ROWS,
                maximum_bytes=MAX_FINAL_BUNDLE_REPORT_BYTES,
                administrator_override=administrator_override,
            )
            for report, sections in saved_reports:
                files: dict[str, object] = {
                    "matter_id": matter.matter_id,
                    "title": report.title,
                    "status": report.status,
                    "section_count": len(sections),
                    "updated_at": report.updated_at,
                }
                formats = ("markdown", "docx")
                try:
                    report_artifacts = export_reports(
                        matter, report, sections, formats,
                        frozen_source_catalog=frozen_source_catalog,
                        exported_at=exported_at,
                    )
                except ExportProblem as exc:
                    if report_issues is None:
                        raise
                    report_issues.append({
                        "title": report.title,
                        "url": "" if frozen_source_catalog is not None else _query_url(
                            f"/matters/{matter.slug}/reports", report=report.report_id,
                            error="This Report needs attention before export. Review its source support and saved work."),
                        "message": str(exc),
                    })
                    continue
                for format_name, report_artifact in zip(formats, report_artifacts, strict=True):
                    additional_work_product_bytes += len(report_artifact.body)
                    if additional_work_product_bytes > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                        raise ExportProblem(
                            "No complete bundle was created because it is too large. "
                            "Download Reports individually before closing this matter."
                        )
                    files[format_name] = report_artifact.body
                saved_report_files.append(files)

            if report_issues:
                raise ExportProblem("Review the listed Reports, then check the complete bundle again.")

            research_jobs = workspace.succeeded_research_jobs_for_final_bundle(
                matter.matter_id,
                read_actor_id,
                maximum=MAX_FINAL_BUNDLE_LEDGER_ITEMS,
                administrator_override=administrator_override,
            )
            if len(research_jobs) > MAX_FINAL_BUNDLE_LEDGER_ITEMS:
                raise ExportProblem(
                    "No final bundle was created because this matter has more than "
                    f"{MAX_FINAL_BUNDLE_LEDGER_ITEMS:,} completed investigation "
                    "ledgers and omitting saved work is not permitted."
                )
            review_runs = workspace.review_runs_for_final_bundle(
                matter.matter_id,
                read_actor_id,
                maximum=MAX_FINAL_BUNDLE_LEDGER_ITEMS,
                administrator_override=administrator_override,
            )
            if len(review_runs) > MAX_FINAL_BUNDLE_LEDGER_ITEMS:
                raise ExportProblem(
                    "No final bundle was created because this matter has more than "
                    f"{MAX_FINAL_BUNDLE_LEDGER_ITEMS:,} every-source check "
                    "ledgers and omitting saved work is not permitted."
                )

            for index, research_job in enumerate(research_jobs, 1):
                for format_name in ("markdown", "json"):
                    research_artifact = export_research(
                        matter,
                        research_job,
                        format_name,
                        frozen_source_catalog=frozen_source_catalog,
                    )
                    add_work_product(
                        kind="investigation",
                        path=(
                            f"investigations/{index:03d}-"
                            f"{research_artifact.filename}"
                        ),
                        artifact=research_artifact,
                    )
            for index, review_run in enumerate(review_runs, 1):
                with review_export_snapshot(workspace, matter.matter_id, read_actor_id,
                        review_run.run_id, administrator_override=administrator_override) as snapshot:
                    review_run = workspace.review_run(matter.matter_id, read_actor_id,
                        review_run.run_id, administrator_override=administrator_override, _snapshot=snapshot)
                    if FullTextReviewLedger(workspace).enabled(review_run.run_id):
                        text_body = bytearray()
                        with closing(iter_text_export(workspace, matter.matter_id, read_actor_id, review_run.run_id,
                                administrator_override=administrator_override, _snapshot=snapshot)) as text_stream:
                            for fragment in text_stream:
                                if additional_work_product_bytes + len(text_body) + len(fragment) > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                                    raise ExportProblem("No complete bundle was created. Download the full-text ledger separately before closing this matter.")
                                text_body.extend(fragment)
                        add_work_product(kind="full_text_review", path=f"source-checks/{index:03d}-full-text-ledger.json",
                            artifact=ExportArtifact(body=bytes(text_body), media_type="application/json", filename="full-text-ledger.json"))
                    criterion = workspace.review_criterion(
                        matter.matter_id, review_run.criterion_id, _snapshot=snapshot
                    )
                    version = workspace.review_criterion_version(
                        matter.matter_id, review_run.criterion_version_id, _snapshot=snapshot
                    )
                    decisions = workspace.review_decisions_for_export(
                        matter.matter_id,
                        read_actor_id,
                        review_run.run_id,
                        administrator_override=administrator_override, _snapshot=snapshot,
                    )
                    metrics = workspace.review_validation_metrics(
                        matter.matter_id,
                        read_actor_id,
                        review_run.run_id,
                        administrator_override=administrator_override, _snapshot=snapshot,
                    )
                    if frozen_source_catalog is None:
                        decisions = hydrate_decisions(matter, review_run, decisions)
                    elif FullTextReviewLedger(workspace).enabled(review_run.run_id):
                        # Failed-close recovery must not reopen quarantined source state.
                        # Preserve saved locators and labels without claiming live support.
                        decisions = tuple(replace(item,
                            citations=tuple({**value, "excerpt": ""} for value in item.citations),
                            error_message=" ".join(filter(None, (item.error_message,
                                "Supporting text is unavailable because sources are quarantined after a failed close. "
                                "Saved locations remain in this export and the complete full-text ledger."))))
                            if item.citations else item for item in decisions)
                    for format_name in ("csv", "json"):
                        review_artifact = export_full_review(
                            matter,
                            criterion,
                            version,
                            review_run,
                            decisions,
                            metrics,
                            format_name,
                            frozen_text_sources=frozen_source_catalog if FullTextReviewLedger(workspace).enabled(review_run.run_id) else None,
                        )
                        add_work_product(
                            kind="source_check",
                            path=(
                                f"source-checks/{index:03d}-"
                                f"{review_artifact.filename}"
                            ),
                            artifact=review_artifact,
                        )
            for index, receipt in enumerate(IntakeReceipts(workspace).export(
                matter.matter_id, read_actor_id, administrator_override=administrator_override
            ), 1):
                for format_name in ("markdown", "csv", "json"):
                    receipt_artifact = export_intake_receipt(
                        receipt, format_name,
                        model_notice=current_model_notice(),
                    )
                    add_work_product(kind="intake_receipt", path=f"intake/{index:03d}-{receipt_artifact.filename}", artifact=receipt_artifact)
            repository = workspace.entity_repository(export_read=True, administrator_override=administrator_override)
            with repository.transaction(matter.matter_id, read_actor_id):
                add_work_product(kind="entity_discovery", path="entities/discovery.json",
                    artifact=ExportArtifact(body=json.dumps(repository.discovery_export(matter.matter_id), indent=2).encode("utf-8"),
                        media_type="application/json", filename="discovery.json"))
                for index, record in enumerate(repository.export_records(matter.matter_id), 1):
                    add_work_product(kind="entity", path=f"entities/{index:03d}-entity.json",
                        artifact=ExportArtifact(body=json.dumps(record, indent=2).encode("utf-8"),
                            media_type="application/json", filename="entity.json"))
            repository = workspace.assertion_repository(export_read=True, administrator_override=administrator_override)
            from .assertion_exports import qualified_payload
            model_notice = current_model_notice()
            with repository.transaction(matter.matter_id, read_actor_id):
                for index, record in enumerate(repository.export_records(matter.matter_id), 1):
                    add_work_product(kind="assertion", path=f"assertions/{index:04d}-assertion.json",
                        artifact=ExportArtifact(body=json.dumps(qualified_payload(record, model_notice), indent=2).encode("utf-8"),
                            media_type="application/json", filename="assertion.json"))
            from .matter_context_exports import add_context_exports
            add_context_exports(workspace, matter.matter_id, read_actor_id,
                                administrator_override, add_work_product, model_notice=model_notice)
            artifact = export_matter_bundle(
                matter,
                conversations,
                export_source_inventory(source_catalog),
                notebook_export_entries(
                    workspace, matter,
                    read_actor_id,
                    administrator_override=administrator_override,
                ),
                export_media_work_product(workspace, matter, source_catalog),
                additional_work_product,
                saved_reports=saved_report_files,
                exported_at=exported_at,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        return artifact

    @app.get(
        "/matters/{slug}/export-readiness",
        dependencies=[Depends(require_matter_bundle_response_lease)],
    )
    def check_matter_export(request: Request, slug: str):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        inspected_at = datetime.now(timezone.utc)
        report_issues: list[dict[str, str]] = []
        ready = False
        problem = ""
        try:
            # Exercise the same bounded formatting and packaging checks. The
            # temporary in-memory artifact is discarded, never saved or sent.
            prepare_matter_work_product(request, slug, report_issues=report_issues)
            ready = True
        except (ExportProblem, WorkspaceProblem) as exc:
            problem = str(exc)
        try:
            workspace._authorize_export_read(
                matter.matter_id, context.principal_id,
                administrator_override=(
                    getattr(request.state, "administrator_matter_override", None) == matter.matter_id
                ),
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        result = {
            "ready": ready,
            "inspected_at": inspected_at.isoformat().replace("+00:00", "Z"),
            "problem": problem,
            "reports": report_issues,
            "download_url": f"/matters/{matter.slug}/export",
        }
        audit(request, "work_product.export_check", "success", context=context, matter=matter,
            details={"state": "complete" if ready else "attention", "count": len(report_issues)})
        if "application/json" in request.headers.get("accept", ""):
            response = JSONResponse(result, headers={"Cache-Control": "no-store"})
        else:
            recovering_close = workspace.matter_lifecycle(matter.matter_id).state == "purge_failed"
            response = templates.TemplateResponse(request=request, name="workbench_export_readiness.html",
                context={**base_context(request, matter), "matter": matter, "check": result,
                    "inspected_at_label": inspected_at.strftime("%b %d, %Y at %H:%M UTC"),
                    "recovering_close": recovering_close,
                    "return_url": f"/matters/{matter.slug}/" + ("close" if recovering_close else "work-product"),
                    "return_label": "Return to close matter" if recovering_close else "Case file"},
                headers={"Cache-Control": "no-store"})
        return transfer_matter_response_lease(request, response)

    @app.get(
        "/matters/{slug}/export",
        dependencies=[Depends(require_matter_bundle_response_lease)],
    )
    def download_matter_work_product(request: Request, slug: str):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        administrator_override = (
            getattr(request.state, "administrator_matter_override", None) == matter.matter_id
        )
        try:
            artifact = prepare_matter_work_product(request, slug)
        except (ExportProblem, WorkspaceProblem) as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "work_product.export",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={
                "kind": "matter",
                "format": "zip",
                **({"role": "administrator"} if administrator_override else {}),
            },
        )
        return download_response(request, artifact)

    return prepare_matter_work_product
