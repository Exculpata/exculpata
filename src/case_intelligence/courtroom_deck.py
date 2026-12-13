"""Build presentation material from live notebook citations and authenticated local files."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import date
import hashlib
from pathlib import PurePosixPath

from .case_assistant_calculations import SourceRef
from .evidence_clocks import compare_clocks
from .pilot_uploads import PilotUnit
from .store_records import MediaClipRecord
from .visual_evidence import VisualEvidenceUnavailable, render_document_page, supports_visual_render
from .work_product_exports import ExportProblem


def _dated_slide(slide: dict) -> tuple:
    raw = slide.get("date_label", "")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        parsed = None
    if parsed and parsed.isoformat() == raw:
        return 0, raw
    return 1, ""


def _current_passage(bench, matter, store, doc, ref) -> PilotUnit:
    if ref.chunk_id.startswith(("img-p", "attachment-")):
        from .workbench_assistant_search import secondary_note_candidate

        candidate = secondary_note_candidate(bench, matter, store, doc, ref.support_token, ref.unit_number)
        if (candidate and candidate.chunk_id == ref.chunk_id and candidate.page_number == ref.unit_number
                and candidate.source_version_id == ref.source_version_id and candidate.document_id == doc.document_id
                and candidate.excerpt_digest == ref.excerpt_digest):
            return PilotUnit(candidate.page_number, candidate.text, excerpt_digest=candidate.excerpt_digest)
    elif doc.state == "ready":
        for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
            if unit.excerpt_digest != ref.excerpt_digest or unit.number != ref.unit_number:
                continue
            candidate = bench._candidate(matter, doc, unit, ordinal)
            if candidate.chunk_id == ref.chunk_id and ref.support_token in bench._support_tokens(candidate):
                return unit
    raise ExportProblem("A presentation citation has changed. Review its saved sources.")


def collect_slides(bench, matter, store, actor: str, documents: list):
    """Resolve both sides as saved. Never rebind stale or historically edited support."""
    slides = []
    selected = {doc.document_id: doc for doc in documents}
    clip_windows = defaultdict(dict)
    for item in bench.workspace.all_notebook_items(matter.matter_id, actor, include_dismissed=False):
        if not (item.reference_count == 2 or item.item_type in {"date", "event"} or item.date_label):
            continue
        refs = bench.workspace.notebook_references(matter.matter_id, actor, item.item_id)
        if not refs:
            continue
        panels = []
        for ref in refs:
            doc = selected.get(ref.document_id)
            if doc is None or doc.version_id != ref.source_version_id:
                raise ExportProblem("A presentation citation is unavailable. Review its saved sources.")
            matched = _current_passage(bench, matter, store, doc, ref)
            expected = doc.digest if ref.chunk_id.startswith("img-p") else hashlib.sha256(matched.text.encode()).hexdigest()
            if not ref.excerpt or ref.excerpt not in matched.text or ref.excerpt_digest != expected:
                raise ExportProblem("A presentation passage changed. Review its saved sources.")
            panel = {
                "document_id": doc.document_id, "source_version_id": doc.version_id, "page": matched.number,
                "excerpt": ref.excerpt, "excerpt_digest": ref.excerpt_digest, "location": ref.location,
                "unit_text": matched.text, "support_token": ref.support_token, "chunk_id": ref.chunk_id,
                "source_name": doc.display_name, "media_type": doc.media_type,
            }
            if doc.media_type.startswith(("video/", "audio/")):
                start = matched.start_ms if matched.start_ms is not None else matched.line_start
                end = matched.end_ms if matched.end_ms is not None else matched.line_end
                if start is not None and end is not None and 0 <= start < end:
                    panel.update(start_ms=start, end_ms=end)
                    if 1_000 <= end - start <= 600_000:
                        clip_windows[doc.document_id][start, end] = MediaClipRecord(
                            f"passage-{ref.reference_id}", matter.matter_id, doc.document_id, doc.version_id,
                            item.title, start, end, actor, item.created_at,
                        )
            panels.append(panel)
        slide = {"panels": panels, "title": item.title, "date_label": item.date_label, "status": item.status}
        if len(panels) == 2:
            slide["clock"] = clock_detail(panels)
        slides.append(slide)
    return sorted(slides, key=_dated_slide), clip_windows


def clock_detail(panels: list[dict]) -> dict:
    """Use the studio's explicit offset rules, including unresolved readings."""
    refs = [SourceRef(p["document_id"], p["source_name"], p["location"], p["source_version_id"],
                      p["excerpt_digest"]) for p in panels]
    comparison = compare_clocks(panels[0]["unit_text"], panels[1]["unit_text"], *refs)
    return {"detail": comparison.detail, "receipt": asdict(comparison.receipt) if comparison.receipt else None}


def add_chapter_intervals(matter, actor, chapters, clip_requests):
    for chapter in chapters:
        for question in chapter["questions"]:
            anchor = question["anchor"]
            if "clip_ms" not in anchor:
                continue
            start, end = anchor["clip_ms"]
            if 1000 <= end - start <= 600_000:
                key = anchor["document_id"]
                clip_requests[key][start, end] = MediaClipRecord(
                    anchor["support_token"], matter.matter_id, key, anchor["source_version_id"],
                    "Attributed statement", start, end, actor, "",
                )


def render_slides(bench, matter, store, documents, exhibits, deck, clips, write, chapters=()):
    """Bind actual pixels or clip intervals to each panel, with explicit fallback."""
    by_id = {doc.document_id: doc for doc in documents}
    catalog = {e["document_id"]: e for e in exhibits}
    pages = {}
    intervals = {(c["document_id"], c["start_ms"], c["end_ms"]): c for c in clips}
    for slide in deck:
        for panel in slide["panels"]:
            doc_id = panel["document_id"]
            exhibit = catalog[doc_id]
            panel["path"] = exhibit["path"]
            doc = by_id[doc_id]
            if supports_visual_render(doc.media_type):
                _render_panel(bench, matter, store, doc, exhibit, panel, pages, write)
            elif "start_ms" in panel:
                clip = intervals.get((doc_id, panel["start_ms"], panel["end_ms"]))
                if clip:
                    panel.update(path=clip["path"], media_type=clip["media_type"], trimmed=True)
                else:
                    panel["fallback"] = "Trim unavailable. Review the marked interval on the original."
            elif doc.media_type.startswith(("video/", "audio/")):
                panel["fallback"] = "No verified playback interval. Review the original."
    for chapter in chapters:
        for question in chapter["questions"]:
            ref = question["anchor"]
            key = ref["document_id"]
            doc = by_id[key]
            number = ref["unit_number"]
            if ref["source_version_id"] != doc.version_id or ref["original_sha256"] != doc.digest:
                raise ExportProblem("The chapter's original changed. Review its anchors.")
            if "clip_ms" in ref:
                clip = intervals.get((key, *ref["clip_ms"]))
                if clip:
                    clip["excerpt"] = ref["excerpt"]
            if number > 1 and supports_visual_render(doc.media_type) and (key, number) not in pages:
                try:
                    page = render_document_page(bench, matter, store, doc, page=number, max_edge=1600)
                except VisualEvidenceUnavailable as error:
                    if error.status_code == 409:
                        raise ExportProblem("Original verification failed during page rendering.") from error
                    continue
                _store_page(catalog[key], page, pages, write)
    for clip in clips:
        key = (clip["document_id"], clip["start_ms"], clip["end_ms"])
        if any((p["document_id"], p.get("start_ms"), p.get("end_ms")) == key
               for slide in deck for p in slide["panels"]):
            continue
        deck.append({"title": clip["title"], "status": "Saved clip", "panels": [{**clip, "trimmed": True}]})
    # Include a first-page preview in the exhibit list even without a saved comparison.
    for doc in documents:
        if doc.media_type != "application/pdf":
            continue
        exhibit = catalog[doc.document_id]
        if (doc.document_id, 1) not in pages:
            try:
                page = render_document_page(bench, matter, store, doc, page=1, max_edge=1600)
            except VisualEvidenceUnavailable as error:
                if error.status_code == 409:
                    raise ExportProblem("Original verification failed during page rendering.") from error
                continue
            _store_page(exhibit, page, pages, write)
        exhibit["preview_path"] = pages[doc.document_id, 1]


def _store_page(exhibit, page, pages, write):
    if page.source_digest != exhibit["sha256"]:
        raise ExportProblem("Rendered page and exported original disagree.")
    key = (exhibit["document_id"], page.page_number)
    if key not in pages:
        name = PurePosixPath(exhibit["path"]).name
        path = f"previews/{name}_p{page.page_number}.png"
        write(path, page.content).update(document_id=key[0], source_version_id=exhibit["source_version_id"],
                                         source_sha256=page.source_digest, page_number=page.page_number)
        pages[key] = path
    return pages[key]


def _render_panel(bench, matter, store, doc, exhibit, panel, pages, write):
    from .visual_evidence import render_cited_page

    try:
        if panel["chunk_id"].startswith("img-p"):
            page = render_document_page(bench, matter, store, doc, page=panel["page"], max_edge=1600)
        else:
            page = render_cited_page(bench, matter, store, doc, page=panel["page"], excerpt=panel["excerpt"])
    except VisualEvidenceUnavailable as error:
        if error.status_code == 409:
            raise ExportProblem("Original verification failed during page rendering.") from error
        panel["fallback"] = "Page rendering unavailable. Consult the cited original."
        return
    path = _store_page(exhibit, page, pages, write)
    panel.update(path=path, media_type="image/png")
    if page.bbox:
        panel["bbox"] = [str(coord) for coord in page.bbox]
        panel["bbox_basis"] = page.bbox_basis
    else:
        panel["fallback"] = "Page only. Passage coordinates unavailable."
