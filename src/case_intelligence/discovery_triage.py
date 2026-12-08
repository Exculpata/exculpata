"""Deterministic, attorney-gated discovery triage briefing generator for new productions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Mapping

from .case_assistant_proposals import CATEGORY_LABELS, DISCLOSURE_NOTICE

_VIDEO_KINDS = frozenset({"mp4", "mov", "webm", "avi", "mkv"})
_AUDIO_KINDS = frozenset({"wav", "mp3", "m4a", "ogg", "opus", "flac"})
_IMAGE_KINDS = frozenset({"png", "jpeg", "jpg", "webp", "tiff", "tif"})

_TOKEN_BWC_NAME = re.compile(r"(?:^|[^a-z0-9])(bwc|bodycam|body[-_ ]cam|axon)(?:$|[^a-z0-9])", re.IGNORECASE)
_TOKEN_911_NAME = re.compile(r"(?:^|[^a-z0-9])(911)(?:$|[^a-z0-9])", re.IGNORECASE)
_TOKEN_CAD_NAME = re.compile(r"(?:^|[^a-z0-9])(cad|dispatch)(?:$|[^a-z0-9])", re.IGNORECASE)
_TOKEN_LAB_NAME = re.compile(r"(?:^|[^a-z0-9])(lab|tox|toxicology|dna|forensic)(?:$|[^a-z0-9])", re.IGNORECASE)
_TOKEN_DASH_NAME = re.compile(r"(?:^|[^a-z0-9])(dash|dashcam|cruiser|in[-_ ]car|mvr)(?:$|[^a-z0-9])", re.IGNORECASE)
_TOKEN_PHOTO_NAME = re.compile(r"(?:^|[^a-z0-9])(photo|photos|photograph|img)(?:$|[^a-z0-9])", re.IGNORECASE)

_NARRATIVE_PATTERNS: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "bwc",
        "Discovery deficiency demand: referenced body-worn camera (BWC) footage missing",
        "Narrative text references body-worn camera (BWC) footage, and no video/BWC exhibit is admitted in this matter.",
        re.compile(r"\b(?:body[- ]?worn camera|body\s*cam|bwc|axon\s+body)\b", re.IGNORECASE),
    ),
    (
        "911_audio",
        "Discovery deficiency demand: referenced 911 / emergency call audio missing",
        "Narrative text references a 911 or emergency call recording, and no 911/audio exhibit is admitted in this matter.",
        re.compile(r"\b(?:911\s+(?:call|audio|recording|tape)|emergency\s+call\s+recording)\b", re.IGNORECASE),
    ),
    (
        "cad_log",
        "Discovery deficiency demand: referenced CAD / dispatch log missing",
        "Narrative text references a CAD sheet or dispatch log, and no CAD/dispatch record is admitted in this matter.",
        re.compile(
            r"\b(?:cad\s+(?:log|report|sheet|event|printout)|computer[- ]aided\s+dispatch|dispatch\s+log)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "lab_report",
        "Discovery deficiency demand: referenced forensic / toxicology / DNA lab report missing",
        "Narrative text references laboratory, toxicology, or DNA analysis results, and no lab report is admitted in this matter.",
        re.compile(
            r"\b(?:lab(?:oratory)?\s+report|toxicology\s+(?:report|results|screen)|dna\s+(?:report|analysis|profile)|forensic\s+lab)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "dashcam",
        "Discovery deficiency demand: referenced dashcam / in-car video missing",
        "Narrative text references in-car or cruiser dashcam video, and no dashcam video is admitted in this matter.",
        re.compile(
            r"\b(?:dash[- ]?cam|in[- ]car\s+(?:video|camera)|cruiser\s+(?:video|camera)|mvr\s+video)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "scene_photos",
        "Discovery deficiency demand: referenced crime-scene / incident photographs missing",
        "Narrative text references incident/scene photographs or a photo log, and no image/photo exhibit is admitted in this matter.",
        re.compile(
            r"\b(?:crime\s+scene\s+photo(?:graph)?s?|scene\s+photo(?:graph)?s?|photograph\s+log|photo\s+log)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class TriageProposal:
    proposal_id: str
    category: str
    label: str
    title: str
    detail: str
    citations: tuple[Mapping[str, object], ...]
    disclosure_note: str = ""


@dataclass(frozen=True)
class DiscoveryTriageBriefing:
    matter_id: str
    generated_at: str
    missing_reference_count: int
    out_of_scope_reference_count: int
    unavailable_count: int
    inconsistency_count: int
    scoped_to_document_ids: bool
    proposals: tuple[TriageProposal, ...]


def _triage_id(category: str, title: str) -> str:
    digest = hashlib.sha256(f"triage|{category}|{title}".encode("utf-8")).hexdigest()[:16]
    return f"triage-{digest}"


def _admitted_categories(rows: list[object]) -> set[str]:
    present: set[str] = set()
    for row in rows:
        kind = str(getattr(row, "kind", "") or "").strip().casefold()
        name = str(getattr(row, "source_name", "") or "")
        path = str(getattr(row, "path", "") or "")
        meta_text = f"{name} {path}"
        is_video = kind in _VIDEO_KINDS or kind.startswith("video/")
        is_audio = kind in _AUDIO_KINDS or kind.startswith("audio/")
        is_image = kind in _IMAGE_KINDS or kind.startswith("image/")
        if is_video or _TOKEN_BWC_NAME.search(meta_text):
            present.add("bwc")
        if is_audio or _TOKEN_911_NAME.search(meta_text):
            present.add("911_audio")
        if _TOKEN_CAD_NAME.search(meta_text):
            present.add("cad_log")
        if _TOKEN_LAB_NAME.search(meta_text):
            present.add("lab_report")
        if (is_video and _TOKEN_DASH_NAME.search(meta_text)) or _TOKEN_DASH_NAME.search(meta_text):
            present.add("dashcam")
        if is_image or _TOKEN_PHOTO_NAME.search(meta_text):
            present.add("scene_photos")
    return present


def _detect_narrative_missing_references(
    backend,
    matter_id: str,
    *,
    document_ids: frozenset[str] | None = None,
    limit: int = 25,
) -> list[TriageProposal]:
    list_sources = getattr(backend, "list_sources", None)
    read_source = getattr(backend, "read_source", None)
    if not callable(list_sources) or not callable(read_source):
        return []
    present: set[str] = set()
    scoped_rows: list[object] = []
    offset = 0
    page_size = 200
    for _ in range(500):
        try:
            listed = list_sources(matter_id, limit=page_size, offset=offset)
        except (TypeError, ValueError, KeyError, AttributeError):
            return []
        if isinstance(listed, tuple):
            batch = list(listed[0]) if listed else []
            total = int(listed[1]) if len(listed) > 1 and isinstance(listed[1], int) else len(batch)
        else:
            batch = list(listed or ())
            total = len(batch)
        if not batch:
            break
        present.update(_admitted_categories(batch))
        if len(scoped_rows) < 40:
            for row in batch:
                if (
                    str(getattr(row, "status", "ready") or "ready") == "ready"
                    and (document_ids is None or getattr(row, "document_id", "") in document_ids)
                ):
                    scoped_rows.append(row)
                    if len(scoped_rows) >= 40:
                        break
        offset += len(batch)
        if offset >= total or len(batch) < page_size:
            break
    missing_specs = [spec for spec in _NARRATIVE_PATTERNS if spec[0] not in present]
    if not missing_specs:
        return []
    refs_by_key: dict[str, list[dict[str, object]]] = {spec[0]: [] for spec in missing_specs}
    seen_doc_locs: dict[str, set[str]] = {spec[0]: set() for spec in missing_specs}
    for row in scoped_rows:
        doc_id = str(getattr(row, "document_id", "") or "")
        if not doc_id:
            continue
        try:
            read_res = read_source(matter_id, doc_id, start_page=1, end_page=5)
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        if read_res is None:
            continue
        source_name = str(getattr(read_res, "source_name", "") or getattr(row, "source_name", "") or doc_id)
        for page in (getattr(read_res, "pages", ()) or ()):
            text = str(getattr(page, "text", "") or "")
            if not text:
                continue
            loc = str(getattr(page, "location", "") or f"Page {getattr(page, 'page_number', 1)}")
            ver = str(getattr(page, "source_version_id", "") or "")
            for key, _title, _detail, pattern in missing_specs:
                if len(refs_by_key[key]) >= 5 or doc_id in seen_doc_locs[key]:
                    continue
                if pattern.search(text):
                    seen_doc_locs[key].add(doc_id)
                    refs_by_key[key].append({
                        "document_id": doc_id,
                        "source_name": source_name,
                        "location": loc,
                        "source_version_id": ver,
                        "excerpt_digest": str(getattr(page, "excerpt_digest", "") or ""),
                    })
    proposals: list[TriageProposal] = []
    for key, title, detail, _pattern in missing_specs:
        refs = tuple(refs_by_key[key])
        if not refs:
            continue
        proposals.append(TriageProposal(
            proposal_id=_triage_id("discovery_demand", title),
            category="discovery_demand",
            label=CATEGORY_LABELS["discovery_demand"],
            title=title[:150],
            detail=detail,
            citations=refs,
        ))
        if len(proposals) >= limit:
            break
    return proposals


def build_discovery_triage_briefing(
    backend,
    matter_id: str,
    *,
    document_ids: frozenset[str] | None = None,
    limit: int = 25,
) -> DiscoveryTriageBriefing:
    """Deterministically build cited, attorney-gated triage proposals without mutating case memory."""
    bounded = min(max(int(limit), 1), 100)
    audit = backend.audit_missing_references(matter_id, limit=bounded, document_ids=document_ids)
    incons = backend.list_witness_inconsistencies(matter_id, limit=bounded, document_ids=document_ids)

    proposals: list[TriageProposal] = []
    for entry in (audit.get("missing_references") or ()):
        if not isinstance(entry, Mapping):
            continue
        bates = str(entry.get("normalized_bates") or entry.get("cited_as") or "").strip()
        refs = tuple(r for r in (entry.get("referenced_in") or ()) if isinstance(r, Mapping))
        if not bates or not refs:
            continue
        title = f"Discovery deficiency demand: missing referenced {bates}"
        detail = (
            f"Discovery text cites {entry.get('cited_as') or bates}, which does not resolve to any "
            "admitted source in this matter. Candidate for attorney review and supplemental demand."
        )
        proposals.append(TriageProposal(
            proposal_id=_triage_id("discovery_demand", title),
            category="discovery_demand",
            label=CATEGORY_LABELS["discovery_demand"],
            title=title[:150],
            detail=detail,
            citations=refs,
        ))

    unavail_sources = [u for u in (audit.get("unavailable_sources") or ()) if isinstance(u, Mapping)]
    if unavail_sources:
        sample_names = ", ".join(str(u.get("source_name") or u.get("document_id") or "") for u in unavail_sources[:5])
        title = f"Investigation plan: {len(unavail_sources)} unsearchable or pending source(s) require follow-up"
        detail = (
            f"Unready sources detected ({sample_names}). Review OCR/extraction status or request "
            "readable replacement copies before relying on text search completeness."
        )
        unavail_refs = tuple(
            {
                "document_id": str(u.get("document_id") or ""),
                "source_name": str(u.get("source_name") or ""),
                "location": f"Status: {u.get('state') or 'unavailable'}",
            }
            for u in unavail_sources[:10]
            if u.get("document_id")
        )
        if unavail_refs:
            proposals.append(TriageProposal(
                proposal_id=_triage_id("investigation_plan", title),
                category="investigation_plan",
                label=CATEGORY_LABELS["investigation_plan"],
                title=title[:150],
                detail=detail,
                citations=unavail_refs,
            ))

    for item in (incons.get("inconsistencies") or ()):
        if not isinstance(item, Mapping):
            continue
        first = item.get("first")
        second = item.get("second")
        refs = tuple(
            {
                "document_id": str(p.get("document_id") or ""),
                "source_name": str(p.get("source_name") or ""),
                "location": str(p.get("location") or ""),
                "source_version_id": str(p.get("source_version_id") or ""),
                "excerpt_digest": str(p.get("excerpt_digest") or ""),
                "support_token": str(p.get("support_token") or ""),
            }
            for p in (first, second)
            if isinstance(p, Mapping) and p.get("document_id") and p.get("location")
        )
        if not refs:
            continue
        comparison = str(item.get("comparison") or "detail").strip()
        title = f"Statement difference ({comparison}) — candidate for attorney review"
        detail = str(item.get("note") or "Attributed accounts contain a surface difference requiring review.")
        proposals.append(TriageProposal(
            proposal_id=_triage_id("disclosure_review", f"{title}|{item.get('candidate_id') or ''}"),
            category="disclosure_review",
            label=CATEGORY_LABELS["disclosure_review"],
            title=title[:150],
            detail=detail,
            citations=refs,
            disclosure_note=DISCLOSURE_NOTICE,
        ))

    narrative = _detect_narrative_missing_references(backend, matter_id, document_ids=document_ids, limit=bounded)
    seen_ids = {p.proposal_id for p in proposals}
    narrative_added = 0
    for prop in narrative:
        if prop.proposal_id in seen_ids:
            continue
        seen_ids.add(prop.proposal_id)
        proposals.append(prop)
        narrative_added += 1

    return DiscoveryTriageBriefing(
        matter_id=matter_id,
        generated_at=datetime.now(timezone.utc).isoformat(),
        missing_reference_count=int(audit.get("missing_reference_count") or 0) + narrative_added,
        out_of_scope_reference_count=int(audit.get("out_of_scope_reference_count") or 0),
        unavailable_count=int(audit.get("unavailable_count") or 0),
        inconsistency_count=int(incons.get("count") or 0),
        scoped_to_document_ids=document_ids is not None,
        proposals=tuple(proposals[:bounded]),
    )
