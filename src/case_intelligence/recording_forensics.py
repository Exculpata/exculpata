"""Bounded local packet and signal review. A gap is not a cause determination."""
from __future__ import annotations

from itertools import pairwise
from array import array
from collections import defaultdict
import csv
from datetime import datetime
from decimal import Decimal
import io
import json
import math
import re
from statistics import median
import struct
import sys

from .forensic_process_helper import decode, media_input, pgm_pixels


DEMUX = {
    ".mkv": "matroska", ".webm": "matroska", ".mp4": "mov", ".mov": "mov", ".m4a": "mov",
    ".wav": "wav", ".ogg": "ogg", ".opus": "ogg", ".mp3": "mp3",
}
_MAX_SECONDS = 600
_RATE = 8000


def inspect_pcm(pcm: bytes, *, sample_rate: int, channels: int = 1) -> list[dict]:
    """Group sustained floor changes by 10 ms frames, measuring all channels jointly.

    RMS is in signed 16-bit PCM units. A zero floor has no finite decibel ratio.
    Measuring channels separately before aggregation avoids phase cancellation.
    """
    if (not isinstance(pcm, bytes) or not pcm or type(channels) is not int or not 1 <= channels <= 8
            or type(sample_rate) is not int or not 100 <= sample_rate <= 192000
            or sample_rate % 100 or len(pcm) % (2 * channels)):
        raise ValueError("Expected whole signed 16-bit little-endian PCM frames")
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    width = sample_rate // 100 * channels
    power = []
    for index in range(0, len(samples), width):
        frame = samples[index:index + width]
        power.append(sum(sample * sample for sample in frame) / len(frame))
    active = [mean for mean in power if mean >= 32**2]
    reference = math.sqrt(median(active)) if active else 0
    floor = (reference / 100) ** 2
    results = []
    start = None
    for index, mean in enumerate([*power, float("inf")]):
        if mean <= floor:
            if start is None:
                start = index
            continue
        if start is None:
            continue
        end_ms = min(10 * index, len(samples) * 1000 // (sample_rate * channels))
        if end_ms - start * 10 >= 1000:
            rms = math.sqrt(sum(power[start:index]) / (index - start))
            results.append(dict(
                kind="digital_silence" if rms == 0 else "low_floor",
                start_ms=start * 10, end_ms=end_ms, rms=round(rms, 5),
                reference_rms=round(reference, 5),
                drop_db=round(20 * math.log10(reference / rms), 3) if rms and reference else None,
            ))
        start = None
    return results


def _ms(value) -> int:
    seconds = Decimal(str(value))
    if not seconds.is_finite() or abs(seconds) > 10**9:
        raise ValueError("Clock outside inspection bounds")
    return round(seconds * 1000)


def _continuity(track: dict, packets: list[dict], findings: list[dict], gaps: list[str]):
    kind = track["codec_type"]
    timestamps = [(_ms(packet["pts_time"]), _ms(packet.get("duration_time", 0)))
                  for packet in packets if "pts_time" in packet]
    if not timestamps:
        gaps.append(f"{kind}_missing_pts")
        return None
    if len(timestamps) != len(packets):
        gaps.append(f"{kind}_incomplete_pts")
    # Display order can differ from decode order for B-frames.
    ordered = sorted(timestamps)
    durations = [b[0] - a[0] for a, b in pairwise(ordered) if b[0] > a[0]]
    nominal = round(median(durations)) if durations else 0
    dts = [_ms(p["dts_time"]) for p in packets if "dts_time" in p]
    if not dts:
        gaps.append(f"{kind}_missing_dts")
    for earlier, later in pairwise(dts):
        if later < earlier:
            findings.append(dict(kind="dts_reversal", stream=kind, prior_ms=earlier, next_ms=later))
    for (start, duration), (following, _) in pairwise(ordered):
        expected = start + (duration or nominal)
        if following - expected > max(100, nominal):
            findings.append(dict(kind="pts_gap", stream=kind, start_ms=expected, end_ms=following,
                                 nominal_interval_ms=nominal))
        elif kind == "video" and nominal and following - start >= max(3 * nominal, nominal + 150):
            findings.append(dict(kind="frame_interval_change", stream=kind, start_ms=start,
                                 end_ms=following, nominal_interval_ms=nominal))
    start = ordered[0][0]
    if kind == "audio":
        # The decoder removes leading priming samples before emitting PCM.
        for item in packets[0].get("side_data_list", []):
            skip = item.get("skip_samples", 0)
            if skip:
                rate = int(track["sample_rate"])
                if type(skip) is not int or skip < 0 or rate <= 0:
                    raise ValueError("Invalid audio priming")
                start += round(Decimal(skip) * 1000 / rate)
    return start, ordered[-1][0] + (ordered[-1][1] or nominal)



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


def _overlay_review(source, raw, created, start_ms, findings, gaps):
    try:
        frame = decode("ffmpeg", [
            "-v", "level+error", "-nostdin", "-xerror", "-threads", "1", *source,
            "-map", "0:v:0", "-an", "-frames:v", "1",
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
        gaps.append("first_frame_overlay_clock_unresolved")
    elif abs(difference) >= 1000:
        findings.append(dict(kind="first_frame_clock_difference", frame_ms=start_ms,
                             difference_from_creation_ms=difference, basis="first frame OCR candidate"))


def _validate_movie(raw: bytes) -> None:
    """Check atom boundaries and require self-contained data reference entries."""
    remaining = 16384

    def atoms(data):
        nonlocal remaining
        while data:
            remaining -= 1
            if remaining < 0 or len(data) < 8:
                raise ValueError("Invalid or excessive movie atoms")
            size, kind = struct.unpack_from(">I4s", data)
            start = 8
            if size == 1:
                if len(data) < 16:
                    raise ValueError("Incomplete movie atom")
                size, = struct.unpack_from(">Q", data, 8)
                start = 16
            elif size == 0:
                size = len(data)
            if not start <= size <= len(data):
                raise ValueError("Incomplete movie atom")
            yield kind, data[start:size]
            data = data[size:]

    def inspect(data, path):
        for kind, body in atoms(data):
            if kind != path[0]:
                continue
            if len(path) > 1:
                inspect(body, path[1:])
                continue
            if len(body) < 8 or body[:4] != bytes(4):
                raise ValueError("Invalid data reference table")
            count = 0
            for entry, flags in atoms(body[8:]):
                if entry not in (b"url ", b"alis") or flags != b"\0\0\0\1":
                    raise ValueError("External movie reference")
                count += 1
            if not count or count != int.from_bytes(body[4:8], "big"):
                raise ValueError("Invalid data reference count")

    inspect(memoryview(raw), (b"moov", b"trak", b"mdia", b"minf", b"dinf", b"dref"))


def recording_review(suffix: str, raw: bytes, findings: list, gaps: list) -> None:
    """Use only the verified bytes and the explicitly selected demuxer."""
    demux = DEMUX[suffix]
    if demux == "mov":
        _validate_movie(raw)
    with media_input(demux, raw) as (source, stdin):
        _review(source, stdin, findings, gaps)


def _review(source, raw, findings, gaps):
    metadata = json.loads(decode("ffprobe", [
        "-v", "level+error", "-show_entries",
        "packet=stream_index,pts_time,dts_time,duration_time,flags:packet_side_data=skip_samples:"
        "stream=index,codec_type,channels,sample_rate:format_tags=creation_time",
        "-of", "json", *source,
    ], raw, limit=16 * 1024**2))
    if (not isinstance(metadata, dict) or not isinstance(metadata.get("packets"), list)
            or not isinstance(metadata.get("streams"), list)):
        raise ValueError("Invalid packet inventory")
    indices = set()
    for stream in metadata["streams"]:
        if (not isinstance(stream, dict) or type(stream.get("index")) is not int
                or stream["index"] < 0 or stream["index"] in indices):
            raise ValueError("Invalid stream identity")
        indices.add(stream["index"])
    packets = defaultdict(list)
    for packet in metadata["packets"]:
        if (not isinstance(packet, dict) or type(packet.get("stream_index")) is not int
                or packet["stream_index"] not in indices or not isinstance(packet.get("flags"), str)
                or "C" in packet["flags"]):
            raise ValueError("Invalid or corrupt packet")
        packets[packet["stream_index"]].append(packet)
    periods = {}
    streams = {}
    for stream in metadata["streams"]:
        kind = stream["codec_type"]
        if kind not in ("video", "audio"):
            continue
        if kind in streams:
            gaps.append(f"additional_{kind}_track_not_inspected")
            continue
        streams[kind] = stream
        periods[kind] = _continuity(stream, packets[stream["index"]], findings, gaps)
    if not streams:
        raise ValueError("No recording tracks")
    video = periods.get("video")
    audio = periods.get("audio")
    created = metadata.get("format", {}).get("tags", {}).get("creation_time")
    if video and created:
        _overlay_review(source, raw, created, video[0], findings, gaps)
    if not audio:
        gaps.append("audio_unavailable")
        return
    if video and audio[0] - video[0] > 250:
        findings.append(dict(kind="leading_audio_gap", start_ms=video[0], end_ms=audio[0]))
    channels = streams["audio"].get("channels", 0)
    if type(channels) is not int or channels not in (1, 2) or audio[1] - audio[0] > _MAX_SECONDS * 1000:
        gaps.append("pcm_budget")
        return
    if any(row.get("stream") == "audio" and row["kind"] == "pts_gap" for row in findings):
        gaps.append("noncontinuous_audio_pcm_placement_unresolved")
        return
    pcm = decode("ffmpeg", [
        "-v", "level+error", "-nostdin", "-xerror", "-threads", "1", *source,
        "-map", "0:a:0", "-vn", "-ar", str(_RATE), "-f", "s16le", "pipe:1",
    ], raw, limit=2 * channels * _RATE * _MAX_SECONDS)
    span = len(pcm) * 1000 // (2 * channels * _RATE)
    if abs(span - (audio[1] - audio[0])) > 250:
        gaps.append("pcm_timing_unresolved")
        return
    for gap in inspect_pcm(pcm, sample_rate=_RATE, channels=channels):
        gap["start_ms"] += audio[0]
        gap["end_ms"] += audio[0]
        gap["video_active"] = bool(video and video[0] <= gap["start_ms"] and video[1] >= gap["end_ms"]
            and not any(row.get("stream") == "video" and row["kind"] == "pts_gap"
                        and row["start_ms"] < gap["end_ms"] and row["end_ms"] > gap["start_ms"]
                        for row in findings))
        findings.append(gap)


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
        if next(rows, []) != _CALIBRATION:
            return None
        return rows
    except csv.Error as exc:
        raise ValueError("Calibration table unreadable") from exc


def table_alignment(suffix: str, raw: bytes, digest: str) -> dict | None:
    rows = calibration_rows(suffix, raw)
    if rows is None:
        return None
    records = []
    try:
        for index, row in enumerate(rows, 2):
            if (index > 10001 or len(row) != 4 or not re.fullmatch(r"[\w .:+-]{1,100}", row[0])
                    or not all(re.fullmatch(r"-?[0-9]{1,16}", field) for field in row[1:])):
                raise ValueError("Malformed calibration record")
            records.append(dict(stream=row[0], local_ms=int(row[1]), master_ms=int(row[2]),
                                uncertainty_ms=int(row[3]), support=f"Row {index}", sha256=digest))
    except csv.Error as exc:
        raise ValueError("Calibration table unreadable") from exc
    return align_streams(records)
