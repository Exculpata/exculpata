"""Scoped ranked and exact retrieval, current-source checks and support tokens."""
from __future__ import annotations

from .app_context import query_url as _query_url
from .review_budget import DEFAULT_REVIEW_BUDGET, validate_primary_limit
import hashlib
import math
import re
from dataclasses import replace
from typing import Callable, Mapping, Sequence
from .answer_queries import MAX_SEARCH_CHARS, query_windows, search_windows
from .exact_search_results import ExactSearchChanged, ExactSearchPage
from .source_admission import LOAD_FILE_METADATA_STATUS
from .upload_contracts import DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE, is_media_type
from .pilot_records import PilotDocument, PilotUnit
from .pilot_uploads import PilotStore
from .retrieval_input import RetrievalUnavailable
from .retrieval_candidates import Candidate
from .hybrid_retrieval import (
    DeterministicEmbeddingAdapter, DeterministicReranker, HybridRetriever, InMemoryHybridBackend,
    PostgresHybridBackend,
)
from .review_ranking import (
    broad_summary_queries, classify_question, filter_broad_summary_evidence, prioritize_evidence_kinds,
)
from .store_records import MatterReadinessRecord, MatterRecord
from .workbench_exact import exact_page, scope_ids
from .workbench_views import WorkbenchCitation, SupportView


def _source_coverage(
    readiness: MatterReadinessRecord,
    *, changed_since_retrieval: bool = False,
) -> dict[str, object]:
    """Describe query-time coverage without exposing source identity or content."""

    excluded = max(0, readiness.total_count - readiness.searchable_count)
    partial = excluded > 0
    notice = ""
    if partial:
        source_word = "source" if excluded == 1 else "sources"
        need_word = "needs" if excluded == 1 else "need"
        excluded_word = "is" if excluded == 1 else "are"
        notice = (
            f"Searchable text is available for {readiness.searchable_count:,} of "
            f"{readiness.total_count:,} sources. {excluded:,} {source_word} "
            f"{need_word} attention and {excluded_word} excluded."
        )
    if partial and (readiness.playback_only_count or readiness.recording_review_count or readiness.stored_only_count):
        notice = (
            f"Searchable text is available for {readiness.searchable_count:,} of {readiness.total_count:,} sources. "
            f"{excluded:,} sources are not searchable and are excluded."
        )
    if partial and readiness.processing_count:
        processing = readiness.processing_count
        notice = (
            f"Searchable text is available for {readiness.searchable_count:,} of {readiness.total_count:,} sources. "
            f"{processing:,} source{' is' if processing == 1 else 's are'} still uploading or processing and excluded."
        )
        if readiness.attention_count:
            attention = readiness.attention_count
            notice += f" {attention:,} other source{' needs' if attention == 1 else 's need'} attention and cannot be searched."
    if partial and (readiness.playback_only_count or readiness.recording_review_count):
        notice += " Recordings without a transcript remain available for playback and review."
    if readiness.stored_only_count:
        count = readiness.stored_only_count
        notice += (
            f" {count:,} load file{' is' if count == 1 else 's are'} saved without searchable text. "
            f"{LOAD_FILE_METADATA_STATUS}"
        )
    if readiness.email_count:
        from .extended_extract import EMAIL_COVERAGE_NOTICE

        notice = " ".join(part for part in (notice, EMAIL_COVERAGE_NOTICE) if part)
    if readiness.pdf_count:
        from .pdf_coverage import PDF_COVERAGE_NOTICE

        notice = " ".join(part for part in (notice, PDF_COVERAGE_NOTICE) if part)
    if changed_since_retrieval:
        notice = " ".join(part for part in (notice,
            "Sources changed after the search started. This result may not include newly added or changed material. "
            "Run the question again when the sources you need are searchable.",
        ) if part)
    return {
        "mode": "partial" if partial or readiness.email_count or readiness.pdf_count or changed_since_retrieval else "complete",
        "searchable_count": readiness.searchable_count,
        "total_count": readiness.total_count,
        "excluded_count": excluded,
        "notice": notice,
    }


class SourceSupport:
    def _candidate(
        self, matter: MatterRecord, document: PilotDocument, unit: PilotUnit, ordinal: int
    ) -> Candidate:
        return Candidate(
            matter.matter_id,
            document.document_id,
            f"chunk-{ordinal}",
            document.display_name,
            unit.number,
            unit.text,
            line_start=unit.line_start,
            line_end=unit.line_end,
            source_version_id=document.version_id,
            excerpt_digest=unit.excerpt_digest,
            location_label=unit.location_label or None,
            evidence_kind=(
                "transcript" if is_media_type(document.media_type) else "document"
            ),
        )

    def _candidates(
        self,
        matter: MatterRecord,
        document_ids: frozenset[str] | None = None,
        maximum: int | None = None,
    ) -> tuple[Candidate, ...]:
        store = self.source_store(matter)
        candidates: list[Candidate] = []
        limit = max(int(maximum), 0) if maximum is not None else None
        for document in store.ready_documents():
            if document_ids is not None and document.document_id not in document_ids:
                continue
            for ordinal, unit in enumerate(document.parsed_units(), 1):
                candidates.append(self._candidate(matter, document, unit, ordinal))
                if limit is not None and len(candidates) >= limit:
                    return tuple(candidates)
        return tuple(candidates)

    def _retriever(
        self,
        matter: MatterRecord,
        document_ids: frozenset[str] | None = None,
    ) -> HybridRetriever:
        if self.learned_retrieval and self.postgres_ready and self.postgres_connection is not None:
            reranker = self._matter_retrieval_provider(self.reranker, matter.matter_id)
            return HybridRetriever(
                PostgresHybridBackend(
                    self.postgres_connection,
                    lock=self._postgres_lock,
                    pilot_store_factory=lambda: self.source_store(matter),
                    document_ids=document_ids,
                ),
                self._matter_embedding(matter.matter_id),
                reranker,
                minimum_dense_score=0.72,
                minimum_rerank_score=0.80 if reranker is not None else math.inf,
                endpoint_failed=self._retrieval_endpoint_failed,
            )
        return HybridRetriever(
            InMemoryHybridBackend(
                self._candidates(matter, document_ids),
                document_ids=document_ids,
            ),
            DeterministicEmbeddingAdapter(),
            DeterministicReranker(),
        )

    @classmethod
    def _support_token(cls, candidate: Candidate) -> str:
        if candidate.evidence_kind == "transcript":
            material = "\x00".join(
                (
                    "case-intelligence-transcript-support-v2",
                    candidate.matter_id,
                    candidate.document_id,
                    candidate.source_version_id,
                    candidate.chunk_id,
                    str(candidate.line_start if candidate.line_start is not None else ""),
                    str(candidate.line_end if candidate.line_end is not None else ""),
                )
            )
            return hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]
        return cls._legacy_support_token(candidate)

    @staticmethod
    def _legacy_support_token(candidate: Candidate) -> str:
        material = "\x00".join(
            (
                "case-intelligence-support-v1",
                candidate.matter_id,
                candidate.document_id,
                candidate.source_version_id,
                candidate.chunk_id,
                candidate.excerpt_digest,
            )
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]

    @classmethod
    def _support_tokens(cls, candidate: Candidate) -> frozenset[str]:
        """Return exact current tokens, including the pre-v2 transcript identity."""

        return frozenset(
            (cls._support_token(candidate), cls._legacy_support_token(candidate))
        )

    def _citation(self, matter: MatterRecord, candidate: Candidate, store: PilotStore | None = None) -> WorkbenchCitation:
        evidence_kind, active_store = "document", (store if store is not None else self.source_store(matter))
        try:
            document = active_store.get(candidate.document_id)
        except KeyError:
            document = None
        if document is not None and is_media_type(document.media_type):
            evidence_kind = "transcript"
        # The PostgreSQL retrieval projection predates media evidence and can
        # return transcript chunks with Candidate's default "document" kind.
        # Canonicalize from the authoritative matter source before deriving the
        # support token so answer-finalization validates the same token later.
        if candidate.evidence_kind != evidence_kind:
            candidate = replace(candidate, evidence_kind=evidence_kind)
        token = self._support_token(candidate)
        href = f"/matters/{matter.slug}?support={token}#support-pane"
        if evidence_kind == "transcript":
            href = f"/matters/{matter.slug}?support={token}&play=1#support-pane"
        from .modules.discovery_review.production.repository import document_bates_label
        ws = getattr(self, "workspace", None)
        live_store = (
            active_store
            if callable(getattr(active_store, "mutation_guard", None)) and hasattr(active_store, "source_changes")
            else None
        )
        bates_label = document_bates_label(getattr(ws, "connection", None), getattr(ws, "_lock", None), matter.matter_id, candidate.document_id, store=live_store)
        return WorkbenchCitation(
            candidate.source_name, candidate.citation, candidate.text, href, token,
            candidate.matter_id, candidate.document_id, candidate.source_version_id,
            candidate.excerpt_digest, candidate.chunk_id, candidate.page_number,
            candidate.line_start, candidate.line_end, evidence_kind, bates_label,
        )

    def _validate_candidates(
        self, matter: MatterRecord, candidates: Sequence[Candidate]
    ) -> bool:
        store = self.source_store(matter)
        for candidate in candidates:
            if candidate.matter_id != matter.matter_id:
                return False
            try:
                document = store.get(candidate.document_id)
            except KeyError:
                return False
            matched = any(
                unit.number == candidate.page_number
                and unit.text == candidate.text
                and unit.line_start == candidate.line_start
                and unit.line_end == candidate.line_end
                and unit.excerpt_digest == candidate.excerpt_digest
                for unit in document.parsed_units()
            )
            if (
                document.state != "ready"
                or document.version_id != candidate.source_version_id
                or not matched
            ):
                return False
        return True

    def exact_search(
        self, matter: MatterRecord, query: str, *, source_set_id: str = "",
        collection_id: str = "", page: int = 1, page_size: int = 25,
        expected_fingerprint: str = "", case_sensitive=False, authorize=None, ephemeral=False,
    ) -> ExactSearchPage:
        """Enumerate an already-authorized matter, independently of retrieval."""
        store = self.source_store(matter)
        # Source changes project into workspace while holding this same lock.
        with store._lock:
            store._ensure_active()
            scope = (matter.matter_id, source_set_id, collection_id)
            allowed = scope_ids(self.workspace, scope)
            result = self._exact_page(
                store, query, scope=scope, allowed=allowed, page=page, page_size=page_size,
                expected_fingerprint=expected_fingerprint, case_sensitive=case_sensitive, ephemeral=ephemeral,
                authorize=authorize or (lambda: self._matter_by_id(matter.matter_id).matter_id == matter.matter_id),
            )
            if allowed != scope_ids(self.workspace, scope):
                raise ExactSearchChanged("Source membership changed during search.")
            # Bind the drill-down to the same authorized version as the full reader.
            items = []
            for item in result.items:
                document = store.documents[item.document_id]
                if document.version_id != item.source_version:
                    raise ExactSearchChanged("A search result changed before rendering.")
                previews = tuple(
                    dict(preview, support_token=self._support_token(self._candidate(matter, document, unit, position)))
                    for preview, unit, position in zip(item.previews, item.passages, item.passage_positions, strict=True)
                )
                items.append(replace(item, previews=previews))
            return replace(result, items=tuple(items))

    def _exact_page(self, store, query, **options):
        connection = (
            self.postgres_connection
            if self.postgres_ready and type(self.postgres_connection).__module__.startswith("psycopg")
            else None
        )
        return exact_page(self.exact_search_backend, self.workspace, store, self.source_registry, query,
                          connection=connection, lock=self._postgres_lock if connection is not None else None,
                          **options)

    def search(
        self, matter: MatterRecord, query: str, *, limit: int = 12,
        stage_callback: Callable[[str], None] | None = None, document_ids: frozenset[str] | None = None,
    ) -> tuple[WorkbenchCitation, ...]:
        from .workbench_search import run_legacy_search
        return run_legacy_search(
            self, matter, query, limit=limit, stage_callback=stage_callback,
            document_ids=document_ids, retrieval_unavailable_exc=RetrievalUnavailable,
        )

    def evidence_search(self, matter: MatterRecord, query: str, **kwargs):
        from .workbench_search import run_evidence_search
        return run_evidence_search(self, matter, query, **kwargs)

    def evidence_search_payload(self, matter: MatterRecord, query: str, **kwargs):
        from .workbench_search import build_evidence_search_payload
        return build_evidence_search_payload(self, matter, query, **kwargs)

    def _answer_source_boundary(
        self, matter: MatterRecord, source_set_id: str | None,
    ) -> tuple[frozenset[str] | None, dict[str, str]]:
        if not source_set_id:
            return None, {}
        self.source_store(matter)
        with self.workspace._lock:
            document_ids = self.workspace.source_set_document_ids(matter.matter_id, source_set_id)
            fingerprint = self.workspace.source_availability_fingerprint(matter.matter_id, source_set_id)
        return document_ids, {"source_set_id": source_set_id, "source_fingerprint": fingerprint}

    def _answer_search(
        self,
        matter: MatterRecord,
        question: str,
        retrieval_query: str,
        *,
        stage_callback: Callable[[str], None] | None = None,
        document_ids: frozenset[str] | None = None,
        expand_broad_summary: bool = True,
        primary_limit: int = 20,
        retrieval_boundary: dict[str, str] | None = None,
    ) -> tuple[WorkbenchCitation, ...]:
        """Run bounded answer retrieval with explicit scope and modality policy."""

        if retrieval_boundary is not None and not retrieval_boundary.get("source_fingerprint"):
            self.source_store(matter)
            retrieval_boundary["source_fingerprint"] = self.workspace.source_availability_fingerprint(
                matter.matter_id, retrieval_boundary.get("source_set_id"))
        intent = classify_question(question)
        long_query = len(retrieval_query) > MAX_SEARCH_CHARS
        windows = query_windows(retrieval_query)
        queries = windows if long_query else (
            broad_summary_queries(retrieval_query, maximum_chars=MAX_SEARCH_CHARS)
            if intent.broad_summary and expand_broad_summary
            else (retrieval_query,)
        )
        combined: list[WorkbenchCitation] = []
        seen: set[str] = set()
        excluded_kinds = frozenset(intent.excluded_evidence_kinds)

        def extend(rows: Sequence[WorkbenchCitation]) -> None:
            for row in rows:
                if (
                    row.evidence_kind not in excluded_kinds
                    and row.support_token not in seen
                ):
                    combined.append(row)
                    seen.add(row.support_token)

        primary_limit = validate_primary_limit(primary_limit)
        if long_query:
            extend(search_windows(self.search, matter, windows, limit=primary_limit,
                document_ids=document_ids, stage_callback=stage_callback))
        else:
            for index, query in enumerate(queries):
                extend(
                    self.search(
                        matter,
                        query,
                        limit=primary_limit,
                        stage_callback=stage_callback if index == 0 else None,
                        document_ids=document_ids,
                    )
                )

        # An explicit source-kind request gets one bounded retrieval attempt
        # inside each requested kind when the ordinary top set omitted it.
        # Every scoped search still passes the same matter and citation checks.
        present_kinds = {item.evidence_kind for item in combined}
        missing_kinds = tuple(
            kind for kind in intent.required_evidence_kinds if kind not in present_kinds
        )
        if missing_kinds:
            store = self.source_store(matter)
            allowed = document_ids
            for kind in missing_kinds:
                scoped = frozenset(
                    document.document_id
                    for document in store.ready_documents()
                    if (allowed is None or document.document_id in allowed)
                    and (
                        is_media_type(document.media_type)
                        if kind == "transcript"
                        else not is_media_type(document.media_type)
                    )
                )
                if scoped:
                    extend(
                        search_windows(self.search, matter, windows,
                            limit=DEFAULT_REVIEW_BUDGET.supplemental_candidates_per_kind,
                            document_ids=scoped)
                        if long_query else
                        self.search(
                            matter,
                            retrieval_query,
                            limit=DEFAULT_REVIEW_BUDGET.supplemental_candidates_per_kind,
                            document_ids=scoped,
                        )
                    )
        rows = tuple(combined)
        if intent.broad_summary:
            rows = filter_broad_summary_evidence(rows)
        return rows

    def _completion_source_coverage(
        self, matter: MatterRecord, retrieval_boundary: Mapping[str, str],
    ) -> tuple[MatterReadinessRecord, dict[str, object]]:
        # Read counts and the identity boundary under the same control-store
        # lock, without holding source mutations across retrieval/generation.
        with self.workspace._lock:
            readiness = self.workspace.matter_readiness(matter.matter_id)
            current = self.workspace.source_availability_fingerprint(
                matter.matter_id, retrieval_boundary.get("source_set_id"))
        return readiness, _source_coverage(readiness,
            changed_since_retrieval=retrieval_boundary.get("source_fingerprint") != current)

    def _answer_evidence_citations(
        self,
        matter: MatterRecord,
        citations: Sequence[WorkbenchCitation],
        *,
        maximum: int = 12,
        required_kinds: Sequence[str] = (),
        candidate_callback: Callable[[WorkbenchCitation], None] | None = None,
    ) -> tuple[WorkbenchCitation, ...]:
        """Diversify top anchors, then use remaining slots for media neighbors."""

        limit = min(max(int(maximum), 1), 12)
        anchor_limit = min(limit, 8)
        ordered = prioritize_evidence_kinds(
            citations,
            maximum=len(citations),
            required_kinds=required_kinds,
        )
        anchors: list[WorkbenchCitation] = []
        document_counts: dict[str, int] = {}
        for citation in ordered:
            if document_counts.get(citation.document_id, 0) >= 2:
                continue
            anchors.append(citation)
            document_counts[citation.document_id] = (
                document_counts.get(citation.document_id, 0) + 1
            )
            if len(anchors) >= anchor_limit:
                break
        # A highly focused result can legitimately need more than two passages
        # from one source. Backfill only when source diversity left empty slots.
        if len(anchors) < anchor_limit:
            anchor_tokens = {citation.support_token for citation in anchors}
            for citation in ordered:
                if citation.support_token in anchor_tokens:
                    continue
                anchors.append(citation)
                anchor_tokens.add(citation.support_token)
                if len(anchors) >= anchor_limit:
                    break
        selected: list[WorkbenchCitation] = []
        seen: set[str] = set()

        def append(item: WorkbenchCitation) -> None:
            if len(selected) < limit and item.support_token not in seen:
                selected.append(item)
                seen.add(item.support_token)

        for citation in tuple(anchors):
            append(citation)
        if len(selected) >= limit:
            return tuple(selected)

        store = self.source_store(matter)
        for citation in tuple(anchors):
            if len(selected) >= limit:
                break
            try:
                document = store.get(citation.document_id)
            except KeyError:
                continue
            if (
                not is_media_type(document.media_type)
                or document.state != "ready"
                or document.version_id != citation.source_version_id
            ):
                continue
            units = document.parsed_units()
            anchor_index = citation.unit_number - 1
            if not 0 <= anchor_index < len(units):
                continue
            anchor = units[anchor_index]
            if (
                anchor.excerpt_digest != citation.excerpt_digest
                or anchor.line_start != citation.line_start
                or anchor.line_end != citation.line_end
            ):
                continue
            for neighbor_index in (anchor_index - 1, anchor_index + 1):
                if not 0 <= neighbor_index < len(units):
                    continue
                candidate = self._candidate(
                    matter,
                    document,
                    units[neighbor_index],
                    neighbor_index + 1,
                )
                neighbor = self._citation(matter, candidate)
                if candidate_callback is not None:
                    candidate_callback(neighbor)
                append(neighbor)
                if len(selected) >= limit:
                    break
        return tuple(selected)

    def _find_support(
        self, matter: MatterRecord, token: str, *, store: PilotStore | None = None
    ) -> tuple[PilotDocument, tuple[PilotUnit, ...], int]:
        if not re.fullmatch(r"[0-9a-f]{40}", token):
            raise KeyError(token)
        store = store if store is not None else self.source_store(matter)
        for document in store.ready_documents():
            try:
                units = document.parsed_units()
            except (OSError, RuntimeError, TypeError, ValueError):
                # Unreadable derived text makes only this source's passages
                # unavailable; every other source's support still opens.
                continue
            for ordinal, unit in enumerate(units, 1):
                candidate = self._candidate(matter, document, unit, ordinal)
                if token in self._support_tokens(candidate):
                    return document, units, ordinal - 1
            if not is_media_type(document.media_type):
                continue
            history = self.workspace.transcript_support_history(
                matter.matter_id,
                document.document_id,
                document.version_id,
            )
            for ordinal, excerpts in history.items():
                index = ordinal - 1
                if not 0 <= index < len(units):
                    continue
                candidate = self._candidate(matter, document, units[index], ordinal)
                for excerpt in excerpts:
                    historical = Candidate(
                        candidate.matter_id,
                        candidate.document_id,
                        candidate.chunk_id,
                        candidate.source_name,
                        candidate.page_number,
                        excerpt,
                        line_start=candidate.line_start,
                        line_end=candidate.line_end,
                        source_version_id=candidate.source_version_id,
                        excerpt_digest=hashlib.sha256(
                            excerpt.encode("utf-8")
                        ).hexdigest(),
                        evidence_kind="transcript",
                    )
                    if self._legacy_support_token(historical) == token:
                        return document, units, index
        from .workbench_assistant_search import find_secondary_support
        return find_secondary_support(self, matter, store, token)

    def support(
        self,
        matter: MatterRecord,
        token: str,
        *,
        conversation_id: str = "",
        autoplay: bool = False,
    ) -> SupportView:
        document, units, index = self._find_support(matter, token)
        unit = units[index]
        evidence_kind = "document"
        source_review_href = ""
        playback_href = ""
        playback_media_type = ""
        player_kind = ""
        start_ms = 0
        end_ms = 0
        action_token = self.source_store(matter).action_token(document)
        if is_media_type(document.media_type):
            evidence_kind = "transcript"
            candidate = self._candidate(matter, document, unit, index + 1)
            location = candidate.citation
            position = f"Transcript passage {index + 1} of {len(units)}"
            segments = self.workspace.transcript_segments(
                matter.matter_id, document.document_id, document.version_id
            )
            if index < len(segments) and (
                segments[index].current_revision
                or segments[index].speaker_identity_state == "confirmed"
            ):
                position += " · current reviewed text"
            start_ms = max(int(unit.start_ms or unit.line_start or 0), 0)
            end_ms = max(int(unit.end_ms or unit.line_end or start_ms), start_ms)
            source_review_href = (
                _query_url(
                    f"/matters/{matter.slug}/sources/{action_token}",
                    start_ms=str(start_ms),
                )
                + f"#segment-{index + 1}"
            )
            playback_href = (
                f"/matters/{matter.slug}/sources/{action_token}/content"
            )
            if self.playback is not None and document.has_video:
                document = self.playback.ensure(matter, document)
            playback_media_type = (
                document.playback_media_type
                if document.playback_state in {"original", "ready"}
                and document.playback_media_type
                else document.media_type
            )
            player_kind = "video" if document.has_video else "audio"
        elif unit.line_start is not None or document.media_type == PPTX_MEDIA_TYPE:
            location = unit.location
            position = location
            source_review_href = _query_url(
                f"/matters/{matter.slug}/sources/{action_token}",
                unit=str(index + 1),
            )
        elif document.media_type == DOCX_MEDIA_TYPE:
            location = f"Section {unit.number}"
            position = f"Section {unit.number} of {len(units)}"
            source_review_href = _query_url(
                f"/matters/{matter.slug}/sources/{action_token}",
                unit=str(index + 1),
            )
        else:
            location = unit.location_label if unit.location_label.startswith("Attachment ") else f"Page {unit.number}"
            position = unit.location_label if unit.location_label.startswith("Attachment ") else f"Page {unit.number} of {document.page_count or len(units)}"
            source_review_href = _query_url(
                f"/matters/{matter.slug}/sources/{action_token}",
                unit=str(index + 1),
            )

        def adjacent(target_index: int) -> str:
            if target_index < 0 or target_index >= len(units):
                return ""
            target = self._candidate(matter, document, units[target_index], target_index + 1)
            return _query_url(
                f"/matters/{matter.slug}",
                support=self._support_token(target),
                conversation=conversation_id,
                play="1" if evidence_kind == "transcript" else "",
            ) + "#support-pane"

        return SupportView(
            document.display_name,
            self._kind(document),
            location,
            position,
            tuple(unit.text.splitlines()) or (unit.text,),
            adjacent(index - 1),
            adjacent(index + 1),
            token,
            evidence_kind,
            source_review_href,
            playback_href,
            playback_media_type,
            player_kind,
            start_ms,
            end_ms,
            bool(autoplay),
        )
