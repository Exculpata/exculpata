"""Deterministic, attorney-gated discovery triage briefing generator for new productions."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import re
from typing import Iterable, Mapping

from .case_assistant_calculations import AssistantAccessError, CalculationReceipt
from .evidence_clocks import account_clocks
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

_NARRATIVE_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "bwc",
        "Check for referenced body-worn camera (BWC) footage",
        re.compile(r"\b(?:body[- ]?worn camera|body\s*cam|bwc|axon\s+body)\b", re.IGNORECASE),
    ),
    (
        "911_audio",
        "Check for referenced 911 / emergency call audio",
        re.compile(r"\b(?:911\s+(?:call|audio|recording|tape)|emergency\s+call\s+recording)\b", re.IGNORECASE),
    ),
    (
        "cad_log",
        "Check for referenced CAD / dispatch log",
        re.compile(
            r"\b(?:cad\s+(?:log|report|sheet|event|printout)|computer[- ]aided\s+dispatch|dispatch\s+log)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "lab_report",
        "Check for referenced forensic / toxicology / DNA lab report",
        re.compile(
            r"\b(?:lab(?:oratory)?\s+report|toxicology\s+(?:report|results|screen)|dna\s+(?:report|analysis|profile)|forensic\s+lab)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "dashcam",
        "Check for referenced dashcam / in-car video",
        re.compile(
            r"\b(?:dash[- ]?cam|in[- ]car\s+(?:video|camera)|cruiser\s+(?:video|camera)|mvr\s+video)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "scene_photos",
        "Check for referenced crime-scene / incident photographs",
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
    receipt: CalculationReceipt | None = None
    search_query: str = ""


@dataclass(frozen=True)
class TriageSpan:
    citation: Mapping[str, object]
    text: str = ""
    gap: str = ""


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
    offset: int = 0
    total: int = 0
    has_more: bool = False
    scanned_units: int = 0


def _triage_id(category: str, title: str) -> str:
    digest = hashlib.sha256(f"triage|{category}|{title}".encode("utf-8")).hexdigest()[:16]
    return f"triage-{digest}"


def _admitted_categories(rows: Iterable[object]) -> set[str]:
    present: set[str] = set()
    for row in rows:
        kind = str(getattr(row, "kind", "") or "").strip().casefold()
        name = str(getattr(row, "source_name", "") or "")
        path = str(getattr(row, "path", "") or "")
        meta_text = f"{name} {path}"
        is_video = kind in _VIDEO_KINDS or kind.startswith("video/")
        is_audio = kind in _AUDIO_KINDS or kind.startswith("audio/")
        is_image = kind in _IMAGE_KINDS or kind.startswith("image/")
        if is_video and _TOKEN_BWC_NAME.search(meta_text):
            present.add("bwc")
        if is_audio and _TOKEN_911_NAME.search(meta_text):
            present.add("911_audio")
        if _TOKEN_CAD_NAME.search(meta_text):
            present.add("cad_log")
        if _TOKEN_LAB_NAME.search(meta_text):
            present.add("lab_report")
        if is_video and _TOKEN_DASH_NAME.search(meta_text):
            present.add("dashcam")
        if is_image and _TOKEN_PHOTO_NAME.search(meta_text):
            present.add("scene_photos")
    return present


_BENEFIT = re.compile(
    r"\b(?:witness|informant|cooperator|testimony)\b[^.\n]{0,120}"
    r"\b(?:promise[ds]?|paid|payment|offered|leniency|immunity|benefits?|relocation|"
    r"assistance|reimburse\w*|reward|dismiss\w*|reduced charges)\b", re.I,
)
_ALTERNATE = re.compile(
    r"\b(?:alternat(?:e|ive)|other|another|second|different)\s+(?:suspect|perpetrator|driver|person of interest)\b",
    re.I,
)
_REDACTION = re.compile(r"\b(?:redacted|redaction|withheld)\b|[█▓]{3,}", re.I)


class _Window:
    """Count every result, retaining only the requested deterministic page."""

    def __init__(self, offset, limit):
        self.offset = offset
        self.end = offset + limit
        self.seen = 0
        self.items = []
        self.linked_tokens = set()
        self.changed_sources = set()

    def demand(self, title, ref):
        token = ref.get("support_token")
        detail = ("Check the production and any alternate names. "
                  "No matching inventory label was found in the scanned scope.")
        if token not in self.linked_tokens:
            self.add("discovery_demand", title, detail, (ref,))
            return
        # Keep a co-located demand with every affected pair, even across page boundaries.
        for index, lead in enumerate(self.items):
            if lead.category != "disclosure_review" or len(lead.citations) != 2:
                continue
            if any(cite.get("support_token") == token for cite in lead.citations):
                self.items[index] = replace(
                    lead, detail=f"{lead.detail} {title}. {detail}",
                    proposal_id=_triage_id(lead.category, f"{lead.proposal_id}|{title}|{token}"),
                )

    def add(self, category, title, detail, refs, *, receipt=None, search_query=""):
        index = self.seen
        self.seen += 1
        if self.offset <= index < self.end:
            identity = [(r.get("document_id"), r.get("source_version_id"), r.get("location"),
                         r.get("excerpt_digest"), r.get("support_token")) for r in refs]
            self.items.append(TriageProposal(
                proposal_id=_triage_id(category, f"{title}|{detail}|{identity}"),
                category=category, label=CATEGORY_LABELS[category],
                title=title, detail=detail, citations=refs,
                disclosure_note=DISCLOSURE_NOTICE if category == "disclosure_review" else "",
                receipt=receipt, search_query=search_query,
            ))


def _inventory(backend, matter_id, document_ids):
    offset = 0
    while True:
        batch, total = backend.list_sources(matter_id, limit=200, offset=offset)
        if not batch:
            return
        for row in batch:
            if row.status == "ready" and (document_ids is None or row.document_id in document_ids):
                yield row
        offset += len(batch)
        if offset >= total:
            return


def _read_spans(backend, matter_id, document_ids):
    streaming = getattr(backend, "triage_spans", None)
    if callable(streaming):
        yield from streaming(matter_id, document_ids)
        return
    for row in _inventory(backend, matter_id, document_ids):
        start = 1
        while True:
            result = backend.read_source(matter_id, row.document_id, start_page=start, end_page=start + 31)
            if result is None:
                break
            for page in result.pages:
                yield TriageSpan({
                    "document_id": row.document_id, "source_name": row.source_name,
                    "location": page.location, "source_version_id": page.source_version_id,
                    "excerpt_digest": page.excerpt_digest,
                }, text=page.text)
            start += 32
            if start > result.total_pages:
                break


def _scan_exhibits(backend, matter_id, document_ids, window):
    if not callable(getattr(backend, "list_sources", None)):
        return 0, 0, 0
    present = _admitted_categories(
        row for row in _inventory(backend, matter_id, document_ids) if row.document_id not in window.changed_sources
    )
    missing = [spec for spec in _NARRATIVE_PATTERNS if spec[0] not in present]
    missing_count = unavailable = scanned = 0
    for span in _read_spans(backend, matter_id, document_ids):
        if span.citation["document_id"] in window.changed_sources:
            continue  # Already counted as unavailable by the digest-checked inventory.
        refs = (span.citation,)
        if span.gap:
            unavailable += 1
            window.add("investigation_plan", "Check extraction coverage", span.gap, refs)
            continue
        scanned += 1
        for _, title, pattern in missing:
            if pattern.search(span.text):
                missing_count += 1
                window.demand(title, span.citation)
        if _BENEFIT.search(span.text):
            window.add("disclosure_review", "Possible witness benefit",
                       "Review the original terms, context and disclosure history.", refs)
        if _ALTERNATE.search(span.text):
            window.add("disclosure_review", "Possible alternate person lead",
                       "Check the wording and any OCR errors against the original.", refs)
        if _REDACTION.search(span.text):
            unavailable += 1
            window.add("investigation_plan", "Check possible redaction",
                       "The passage contains a redaction marker. The underlying value remains unknown.", refs)
    return missing_count, unavailable, scanned


def _check_access(backend, matter_id):
    authorize = getattr(backend, "authorize", None)
    if callable(authorize) and not authorize(matter_id, backend.actor_id):
        raise AssistantAccessError("Matter access denied.")


def build_discovery_triage_briefing(
    backend,
    matter_id: str,
    *,
    document_ids: frozenset[str] | None = None,
    limit: int = 25,
    offset: int = 0,
) -> DiscoveryTriageBriefing:
    """Return one page of review leads with exact population counts and no writes."""
    _check_access(backend, matter_id)
    bounded = min(max(int(limit), 1), 100)
    offset = max(int(offset), 0)
    window = _Window(offset, bounded)
    options = {"offset": offset} if offset else {}
    if callable(getattr(backend, "triage_spans", None)):
        options["changed_sources"] = window.changed_sources
    audit = backend.audit_missing_references(matter_id, limit=bounded, document_ids=document_ids, **options)
    missing = int(audit.get("missing_reference_count") or 0)
    window.seen = min(offset, missing)
    for entry in audit.get("missing_references") or ():
        bates = entry["normalized_bates"]
        refs = tuple(entry["referenced_in"])
        count = entry.get("location_count", len(refs))
        shown = f" Showing {len(refs)} of {count} matching passages." if count > len(refs) else ""
        search = ""
        if shown and document_ids is None:
            parts = re.fullmatch(r"([A-Z]{2,12})([0-9]{4,10})", bates)
            if parts:
                search = f'"{bates}" OR "{parts[1]}-{parts[2]}"'
        window.add("discovery_demand", f"Check unresolved reference {bates}",
                   f"The reference {entry['cited_as']} did not resolve to an admitted Bates label. "
                   f"Check alternate identifiers before requesting the exhibit.{shown}", refs, search_query=search)
    window.seen = missing
    unavailable = int(audit.get("unavailable_count") or 0)
    if unavailable and offset < missing + unavailable and window.end > missing:
        skipped = max(0, offset - missing)
        if offset != skipped:
            audit = backend.audit_missing_references(
                matter_id, limit=bounded, document_ids=document_ids, offset=skipped,
            )
        window.seen += skipped
        for item in audit.get("unavailable_sources") or ():
            ref = {**item, "location": f"Status: {item['state']}"}
            window.add("investigation_plan", "Check an unsearchable source",
                       f"{item['source_name']} is {item['state']}. Review processing before relying on search.", (ref,))
    window.seen = missing + unavailable
    start = max(0, offset - window.seen)
    options = {"offset": start} if start else {}
    if callable(getattr(backend, "triage_spans", None)):
        options["linked_tokens"] = window.linked_tokens
    accounts = backend.list_witness_inconsistencies(
        matter_id, limit=bounded, document_ids=document_ids, **options,
    )
    differences = int(accounts.get("total", accounts.get("count", 0)))
    window.seen += min(start, differences)
    for item in accounts.get("inconsistencies") or ():
        refs = tuple({key: row.get(key, "") for key in (
            "document_id", "source_name", "location", "source_version_id", "excerpt_digest", "support_token",
        )} for row in (item["first"], item["second"]))
        clock = account_clocks(item)
        window.add("disclosure_review", f"Statement difference ({item['comparison']})",
                   item["note"], refs, receipt=clock.receipt if clock else None)
    window.seen = missing + unavailable + differences
    narrative, gaps, scanned = _scan_exhibits(backend, matter_id, document_ids, window)
    _check_access(backend, matter_id)
    return DiscoveryTriageBriefing(
        matter_id=matter_id, generated_at=datetime.now(timezone.utc).isoformat(),
        missing_reference_count=missing + narrative,
        out_of_scope_reference_count=int(audit.get("out_of_scope_reference_count") or 0),
        unavailable_count=unavailable + gaps, inconsistency_count=differences,
        scoped_to_document_ids=document_ids is not None, proposals=tuple(window.items),
        offset=offset, total=window.seen, has_more=window.seen > window.end, scanned_units=scanned,
    )
