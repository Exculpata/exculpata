"""Compile and revalidate report materials and final work products."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, replace
from typing import Mapping, Sequence
from .answer_presentation import GENERATED_REVIEW_NOTICE, answer_content, rejected_answer_content
from .text_review_repository import FullTextReviewLedger
from .evidence_contracts import format_timestamp
from .upload_contracts import is_media_type
from .retrieval_candidates import Candidate
from .store_records import (
    MatterLifecycleRecord, MatterRecord, ReportCitationRecord, ReportRecord, ReportSectionRecord,
    ResearchJobRecord, SourceCatalogRecord, WorkspaceProblem, is_full_text_synthesis,
)
from .workflow_jobs import WorkflowFailure
from .export_contracts import ExportArtifact, ExportProblem
from .work_product_exports import export_report
from .research_exports import export_research, validate_research_basis
from .workbench_views import WorkbenchCitation
from .workbench_lifecycle import _MATTER_PURGE_ID


class ReportActions:
    def _report_citation_from_reference(
        self, matter: MatterRecord, reference
    ) -> dict[str, object]:
        document = self.source_store(matter).get(reference.document_id)
        return {
            "kind": "transcript" if is_media_type(document.media_type) else "source",
            "document_id": reference.document_id,
            "source_version_id": reference.source_version_id,
            "source_name": reference.source_name,
            "location": reference.location,
            "support_token": reference.support_token,
            "excerpt": reference.excerpt,
        }

    def add_notebook_item_to_report(
        self,
        matter: MatterRecord,
        actor_id: str,
        report_id: str,
        item_id: str,
        *, expected_status: str,
    ):
        item = self.workspace.notebook_item(matter.matter_id, actor_id, item_id)
        references = self.workspace.notebook_references(
            matter.matter_id, actor_id, item_id
        )
        details = "\n\n".join(
            value
            for value in (
                f"Date or time: {item.date_label}" if item.date_label else "",
                item.body,
                f"Review status when added: {item.status.replace('_', ' ')}.",
            )
            if value
        )
        return self.workspace.add_report_section(
            matter.matter_id,
            report_id,
            actor_id,
            expected_status=expected_status,
            heading=item.title,
            body=details,
            origin="notebook",
            origin_id=item.item_id,
            citations=tuple(
                self._report_citation_from_reference(matter, reference)
                for reference in references
            ),
        )

    def add_finding_to_report(
        self,
        matter: MatterRecord,
        actor_id: str,
        report_id: str,
        finding_id: str,
        *, expected_status: str,
    ):
        finding = next(
            (
                item
                for item in self.workspace.review_findings(matter.matter_id)
                if item.finding_id == finding_id
            ),
            None,
        )
        if finding is None:
            raise KeyError(finding_id)
        references = self.workspace.review_finding_references(
            matter.matter_id, finding_id
        )
        return self.workspace.add_report_section(
            matter.matter_id,
            report_id,
            actor_id,
            expected_status=expected_status,
            heading=finding.title,
            body=(
                finding.summary
                + "\n\nReview status when added: "
                + finding.status.replace("_", " ")
                + "."
            ),
            origin="finding",
            origin_id=finding.finding_id,
            citations=tuple(
                self._report_citation_from_reference(matter, reference)
                for reference in references
            ),
        )

    def add_media_clip_to_report(
        self,
        matter: MatterRecord,
        actor_id: str,
        report_id: str,
        clip_id: str,
        *, expected_status: str,
    ):
        clip = self.workspace.media_clip(matter.matter_id, clip_id)
        document = self.source_store(matter).get(clip.document_id)
        if document.version_id != clip.source_version_id or not is_media_type(
            document.media_type
        ):
            raise KeyError(clip_id)
        location = f"{format_timestamp(clip.start_ms)}–{format_timestamp(clip.end_ms)}"
        return self.workspace.add_report_section(
            matter.matter_id,
            report_id,
            actor_id,
            expected_status=expected_status,
            heading=clip.title,
            body=(
                "Selected recording segment. Play the cited timestamp and review the "
                "current transcript, speaker attribution, and surrounding media before use."
            ),
            origin="media_clip",
            origin_id=clip.clip_id,
            citations=(
                {
                    "kind": "media_clip",
                    "document_id": document.document_id,
                    "source_version_id": document.version_id,
                    "source_name": document.display_name,
                    "location": location,
                    "excerpt": "",
                    "media_clip_id": clip.clip_id,
                    "start_ms": clip.start_ms,
                    "end_ms": clip.end_ms,
                },
            ),
        )

    def export_report_work_product(
        self,
        matter: MatterRecord,
        report: ReportRecord,
        sections: Sequence[
            tuple[ReportSectionRecord, Sequence[ReportCitationRecord]]
        ],
        format_name: str,
        *,
        frozen_source_catalog: Sequence[SourceCatalogRecord] | None = None,
        exported_at: str | None = None,
    ) -> ExportArtifact:
        return self.export_report_work_products(
            matter, report, sections, (format_name,),
            frozen_source_catalog=frozen_source_catalog,
            exported_at=exported_at,
        )[0]

    def export_report_work_products(
        self,
        matter: MatterRecord,
        report: ReportRecord,
        sections: Sequence[
            tuple[ReportSectionRecord, Sequence[ReportCitationRecord]]
        ],
        format_names: Sequence[str],
        *,
        frozen_source_catalog: Sequence[SourceCatalogRecord] | None = None,
        exported_at: str | None = None,
    ) -> tuple[ExportArtifact, ...]:
        """Resolve citations once, then render formats inside the same boundary."""

        def render() -> tuple[ExportArtifact, ...]:
            return tuple(
                export_report(
                    matter, report, sections, format_name, exported_at=exported_at,
                    model_notice=str(getattr(getattr(self.generator, "client", None), "model_notice", "") or ""),
                )
                for format_name in format_names
            )

        if not any(citations for _section, citations in sections):
            return render()
        if frozen_source_catalog is not None:
            # Saved Report citations do not retain the full verification basis
            # available in investigation ledgers. Never reopen quarantined
            # processing state or claim these references have been revalidated.
            raise ExportProblem(
                "No complete bundle was created. Saved Report sources cannot be "
                "verified after closing was interrupted. Contact an administrator "
                "to restore source access before retrying the export."
            )
        store = self.source_store(matter)
        with store.mutation_guard():
            try:
                self._assert_current_report_section_citations(matter, (
                    {"citations": tuple(asdict(citation) for citation in citations if citation.kind in {"source", "transcript"})}
                    for _section, citations in sections
                ))
            except (WorkspaceProblem, KeyError, OSError, ValueError, RuntimeError) as exc:
                raise ExportProblem(
                    "A report citation no longer resolves to its saved source. "
                    "Open the Report to repair or remove unavailable source "
                    "support, then retry the export."
                ) from exc
            for _section, citations in sections:
                for citation in citations:
                    try:
                        if citation.kind in {"source", "transcript"}:
                            # Already checked in one source stream above.
                            continue
                        elif citation.kind == "media_clip":
                            clip = self.workspace.media_clip(
                                matter.matter_id, citation.media_clip_id
                            )
                            document = store.get(clip.document_id)
                            location = (
                                f"{format_timestamp(clip.start_ms)}–"
                                f"{format_timestamp(clip.end_ms)}"
                            )
                            if (
                                clip.document_id != citation.document_id
                                or clip.source_version_id
                                != citation.source_version_id
                                or clip.start_ms != citation.start_ms
                                or clip.end_ms != citation.end_ms
                                or document.version_id != citation.source_version_id
                                or document.display_name != citation.source_name
                                or location != citation.location
                            ):
                                raise KeyError(citation.citation_id)
                        else:
                            raise KeyError(citation.citation_id)
                    except KeyError as exc:
                        raise ExportProblem(
                            "A report citation no longer resolves to its saved source. "
                            "Open the Report to repair or remove unavailable source "
                            "support, then retry the export."
                        ) from exc
            return render()

    def _assert_current_research_ledger(self, matter: MatterRecord, job: ResearchJobRecord) -> None:
        """Caller holds source mutation guard; validate all copied investigation support."""
        validate_research_basis(matter, job)
        if is_full_text_synthesis(job.plan, job.result):
            try:
                self._validate_full_text_synthesis_sources(matter, job.result)
            except (WorkspaceProblem, WorkflowFailure, ValueError, KeyError, TypeError) as exc:
                raise ExportProblem("The frozen full-text synthesis sources are unavailable or changed.") from exc
            return
        raw_evidence = job.result.get("evidence")
        if not isinstance(raw_evidence, list):
            raise ExportProblem(
                "The investigation evidence ledger could not be resolved."
            )
        try:
            citations = tuple(
                self._workflow_citation(value)
                for value in raw_evidence
                if isinstance(value, Mapping)
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ExportProblem(
                "The investigation evidence ledger could not be resolved."
            ) from exc
        if len(citations) != len(raw_evidence) or any(
            self._current_workflow_citation(matter, citation) is None
            for citation in citations
        ):
            raise ExportProblem(
                "The investigation evidence ledger no longer resolves to its saved sources."
            )
        self._assert_current_payload_support(
            matter,
            job.result,
            failure=ExportProblem,
            message=(
                "The investigation evidence ledger no longer resolves to its "
                "saved sources."
            ),
        )

    def _resolve_full_text_report_support(self, matter, run, decision, *, citations=None):
        """Freeze full-text support for Report consumers; leave legacy runs alone."""
        from .full_text_review import resolve_text_report_citations
        if not FullTextReviewLedger(self.workspace).enabled(run.run_id):
            return None
        try:
            if (run.matter_id != matter.matter_id or decision.matter_id != matter.matter_id
                    or decision.run_id != run.run_id):
                raise WorkspaceProblem("The saved full-text decision does not belong to this Report's source run.")
            document = self.source_store(matter).get(decision.document_id)
            if document.display_name != decision.source_name:
                raise WorkspaceProblem("The frozen full-text source identity changed. Reopen the original check.")
            return resolve_text_report_citations(self, matter,
                decision.citations if citations is None else citations,
                source_basis_digests={decision.document_id: decision.source_basis_digest},
                source_versions={decision.document_id: decision.source_version_id})
        except WorkspaceProblem:
            raise
        except (WorkflowFailure, KeyError, OSError, ValueError, RuntimeError) as exc:
            message = str(exc) if isinstance(exc, WorkflowFailure) else "The frozen full-text source is unavailable or changed. Reopen the original check."
            raise WorkspaceProblem(message) from exc

    def _hydrate_full_text_export_decisions(self, matter, run, decisions):
        """Copy exact portable support without replacing compact persisted locators."""
        if not FullTextReviewLedger(self.workspace).enabled(run.run_id):
            return decisions
        from .full_text_review import resolve_text_export_citations
        from .export_contracts import MAX_WORKFLOW_EXPORT_BYTES
        remaining, hydrated = MAX_WORKFLOW_EXPORT_BYTES, []
        with self.source_store(matter).mutation_guard():
            for decision in decisions:
                if not decision.citations:
                    hydrated.append(decision)
                    continue
                try:
                    if (run.matter_id != matter.matter_id or decision.matter_id != matter.matter_id
                            or decision.run_id != run.run_id):
                        raise WorkflowFailure('The source check crossed a matter boundary.')
                    document = self.source_store(matter).get(decision.document_id)
                    if document.display_name != decision.source_name:
                        raise WorkflowFailure('The frozen source identity changed; no portable export was created.')
                    citations = resolve_text_export_citations(self, matter, decision.citations,
                        maximum_bytes=remaining,
                        source_basis_digests={decision.document_id: decision.source_basis_digest},
                        source_versions={decision.document_id: decision.source_version_id})
                    remaining -= sum(len(value['excerpt'].encode('utf-8')) for value in citations)
                    hydrated.append(replace(decision, citations=citations))
                except (WorkflowFailure, WorkspaceProblem, KeyError, OSError, ValueError, RuntimeError) as exc:
                    raise ExportProblem('The full-text source support is unavailable, changed, or exceeds the portable export limit. No partial export was created.') from exc
        return tuple(hydrated)

    def _assert_current_report_section_citations(self, matter, sections) -> None:
        """Validate exact copied passages with one stream per cited source."""
        store = self.source_store(matter)
        grouped = {}
        for section in sections:
            for value in section["citations"]:
                grouped.setdefault(str(value.get("document_id", "")), []).append(value)
        for document_id, pending in grouped.items():
            try:
                document = store.get(document_id)
            except KeyError as exc:
                raise WorkspaceProblem("A copied decision source is unavailable. Reopen the original check.") from exc
            if document.state != "ready":
                raise WorkspaceProblem("A copied decision citation no longer resolves. Repair or rerun the original source check.")
            # The optional streaming API is supplied by the full-text slice.
            # Older source stores remain supported without importing it.
            iterator = getattr(document, "iter_parsed_units", None)
            units = None
            try:
                units = iterator() if iterator is not None else iter(document.parsed_units())
                for ordinal, unit in enumerate(units, 1):
                    # Exhaustion validates the container's trailer and version.
                    # Once matched, drain without retaining or matching more units.
                    if not pending:
                        continue
                    candidate = self._candidate(matter, document, unit, ordinal)
                    tokens = self._support_tokens(candidate)
                    pending = [value for value in pending if not (
                        document.version_id == value.get("source_version_id")
                        and value.get("support_token") in tokens
                        and value.get("source_name") == document.display_name
                        and value.get("location") == candidate.citation
                        and value.get("excerpt") == unit.text
                        and value.get("kind") == ("transcript" if is_media_type(document.media_type) else "source"))]
            except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
                raise WorkspaceProblem(
                    "A copied decision source could not be fully read. Repair or rerun the original source check."
                ) from exc
            finally:
                close = getattr(units, "close", None)
                if close is not None:
                    close()
            if pending:
                raise WorkspaceProblem("A copied decision citation no longer resolves. Repair or rerun the original source check.")

    def export_research_work_product(
        self,
        matter: MatterRecord,
        job: ResearchJobRecord,
        format_name: str,
        *,
        frozen_source_catalog: Sequence[SourceCatalogRecord] | None = None,
    ) -> ExportArtifact:
        """Resolve a saved investigation ledger before rendering any result text."""

        if frozen_source_catalog is not None:
            if is_full_text_synthesis(job.plan, job.result):
                raise ExportProblem(
                    "The full-text synthesis cannot revalidate all frozen originals after closing was interrupted. "
                    "Restore source access before exporting this work."
                )
            self._assert_frozen_research_ledger(
                matter, job, frozen_source_catalog
            )
            return export_research(matter, job, format_name)

        store = self.source_store(matter)
        with store.mutation_guard():
            self._assert_current_research_ledger(matter, job)
            return export_research(matter, job, format_name)

    def _assert_frozen_research_ledger(
        self,
        matter: MatterRecord,
        job: ResearchJobRecord,
        source_catalog: Sequence[SourceCatalogRecord],
    ) -> None:
        """Verify a save-time-validated ledger after source storage is frozen."""

        catalog: dict[str, SourceCatalogRecord] = {}
        for source in source_catalog:
            if (
                source.matter_id != matter.matter_id
                or source.document_id in catalog
            ):
                raise ExportProblem(
                    "The frozen investigation source catalog could not be resolved."
                )
            catalog[source.document_id] = source
        raw_evidence = job.result.get("evidence")
        if not isinstance(raw_evidence, list) or any(
            not isinstance(value, Mapping) for value in raw_evidence
        ):
            raise ExportProblem(
                "The investigation evidence ledger could not be resolved."
            )
        try:
            citations = tuple(
                self._workflow_citation(value) for value in raw_evidence
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ExportProblem(
                "The investigation evidence ledger could not be resolved."
            ) from exc

        validated: dict[str, WorkbenchCitation] = {}
        for citation in citations:
            source = catalog.get(citation.document_id)
            expected_kind = (
                "transcript" if source is not None and is_media_type(source.media_type)
                else "document"
            )
            if (
                source is None
                or source.source_state != "ready"
                or citation.matter_id != matter.matter_id
                or source.version_id != citation.source_version_id
                or source.display_name != citation.source_name
                or citation.evidence_kind != expected_kind
                or citation.unit_number < 1
                or re.fullmatch(r"chunk-[1-9][0-9]*", citation.chunk_id) is None
                or citation.excerpt_digest
                != hashlib.sha256(citation.excerpt.encode("utf-8")).hexdigest()
            ):
                raise ExportProblem(
                    "The investigation evidence ledger no longer resolves to its frozen sources."
                )
            candidate = Candidate(
                matter.matter_id,
                citation.document_id,
                citation.chunk_id,
                citation.source_name,
                citation.unit_number,
                citation.excerpt,
                line_start=citation.line_start,
                line_end=citation.line_end,
                source_version_id=citation.source_version_id,
                excerpt_digest=citation.excerpt_digest,
                evidence_kind=citation.evidence_kind,
            )
            expected_href = (
                f"/matters/{matter.slug}?support={citation.support_token}"
                f"{'&play=1' if expected_kind == 'transcript' else ''}#support-pane"
            )
            if (
                citation.location != candidate.citation
                or citation.support_token not in self._support_tokens(candidate)
                or citation.href != expected_href
            ):
                raise ExportProblem(
                    "The investigation evidence ledger no longer resolves to its frozen sources."
                )
            prior = validated.get(citation.support_token)
            if prior is not None and prior != citation:
                raise ExportProblem(
                    "The investigation evidence ledger contains conflicting source support."
                )
            validated[citation.support_token] = citation

        stack = [job.result]
        while stack:
            value = stack.pop()
            if isinstance(value, Mapping):
                token_value = value.get("support_token")
                if token_value is not None:
                    citation = validated.get(str(token_value))
                    if citation is None:
                        raise ExportProblem(
                            "The investigation evidence ledger contains unresolved source support."
                        )
                    expected = self._workflow_citation_payload(citation)
                    if any(
                        key in value and value[key] != expected[key]
                        for key in expected
                    ):
                        raise ExportProblem(
                            "The investigation evidence ledger contains mismatched source support."
                        )
                stack.extend(value.values())
            elif isinstance(value, (list, tuple)):
                stack.extend(value)

    def assert_frozen_final_bundle_source_state(
        self,
        matter: MatterRecord,
        lifecycle: MatterLifecycleRecord,
        source_catalog: Sequence[SourceCatalogRecord],
    ) -> None:
        """Fail closed without opening or traversing a quarantined source tree."""

        purge_id = lifecycle.purge_id or ""
        if (
            lifecycle.state != "purge_failed"
            or _MATTER_PURGE_ID.fullmatch(purge_id) is None
            or lifecycle.source_count != len(source_catalog)
        ):
            raise ExportProblem(
                "The frozen source boundary for this final bundle could not be verified."
            )
        matter_root = self.storage.matters / matter.matter_id
        source_root = matter_root / "sources"
        quarantine = self.storage.purging / purge_id
        if (
            matter_root.is_symlink()
            or source_root.is_symlink()
            or quarantine.is_symlink()
        ):
            raise ExportProblem(
                "The frozen source boundary for this final bundle is unsafe."
            )
        source_present = source_root.exists()
        quarantine_present = quarantine.exists()
        if source_present and not source_root.is_dir():
            raise ExportProblem(
                "The frozen source boundary for this final bundle is unsafe."
            )
        if quarantine_present and not quarantine.is_dir():
            raise ExportProblem(
                "The frozen source boundary for this final bundle is unsafe."
            )
        if source_present and quarantine_present:
            raise ExportProblem(
                "The frozen source boundary has conflicting copies; no bundle was created."
            )
        if lifecycle.source_count and not (source_present or quarantine_present):
            raise ExportProblem(
                "The frozen sources are unavailable; no final bundle was created."
            )

    def add_answer_to_report(
        self,
        matter: MatterRecord,
        actor_id: str,
        report_id: str,
        conversation_id: str,
        message_id: str,
        *, expected_status: str,
    ):
        self.workspace.membership(matter.matter_id, actor_id)
        with self.source_store(matter).mutation_guard(), self.workspace._lock:
            self.workspace.membership(matter.matter_id, actor_id)
            return self._add_answer_to_report(matter, actor_id, report_id,
                conversation_id, message_id, expected_status=expected_status)

    def _add_answer_to_report(
        self,
        matter: MatterRecord,
        actor_id: str,
        report_id: str,
        conversation_id: str,
        message_id: str,
        *, expected_status: str,
    ):
        conversation = self.workspace.get_conversation(
            matter.matter_id, conversation_id
        )
        messages = self.workspace.messages(matter.matter_id, conversation_id)
        answer = next(
            (
                message
                for message in messages
                if message.message_id == message_id and message.role == "assistant"
            ),
            None,
        )
        if answer is None:
            raise KeyError(message_id)
        if answer.payload.get('recorded_context_job'):
            raise WorkspaceProblem('This answer has a context-supplied receipt. Export the answer with its receipt; Report copy cannot yet preserve that notice.')
        saved_citations = []
        payload = answer.payload
        claims = payload.get("claims")
        if isinstance(claims, list):
            for claim in claims:
                if not isinstance(claim, Mapping):
                    continue
                citations = claim.get("citations")
                if not isinstance(citations, list):
                    continue
                for citation in citations:
                    saved_citations.append(citation)
        source_limitation = (payload.get("source_limitation")
            if "source_limitation" in payload else
            payload.get("limitation") if not payload.get("verification_notice") else None)
        if isinstance(source_limitation, Mapping):
            limitation_citations = source_limitation.get("citations")
            if isinstance(limitation_citations, list):
                saved_citations.extend(limitation_citations)
        case_assistant = payload.get("case_assistant")
        if isinstance(case_assistant, Mapping):
            for receipt in case_assistant.get("receipts") or ():
                if isinstance(receipt, Mapping):
                    rcites = receipt.get("citations")
                    if not isinstance(rcites, list) or not rcites:
                        raise WorkspaceProblem("A saved calculation receipt lacks verifiable source citations.")
                    saved_citations.extend(rcites)
        references = self._saved_answer_references(matter, saved_citations)
        # Validate every supplied copy before deduplicating rendered passages.
        citations = tuple({value["support_token"]: value for value in references}.values())[:100]
        question = next(
            (
                item.content
                for item in reversed(messages[: messages.index(answer)])
                if item.role == "user"
            ),
            "",
        )
        body = answer.content
        if payload.get("kind") == "generated":
            introduction = payload.get("introduction")
            body = answer_content(body, introduction if isinstance(introduction, str) else "", payload)
            body = GENERATED_REVIEW_NOTICE + "\n\n" + body
        elif payload.get("kind") == "not-supported":
            body = rejected_answer_content(body, payload)
        if payload.get("case_assistant"):
            from .workbench_assistant import format_assistant_qualifications
            addendum = format_assistant_qualifications(payload)
            if addendum:
                body = f"{body}\n\n{addendum}".strip()
        return self.workspace.add_report_section(
            matter.matter_id,
            report_id,
            actor_id,
            expected_status=expected_status,
            heading=question[:200] or conversation.title,
            body=body,
            origin="answer",
            origin_id=answer.message_id,
            citations=citations,
        )
