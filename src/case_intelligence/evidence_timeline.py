"""Join authenticated recording clocks, transcript turns and dated report passages."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import PurePosixPath
import re

from .artifact_inspection import get_artifact_report, is_calibration_document
from .case_assistant_calculations import AssistantToolError, SourceRef
from .case_assistant_verification import is_directive
from .evidence_clock_values import read_clock
from .media_segments import transcript_units
from .proof_extraction import iter_native_units
from .recording_clocks import align_timeline
from .upload_contracts import is_media_type


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MASTER = re.compile(r"^\[master_ms=(-?[0-9]{1,15})(?:\s+uncertainty_ms=([0-9]{1,9}))?\]\s+(.+)$")
_REPORT = {".pdf", ".docx", ".txt"}


def narrative_candidate(doc):
    """A scheduling hint. Actual timing assertions require native source replay."""
    if PurePosixPath(doc.display_name).suffix.casefold() not in _REPORT or doc.state != "ready":
        return False
    try:
        return any("[master_ms=" in u.text or read_clock(u.text).raw for u in doc.iter_parsed_units())
    except (OSError, RuntimeError, ValueError):
        return False


def _identity(doc):
    return dict(document_id=doc.document_id, source_version_id=doc.version_id, sha256=doc.digest)


def _read(backend, mid, doc):
    read = backend.read_source(mid, doc.document_id, start_page=1, end_page=None)
    if read is None or read.document_id != doc.document_id or read.truncated:
        raise AssistantToolError("Incomplete timing source.")
    for page in read.pages:
        if (page.source_version_id != doc.version_id or not page.location or
                page.excerpt_digest != sha256(page.text.encode()).hexdigest()):
            raise AssistantToolError("Timing source changed.")
    return read.pages


def _ref(doc, page):
    return asdict(SourceRef(doc.document_id, doc.display_name, page.location, doc.version_id, page.excerpt_digest))


def _report_time(line):
    reading = read_clock(line)
    if "[master_ms=" in line:
        match = _MASTER.fullmatch(line)
        if not match or reading.raw or line.count("[master_ms=") != 1:
            raise ValueError("ambiguous master time")
        return int(match[1]), int(match[1]), int(match[2] or 0), match[3], ""
    if not reading.raw:
        return None
    if reading.instant is None:
        raise ValueError(reading.reason)
    delta = reading.instant - _EPOCH
    micros = (delta.days * 86400 + delta.seconds) * 10**6 + delta.microseconds
    fraction = re.search(r":\d\d:\d\d(?:\.([0-9]+))?", reading.raw)
    resolution = 60_000_000 if not fraction else 10 ** (6 - len(fraction[1] or ""))
    return micros // 1000, (micros + resolution - 1) // 1000, 0, line, reading.correction


def _narrative(backend, mid, store, doc, gaps, refs, *, wait):
    key = doc.document_id
    withheld = set()
    if doc.media_type == "application/pdf":
        report = get_artifact_report(backend, mid, doc, wait=wait)
        if report["status"] in ("pending", "withheld") or not report.get("coverage"):
            gaps.append(f"{key} · PDF inspection unresolved")
            return
        withheld = {row["page"] for row in report["findings"] if row["kind"] == "obscured_text"}
        coverage = report["coverage"]
        if coverage["compared_pages"] != coverage["total_pages"]:
            gaps.append(f"{key} · incomplete PDF visibility review")
            return
    pages = _read(backend, mid, doc)
    try:
        path = store.source_path(key, verify_digest=True)
        identity = dict(source_name=doc.display_name, media_type=doc.media_type,
                        original_sha256=doc.digest, units=len(pages), page_count=doc.page_count)
        if list(iter_native_units(identity, path)) != [(p.page_number, p.text) for p in pages]:
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        gaps.append(f"{key} · report passages could not be replayed from the original")
        return
    for page in pages:
        if page.page_number in withheld:
            gaps.append(f"{key} · {page.location} · check possible obscured text before timing review")
            continue
        cited = False
        for number, text in enumerate(page.text.splitlines(), 1):
            support = f"{key} · {page.location} · passage line {number}"
            if is_directive(text):
                gaps.append(f"{support} · instruction-like text excluded")
                continue
            try:
                clock = _report_time(text.strip())
            except ValueError as error:
                gaps.append(f"{support} · {error}")
                continue
            if clock is None:
                continue
            start, end, radius, body, correction = clock
            if not cited:
                refs.append(_ref(doc, page))
                cited = True
            yield dict(**_identity(doc), kind="report", stream="master", support=support,
                       location=page.location, excerpt_digest=page.excerpt_digest, line=number,
                       text=body, start_ms=start, end_ms=end, uncertainty_ms=radius, correction=correction)


def _transcript(backend, mid, doc, key, refs, gaps):
    workspace = backend.bench.workspace
    identity = mid, doc.document_id, doc.version_id
    job = workspace.media_job(*identity)
    transcript = workspace.media_transcript(*identity)
    if (job is None or transcript is None or job.media_job_id != transcript.media_job_id
            or job.source_sha256 != doc.digest or job.byte_size != doc.size or job.duration_ms != doc.duration_ms):
        gaps.append(f"{doc.document_id} · no verified transcript for this original")
        return
    segments = workspace.transcript_segments(*identity)
    units = transcript_units(segments)
    if len(segments) != transcript.segment_count or units != tuple(doc.iter_parsed_units()):
        gaps.append(f"{doc.document_id} · transcript projection unavailable or stale")
        return
    pages = _read(backend, mid, doc)
    if (len(pages) != len(units) or any(p.text != u.text or p.page_number != u.number
                                       for p, u in zip(pages, units, strict=True))):
        raise AssistantToolError("Transcript passages changed.")
    for segment, page in zip(segments, pages, strict=True):
        support = f"{doc.document_id} · transcript turn {page.page_number} · {page.location}"
        if segment.end_ms > doc.duration_ms or is_directive(page.text):
            gaps.append(f"{support} · outside recording or instruction-like text")
            continue
        refs.append(_ref(doc, page))
        yield dict(**_identity(doc), stream=key, start_ms=segment.start_ms, end_ms=segment.end_ms,
                   support=support, kind="transcript", location=page.location, asr=True, diarization=True,
                   text=segment.current_text, excerpt_digest=page.excerpt_digest, segment_id=segment.segment_id,
                   text_revision=segment.current_revision, speaker_revision=segment.speaker_revision,
                   low_confidence=bool(segment.low_confidence), overlap=bool(segment.overlap))
    if workspace.transcript_segments(*identity) != segments:
        raise AssistantToolError("Transcript changed during alignment.")


def _recording(backend, mid, doc, key, refs, gaps, *, wait):
    report = get_artifact_report(backend, mid, doc, wait=wait)
    gaps.extend(f"{doc.document_id} · {gap}" for gap in report["gaps"])
    tracks = report.get("tracks", [])
    if tracks and all(t["start_ms"] is not None for t in tracks):
        origin = min(t["start_ms"] for t in tracks)
        for item in report["findings"]:
            if "start_ms" not in item:
                continue
            start, end = item["start_ms"] - origin, item.get("end_ms", item["start_ms"]) - origin
            support = f"{doc.document_id} · track {item['track']} · {start}–{end} ms"
            if not 0 <= start <= end <= doc.duration_ms:
                gaps.append(f"{support} · outside verified clip extent")
                continue
            yield dict(**_identity(doc), kind=item["kind"], start_ms=start, end_ms=end, stream=key,
                       track=item["track"], recording_origin_ms=origin, support=support, location=support)
    else:
        gaps.append(f"{doc.document_id} · recording clock origin unresolved")
    yield from _transcript(backend, mid, doc, key, refs, gaps)


def _anchor_groups(backend, mid, calibrations, bindings, refs, gaps, *, wait):
    anchors, rates = defaultdict(list), defaultdict(list)
    for doc in calibrations:
        result = get_artifact_report(backend, mid, doc, wait=wait)
        alignment = result.get("alignment")
        gaps.extend(f"{doc.document_id} · {gap}" for gap in result["gaps"])
        if not alignment:
            gaps.append(f"{doc.document_id} · calibration not readable or pending")
            continue
        refs.extend(_ref(doc, page) for page in _read(backend, mid, doc))
        for row in alignment["anchors"]:
            stream = row["stream"]
            support = f"{doc.document_id} · {row['support']}"
            if len(bindings.get(stream, ())) != 1:
                gaps.append(f"{support} · no unique recording digest in this selection")
                continue
            anchors[stream].append(dict(row, document_id=doc.document_id, source_version_id=doc.version_id,
                                        support=support, location=row["support"]))
            rates[stream].append(alignment.get("max_ppm", 0))
    return anchors, rates


def compile_timeline(backend, mid, docs, refs, *, wait):
    """Return the common-clock review and IDs consumed outside the passage-table grammar."""
    store = backend.bench.source_store(backend.bench.workspace.get_matter_by_id(mid, backend.actor_id))
    docs = [docs[k] for k in sorted(docs)]
    calibrations = [doc for doc in docs if is_calibration_document(store, doc)]
    bindings = defaultdict(list)
    for doc in docs:
        if is_media_type(doc.media_type):
            bindings["sha256:" + doc.digest].append(doc)
    if not bindings and not calibrations:
        return None, set()
    consumed = {doc.document_id for doc in calibrations}
    gaps, events, unresolved, streams, anchors = [], [], [], {}, []
    groups, rates = _anchor_groups(backend, mid, calibrations, bindings, refs, gaps, wait=wait)
    for key, items in bindings.items():
        for doc in items:
            consumed.add(doc.document_id)
            records = _recording(backend, mid, doc, key, refs, gaps, wait=wait)
            result = align_timeline(groups[key], records, max_ppm=min(rates[key], default=0))
            for field, target in (("events", events), ("unresolved", unresolved), ("anchors", anchors)):
                target.extend(result[field])
            gaps.extend(f"{doc.document_id} · {gap}" for gap in result["gaps"])
            streams.update({name: dict(model, max_ppm=result["max_ppm"]) for name, model in result["streams"].items()})
    for doc in docs:
        if doc.document_id in consumed or not narrative_candidate(doc):
            continue
        consumed.add(doc.document_id)
        for row in _narrative(backend, mid, store, doc, gaps, refs, wait=wait):
            start, end, radius = row["start_ms"], row["end_ms"], row["uncertainty_ms"]
            events.append(dict(row, master_start=[start - radius, start + radius],
                               master_end=[end - radius, end + radius], clock_support=[], extrapolated=False))
    events.sort(key=lambda x: (*x["master_start"], *x["master_end"], x["support"]))
    return dict(events=events, gaps=gaps, anchors=anchors, streams=streams, unresolved=unresolved,
                assumption="Master time in milliseconds. Dated passages use UTC Unix time. Check the shared time origin. "
                           "Speech recognition and speaker separation are uncertain. No speaker identity is inferred."), consumed
