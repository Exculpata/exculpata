"""Bounded local packet and signal review. A gap is not a cause determination."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
import csv
from datetime import datetime
from pathlib import Path
import io
import re
import time

from .media_formats import DEMUX, validate_movie
from .recording_packets import PROBE_FIELDS, packet_inventory, stream_transitions as stream_transitions
from .recording_signal import (
    MAX_SECONDS, inspect_pcm as inspect_pcm, inspect_pcm_chunks as inspect_pcm_chunks, measure_pcm,
)
from .recording_clocks import align_timeline as align_timeline, clock_bounds
from .forensic_process_helper import decode, media_input, pgm_pixels


_RATE = 8000

_STAMP = re.compile(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:?[0-5][0-9])(?![0-9])")


def overlay_delta(created: str, recognized: str) -> int | None:
    """Compare only one offset-qualified clock. OCR cannot establish clock accuracy."""
    candidates = _STAMP.findall(recognized)
    if len(candidates) != 1 or not _STAMP.fullmatch(created):
        return None
    if any(stamp.endswith(("-00:00", "-0000")) for stamp in (created, candidates[0])):
        return None
    try:
        elapsed = datetime.fromisoformat(candidates[0]) - datetime.fromisoformat(created)
    except ValueError:
        return None
    return elapsed.days * 86_400_000 + elapsed.seconds * 1000 + elapsed.microseconds // 1000


def _overlay_review(source, raw, created, start_ms, findings, gaps, *, track=None):
    try:
        frame = decode("ffmpeg", [
            "-v", "level+error", "-nostdin", "-xerror", "-threads", "1", *source,
            "-map", f"0:{track}" if track is not None else "0:v:0", "-an", "-frames:v", "1",
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease",
            "-threads", "1", "-c:v", "pgm", "-f", "image2pipe", "pipe:1",
        ], raw, limit=1_000_000)
        width, height, _ = pgm_pixels(frame)
        if width > 1280 or height > 720:
            raise ValueError("Oversized video frame")
        words = decode("tesseract", ["stdin", "stdout", "--psm", "11"], frame, limit=100_000)
        difference = overlay_delta(created, words.decode())
    except (ValueError, TypeError):
        difference = None
    if difference is None:
        gaps.append(("" if track is None else f"track_{track}_") + "first_frame_overlay_clock_unresolved")
    elif abs(difference) >= 1000:
        findings.append(dict(kind="first_frame_clock_difference", frame_ms=start_ms, track=track,
                             difference_from_creation_ms=difference, basis="first frame OCR candidate"))


def recording_review(suffix: str, raw: bytes | Path, findings: list, gaps: list) -> list[dict]:
    """Publish measurements only after the corresponding decoder pass succeeds."""
    demux = DEMUX[suffix]
    if demux == "mov":
        validate_movie(raw)
    with media_input(demux, raw) as (source, stdin):
        def packets(chunks):
            return packet_inventory(chunks, mp3=raw if demux == "mp3" else None)

        inventory = decode("ffprobe", [
            "-v", "level+error", "-show_entries", PROBE_FIELDS,
            "-of", "compact=p=1:nk=0", *source,
        ], stdin, limit=512 * 1024**2, timeout=300, consume=packets)
        if not isinstance(inventory, tuple) or len(inventory) != 3:
            raise ValueError("Invalid recording inventory")
        tracks, events, created = inventory
        _review(tracks, events, created, source, stdin, gaps)
    findings.extend(events)
    return tracks


def _issue(track, reason, gaps):
    track["issues"].append(reason)
    gaps.append(f"track_{track['index']}_{reason}")


def _signal_review(track, source, stdin, deadline):
    channels = track["channels"]
    span = track["end_ms"] - track["start_ms"]
    remaining = min(300, int(deadline - time.monotonic()))
    if not 1 <= channels <= 8 or span > MAX_SECONDS * 1000 or remaining <= 0:
        return None, "pcm_budget"

    def signal(chunks):
        return measure_pcm(chunks, sample_rate=_RATE, channels=channels)

    signals, duration = decode("ffmpeg", [
        "-v", "level+error", "-nostdin", "-xerror", "-threads", "1", *source,
        "-map", f"0:{track['index']}", "-vn", "-ar", str(_RATE), "-ac", str(channels),
        "-f", "s16le", "pipe:1",
    ], stdin, limit=2 * channels * _RATE * MAX_SECONDS, timeout=remaining, consume=signal)
    track["decoded_ms"] = duration
    if abs(duration - span) > 250:
        return None, "pcm_timing_unresolved"
    track["inspected_ms"] = duration
    return signals, None


def _compare_clocks(audio, video, findings):
    left = audio["start_ms"] - video["start_ms"]
    right = audio["end_ms"] - video["end_ms"]
    pair = dict(track=audio["index"], video_track=video["index"])
    if left > 250:
        findings.append(dict(kind="leading_audio_gap", start_ms=video["start_ms"],
                             end_ms=audio["start_ms"], **pair))
    if max(abs(left), abs(right), abs(right - left)) > 250:
        findings.append(dict(kind="desync", start_ms=min(audio["start_ms"], video["start_ms"]),
                             end_ms=max(audio["end_ms"], video["end_ms"]),
                             start_offset_ms=left, end_offset_ms=right, relative_change_ms=right - left,
                             basis="Packet extents only. A duration difference has multiple possible causes.",
                             **pair))


def _active(video, signal, missing):
    start, end = signal["start_ms"], signal["end_ms"]
    if video["start_ms"] > start or video["end_ms"] < end:
        return False
    # Packet gaps are sorted disjoint intervals in presentation order.
    pos = bisect_right(missing, start, key=lambda interval: interval[1])
    return pos == len(missing) or missing[pos][0] >= end


def _review(tracks, events, created, source, stdin, gaps):
    deadline = time.monotonic() + 600
    videos, audios = [], []
    missing = defaultdict(list)
    unresolved = set()
    for event in events:
        index, kind = event["track"], event["kind"]
        if kind == "pts_gap":
            missing[index].append((event["start_ms"], event["end_ms"]))
        if kind in {"pts_gap", "dts_reversal", "codec_change", "sample_rate_change",
                    "codec_configuration_change"}:
            unresolved.add(index)
    for track in tracks:
        gaps.extend(f"track_{track['index']}_{issue}" for issue in track["issues"])
        if track["start_ms"] is None or track["issues"]:
            continue
        if track["type"] == "video":
            videos.append(track)
            track["inspected_ms"] = track["end_ms"] - track["start_ms"] - sum(
                end - start for start, end in missing[track["index"]])
            if created:
                _overlay_review(source, stdin, created, track["start_ms"], events, gaps, track=track["index"])
        else:
            audios.append(track)
    if not audios:
        gaps.append("audio_unavailable")
    for track in audios:
        for video in videos:
            _compare_clocks(track, video, events)
        if track["index"] in unresolved:
            _issue(track, "noncontinuous_audio_pcm_placement_unresolved", gaps)
            continue
        try:
            signals, issue = _signal_review(track, source, stdin, deadline)
        except (OSError, ValueError):
            if len(audios) == 1:
                raise
            _issue(track, "audio_decode_incomplete", gaps)
            continue
        if issue:
            _issue(track, issue, gaps)
            continue
        for signal in signals:
            signal["start_ms"] += track["start_ms"]
            signal["end_ms"] += track["start_ms"]
            active = [v["index"] for v in videos if _active(v, signal, missing[v["index"]])]
            events.append(dict(signal, stream="audio", track=track["index"], video_active=bool(active),
                               video_tracks=active))


def align_streams(anchors: list[dict]) -> dict:
    """Intersect permissible constant offsets. Retain every proposed calibration."""
    intervals = defaultdict(list)
    gaps, accepted = [], []
    for item in anchors:
        stream = item.get("stream")
        if not isinstance(stream, str) or not stream.strip():
            raise ValueError("A stream identity is required")
        if any(type(item.get(field)) is not int for field in ("master_ms", "local_ms", "uncertainty_ms")):
            raise ValueError("Calibration times must be integer milliseconds")
        delta = item["master_ms"] - item["local_ms"]
        radius = item["uncertainty_ms"]
        if radius < 0:
            raise ValueError("Negative clock uncertainty")
        cited = isinstance(item.get("support"), str) and item["support"].strip()
        if not cited and item.get("confirmed") is not True:
            gaps.append(f"{stream}: unconfirmed anchor")
            continue
        intervals[stream].append((delta - radius, delta + radius))
        accepted.append(dict(item))
    offsets = {}
    for stream, pairs in intervals.items():
        early, late = max(x for x, _ in pairs), min(y for _, y in pairs)
        if early > late:
            gaps.append(f"{stream}: inconsistent calibration")
        else:
            offsets[stream] = [early, late]
    if not anchors:
        gaps.append("Calibration unavailable")
    return dict(offsets=offsets, gaps=gaps, anchors=accepted)

_CALIBRATION = ["stream", "local_ms", "master_ms", "uncertainty_ms"]


def calibration_rows(suffix: str, raw: bytes):
    """Accept exact structured records only. A malformed row invalidates the table."""
    try:
        data = io.StringIO(raw.decode("utf-8-sig"), newline="")
        rows = csv.reader(data, delimiter="," if suffix == ".csv" else "\t", strict=True)
        header = next(rows, [])
        if header not in (_CALIBRATION, [*_CALIBRATION, "max_ppm"]):
            return None
        return rows, len(header)
    except csv.Error as exc:
        raise ValueError("Calibration table unreadable") from exc


def table_alignment(suffix: str, raw: bytes, digest: str) -> dict | None:
    rows = calibration_rows(suffix, raw)
    if rows is None:
        return None
    rows, width = rows
    records, rates = [], set()
    try:
        for index, row in enumerate(rows, 2):
            if (index > 10001 or len(row) != width or not re.fullmatch(r"[\w .:+-]{1,100}", row[0])
                    or not all(re.fullmatch(r"-?[0-9]{1,16}", field) for field in row[1:])):
                raise ValueError("Malformed calibration record")
            if width == 5:
                rates.add(int(row[4]))
            records.append(dict(stream=row[0], local_ms=int(row[1]), master_ms=int(row[2]),
                                uncertainty_ms=int(row[3]), support=f"Row {index}", sha256=digest))
    except csv.Error as exc:
        raise ValueError("Calibration table unreadable") from exc
    if width == 5:
        if len(rates) != 1:
            raise ValueError("One explicit rate bound required")
        return clock_bounds(records, max_ppm=rates.pop())
    return align_streams(records)
