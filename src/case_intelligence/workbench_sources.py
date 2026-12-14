"""Catalog projections, authorized source pages and playback views."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Mapping, Sequence
from .evidence_contracts import format_timestamp
from .source_admission import LOAD_FILE_COMPLETION_MESSAGE, is_stored_load_file
from .container_evidence import ARCHIVE_MEDIA_TYPES, ARCHIVE_NOTICE
from .discovery_formats import CATALOG_KINDS
from .upload_contracts import (
    DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE, MOBILE_MEDIA_TYPES, EMAIL_MEDIA_TYPES, IMAGE_MEDIA_TYPES, SPREADSHEET_MEDIA_TYPES, is_media_type,
)
from .pilot_records import PilotDocument, PilotStoreChange
from .pilot_uploads import PilotStore
from .retrieval_input import INPUT_BLOCKED_STAGE
from .store_records import MatterRecord
from .workbench_views import SourceRow, SourceLibraryPage, SourceReviewView, MediaReviewView


class SourceLibrary:
    @staticmethod
    def _kind(document: PilotDocument) -> str:
        if document.media_type in CATALOG_KINDS:
            return CATALOG_KINDS[document.media_type]
        if document.media_type == "application/pdf":
            return "PDF"
        if document.media_type == DOCX_MEDIA_TYPE:
            return "DOCX"
        if document.media_type in IMAGE_MEDIA_TYPES:
            return "IMAGE"
        if document.media_type in EMAIL_MEDIA_TYPES:
            return "EMAIL"
        if document.media_type in SPREADSHEET_MEDIA_TYPES:
            return "SPREADSHEET"
        if is_media_type(document.media_type):
            return "VIDEO" if document.has_video else "AUDIO"
        return "TXT"

    @staticmethod
    def _count_label(document: PilotDocument) -> str:
        if document.media_type == "application/pdf":
            count = document.page_count
            return f"{count} page{'s' if count != 1 else ''}" if count else "—"
        if document.media_type in {DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE, *MOBILE_MEDIA_TYPES.values()}:
            count = document.page_count
            return f"{count} section{'s' if count != 1 else ''}" if count else "—"
        if document.media_type in IMAGE_MEDIA_TYPES:
            count = document.page_count
            return f"{count} frame{'s' if count != 1 else ''}" if count else "—"
        if document.media_type in EMAIL_MEDIA_TYPES:
            count = document.page_count
            return f"{count} section{'s' if count != 1 else ''}" if count else "—"
        if document.media_type in SPREADSHEET_MEDIA_TYPES:
            count = document.page_count
            return f"{count} section{'s' if count != 1 else ''}" if count else "—"
        if is_media_type(document.media_type):
            if not document.duration_ms:
                return "—"
            return format_timestamp(document.duration_ms)
        count = document.page_count
        return f"{count} line{'s' if count != 1 else ''}" if count else "—"

    def _ensure_source_organizations(self, matter: MatterRecord, store: PilotStore) -> None:
        self.workspace.reconcile_source_organizations(
            matter.matter_id,
            tuple(
                (
                    document.document_id,
                    document.origin,
                    document.relative_path or document.display_name,
                )
                for document in store.documents.values()
            ),
        )

    def _sync_source_catalog(
        self, matter: MatterRecord, documents: Sequence[PilotDocument]
    ) -> None:
        self.workspace.replace_source_catalog(
            matter.matter_id,
            tuple(self._source_catalog_projection(document) for document in documents),
        )

    def _apply_source_store_change(
        self,
        matter: MatterRecord,
        change: PilotStoreChange,
        *,
        reconcile_organizations: bool = False,
    ) -> None:
        if change.upserted:
            if reconcile_organizations:
                self.workspace.reconcile_source_organizations(
                    matter.matter_id,
                    tuple(
                        (
                            document.document_id,
                            document.origin,
                            document.relative_path or document.display_name,
                        )
                        for document in change.upserted
                    ),
                )
            self.workspace.upsert_source_catalog(
                matter.matter_id,
                tuple(
                    self._source_catalog_projection(document)
                    for document in change.upserted
                ),
            )
            if self.automatic_discovery is not None and any(
                document.state == "ready" for document in change.upserted
            ):
                self.automatic_discovery.wake(matter.matter_id)
        if change.removed_document_ids:
            self.workspace.delete_source_catalog(
                matter.matter_id, change.removed_document_ids
            )
        self.artifact_inspection.changed(matter.matter_id, change)

    def _source_catalog_projection(
        self, document: PilotDocument
    ) -> Mapping[str, object]:
        state_label, tone = self._source_state(document)
        return {
            "document_id": document.document_id,
            "version_id": document.version_id,
            "action_token": PilotStore.action_token(document),
            "display_name": document.display_name,
            "relative_path": document.relative_path or document.display_name,
            "media_type": document.media_type,
            "kind": "TXT" if document.media_type in CATALOG_KINDS else self._kind(document),
            "source_state": document.state,
            "tone": tone,
            "state_label": state_label,
            "count_label": self._count_label(document),
            "processing_stage": document.processing_stage,
            "completed_units": document.completed_units,
            "total_units": document.total_units,
            "page_count": document.page_count,
            "duration_ms": document.duration_ms,
            "byte_size": document.size,
            "source_sha256": document.digest,
            "origin": document.origin,
            "retryable": document.state in {"failed", "needs_ocr"} and document.processing_stage != INPUT_BLOCKED_STAGE,
            "removable": document.state not in {"queued", "processing"},
            "has_video": bool(document.has_video),
            "content_basis_digest": self._document_content_basis(document),
        }

    @staticmethod
    def _document_content_basis(document: PilotDocument) -> str:
        digest = hashlib.sha256()
        digest.update(('{"source_version":' + json.dumps(document.version_id) + ',"units":[').encode())
        for ordinal, unit in enumerate(document.iter_parsed_units()):
            if ordinal:
                digest.update(b',')
            digest.update(json.dumps({
                "number": unit.number, "digest": unit.excerpt_digest,
                "line_start": unit.line_start, "line_end": unit.line_end,
                "start_ms": unit.start_ms, "end_ms": unit.end_ms,
            }, separators=(",", ":"), sort_keys=True).encode())
        digest.update(b']}')
        return digest.hexdigest()

    @staticmethod
    def _source_state(document: PilotDocument) -> tuple[str, str]:
        if document.state == "ready":
            if document.media_type in ARCHIVE_MEDIA_TYPES.values():
                return ARCHIVE_NOTICE, "attention"
            if is_stored_load_file(document.origin, document.media_type, document.display_name):
                return LOAD_FILE_COMPLETION_MESSAGE, "attention"
            if document.media_type == "application/pdf" and document.message:
                return document.message, "ready"
            if "remain unreadable" in document.message or "no searchable text" in document.message:
                return document.message, "ready"
            return "Searchable", "ready"
        if document.state in {"queued", "processing"}:
            progress = ""
            if document.total_units:
                progress = (
                    f" · {document.completed_units}%"
                    if is_media_type(document.media_type)
                    else f" · {document.completed_units} of {document.total_units}"
                )
            return (document.processing_stage or "Processing") + progress, "processing"
        if document.state == "failed":
            return document.message, "attention"
        if document.state == "needs_ocr":
            return "Needs attention — scanned pages could not be read", "attention"
        return document.message or "Needs attention", "attention"

    def _source_rows(self, matter: MatterRecord) -> tuple[SourceRow, ...]:
        store = self.source_store(matter)
        self._ensure_source_organizations(matter, store)
        organizations = {
            item.document_id: item
            for item in self.workspace.source_organizations(matter.matter_id)
        }
        collections = {
            item.collection_id: item
            for item in self.workspace.source_collections(matter.matter_id)
        }
        rows: list[SourceRow] = []
        for document in store.documents.values():
            organization = organizations.get(document.document_id)
            if organization is None:
                raise RuntimeError("source organization reconciliation failed")
            collection = collections.get(organization.collection_id or "")
            state, tone = self._source_state(document)
            rows.append(
                SourceRow(
                    document.document_id,
                    document.display_name,
                    organization.relative_path,
                    self._kind(document),
                    state,
                    tone,
                    self._count_label(document),
                    store.action_token(document),
                    document.state in {"failed", "needs_ocr"} and document.processing_stage != INPUT_BLOCKED_STAGE,
                    document.state not in {"queued", "processing"},
                    organization.review_state,
                    organization.collection_id or "",
                    collection.name if collection is not None else "Unfiled",
                    organization.added_at,
                    document.size,
                    document.origin, source_role=organization.source_role,
                )
            )
        return tuple(rows)

    def sources(self, matter: MatterRecord) -> tuple[SourceRow, ...]:
        """Return the complete inventory for exports and bounded internal uses."""

        return self._source_rows(matter)

    @staticmethod
    def _catalog_source_row(item) -> SourceRow:
        """Project one catalog row without materializing a matter manifest."""

        return SourceRow(
            item.document_id, item.display_name, item.relative_path,
            CATALOG_KINDS.get(item.media_type, item.kind),
            item.state_label, item.tone, item.count_label,
            item.action_token, bool(item.retryable), bool(item.removable),
            item.review_state, item.collection_id, item.collection_name,
            item.added_at, item.byte_size,
            item.origin, item.byte_match_count, item.source_role,
        )

    def source_library(
        self,
        matter: MatterRecord,
        *,
        view: str = "overview",
        query: str = "",
        status: str = "",
        kind: str = "",
        review: str = "",
        collection_id: str = "",
        source_set_id: str = "",
        folder: str = "",
        same_content: str = "",
        matching_only: bool = False,
        sort: str = "newest",
        page: int = 1,
        page_size: int = 50,
    ) -> SourceLibraryPage:
        view_value = view if view in {"overview", "list"} else "overview"
        query_value = " ".join((query or "").split())[:240]
        query_key = query_value.casefold()
        status_value = status if status in {"", "ready", "processing", "attention"} else ""
        kind_value = (
            kind.upper()
            if kind.upper()
            in {
                "PDF", "DOCX", "PPTX", "MOBILE", "TXT",
                "AUDIO", "VIDEO", "IMAGE",
                "EMAIL", "SPREADSHEET", "ARCHIVE",
            }
            else ""
        )
        review_value = review if review in {"", "unreviewed", "reviewed", "flagged"} else ""
        sort_value = sort if sort in {"newest", "oldest", "name", "name_desc", "status"} else "newest"
        page_size_value = page_size if page_size in {25, 50, 100} else 50
        source_set_value = source_set_id.strip()
        if source_set_value:
            self.workspace.source_set(matter.matter_id, source_set_value)
        folder_value = self.workspace.source_folder_path(folder)
        collection_value = collection_id.strip()
        if collection_value:
            self.workspace.source_collection(matter.matter_id, collection_value)
        if view_value == "overview" and not any(
            (query_value, status_value, kind_value, review_value, collection_value, source_set_value, folder_value, same_content, matching_only)
        ):
            page_size_value = 8
        requested_page = max(int(page), 1)
        catalog = self.workspace.source_catalog_page(
            matter.matter_id,
            query_key=query_key,
            tone=status_value,
            kind=kind_value,
            review_state=review_value,
            collection_id=collection_value,
            source_set_id=source_set_value,
            folder=folder_value,
            same_content=same_content, matching_only=matching_only,
            sort=sort_value,
            limit=page_size_value,
            offset=(requested_page - 1) * page_size_value,
        )
        total = catalog.total
        total_pages = max(math.ceil(total / page_size_value), 1)
        page_value = min(requested_page, total_pages)
        start = (page_value - 1) * page_size_value
        if page_value != requested_page:
            catalog = self.workspace.source_catalog_page(
                matter.matter_id,
                query_key=query_key,
                tone=status_value,
                kind=kind_value,
                review_state=review_value,
                collection_id=collection_value,
                source_set_id=source_set_value,
                folder=folder_value,
                same_content=same_content, matching_only=matching_only,
                sort=sort_value,
                limit=page_size_value,
                offset=start,
            )
        items = tuple(self._catalog_source_row(item) for item in catalog.items)
        stats = dict(catalog.stats)
        type_counts = {
            file_kind: int(catalog.type_counts.get(file_kind, 0))
            for file_kind in (
                "PDF", "DOCX", "PPTX", "MOBILE", "TXT",
                "AUDIO", "VIDEO", "IMAGE",
                "EMAIL", "SPREADSHEET", "ARCHIVE",
            )
        }
        review_counts = {
            state: int(catalog.review_counts.get(state, 0))
            for state in ("unreviewed", "reviewed", "flagged")
        }
        return SourceLibraryPage(
            items,
            page_value,
            page_size_value,
            total,
            total_pages,
            start + 1 if total else 0,
            min(start + len(items), total),
            stats,
            type_counts,
            review_counts,
            view_value,
            query_value,
            status_value,
            kind_value,
            review_value,
            collection_value,
            source_set_value,
            sort_value,
            folder_value,
            same_content,
            matching_only,
            not same_content or self.workspace.source_byte_comparison_available(matter.matter_id, same_content),
        )

    def source_review(
        self, matter: MatterRecord, token: str, *, unit_number: int = 1
    ) -> SourceReviewView:
        store = self.source_store(matter)
        self._ensure_source_organizations(matter, store)
        document = store.get_by_action_token(token)
        row = self._catalog_source_row(
            self.workspace.source_catalog_record(matter.matter_id, document.document_id)
        )
        units = document.parsed_units() if document.state == "ready" else ()
        if units:
            index = min(max(unit_number, 1), len(units)) - 1
            unit = units[index]
            if document.media_type == "application/pdf":
                position = f"Page {unit.number} of {document.page_count or len(units)}"
            elif document.media_type == DOCX_MEDIA_TYPE:
                position = f"Section {unit.number} of {len(units)}"
            else:
                position = unit.location
        else:
            index = 0
            unit = None
            position = "Content is not searchable yet"

        def adjacent(target: int) -> str:
            if target < 0 or target >= len(units):
                return ""
            return f"/matters/{matter.slug}/sources/{token}?unit={target + 1}"

        embedded = ""
        if document.origin == "upload" and (
            document.media_type == "application/pdf"
            or document.media_type in IMAGE_MEDIA_TYPES
        ):
            embedded = f"/matters/{matter.slug}/sources/{token}/content"
            if unit is not None and document.media_type == "application/pdf":
                embedded += f"#page={unit.number}"
        return SourceReviewView(
            row,
            document,
            unit,
            index + 1,
            len(units),
            position,
            adjacent(index - 1),
            adjacent(index + 1),
            embedded,
        )

    def media_review(
        self,
        matter: MatterRecord,
        token: str,
        *,
        start_ms: int = 0,
        focus_segment_id: str = "",
    ) -> MediaReviewView:
        store = self.source_store(matter)
        self._ensure_source_organizations(matter, store)
        document = store.get_by_action_token(token)
        if not is_media_type(document.media_type):
            raise KeyError(token)
        if self.playback is not None and document.has_video:
            document = self.playback.ensure(matter, document)
        row = self._catalog_source_row(
            self.workspace.source_catalog_record(matter.matter_id, document.document_id)
        )
        job = self.workspace.media_job(
            matter.matter_id, document.document_id, document.version_id
        )
        transcript = self.workspace.media_transcript(
            matter.matter_id, document.document_id, document.version_id
        )
        summary = self.workspace.media_summary(
            matter.matter_id, document.document_id, document.version_id
        ) if transcript is not None else None
        segments = self.workspace.transcript_segments(
            matter.matter_id, document.document_id, document.version_id
        ) if transcript is not None else ()
        speakers = self.workspace.transcript_speakers(
            matter.matter_id, document.document_id, document.version_id
        ) if transcript is not None else ()
        clips = self.workspace.media_clips(
            matter.matter_id, document.document_id, document.version_id
        ) if transcript is not None else ()
        bounded_start = min(max(int(start_ms), 0), max(document.duration_ms - 1, 0))
        focus = focus_segment_id if any(
            item.segment_id == focus_segment_id for item in segments
        ) else ""
        return MediaReviewView(
            row=row,
            document=document,
            job=job,
            transcript=transcript,
            summary=summary,
            segments=segments,
            speakers=speakers,
            clips=clips,
            playback_href=f"/matters/{matter.slug}/sources/{token}/content",
            playback_media_type=(
                document.playback_media_type
                if document.playback_state in {"original", "ready"}
                and document.playback_media_type
                else document.media_type
            ),
            playback_is_compatible_copy=document.playback_state == "ready",
            player_kind="video" if document.has_video else "audio",
            start_ms=bounded_start,
            focus_segment_id=focus,
        )
