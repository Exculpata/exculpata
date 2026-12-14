"""Bounded packet inventory, display ordering and track-local discontinuities."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
from decimal import Decimal
import heapq
from itertools import pairwise
import re
import struct
from tempfile import TemporaryFile

from .media_formats import MAX_TRACKS, byte_reader


PROBE_FIELDS = (
    "packet=stream_index,pts_time,dts_time,duration_time,flags,pos,size:"
    "packet_side_data=side_data_type,skip_samples,discard_padding:"
    "stream=index,codec_type,codec_name,channels,sample_rate:format_tags=creation_time"
)
_ROW = struct.Struct("<qq")
_MAX_PACKETS = 4_000_000
_MAX_CHANGES = 20_000
_MAX_REORDER = 256


def _ms(value):
    if value in (None, "N/A"):
        return None
    if not re.fullmatch(r"-?[0-9]{1,10}(?:\.[0-9]{1,9})?", value):
        raise ValueError("Invalid packet time")
    seconds = Decimal(value)
    if abs(seconds) > 10**9:
        raise ValueError("Clock outside inspection bounds")
    return round(seconds * 1000)


def _index(number):
    if type(number) is not int or not 0 <= number < MAX_TRACKS:
        raise ValueError("Unsupported track index")
    return number


def _changes(track, instant, previous, current):
    if previous:
        for key, before, after in zip(("codec", "sample_rate"), previous, current, strict=True):
            if before != after:
                yield dict(track=track, kind=key + "_change", start_ms=instant,
                           before=before, after=after)


def stream_transitions(rows):
    """Compare adjacent observed configurations within each track."""
    last, changes = {}, []
    for index, row in enumerate(rows, 1):
        if index > _MAX_PACKETS or not isinstance(row, dict):
            raise ValueError("Invalid configuration population")
        track = _index(row.get("track"))
        instant, rate, codec = row.get("pts_ms"), row.get("rate"), row.get("codec")
        if (type(instant) is not int or abs(instant) > 10**12 or type(rate) is not int
                or not 0 < rate <= 768000 or not isinstance(codec, str)
                or not re.fullmatch(r"[A-Za-z0-9._+-]{1,80}", codec)):
            raise ValueError("Invalid packet configuration")
        current = codec, rate
        changes.extend(_changes(track, instant, last.get(track), current))
        last[track] = current
        if len(changes) > _MAX_CHANGES:
            raise ValueError("Excessive configuration changes")
    return changes


def _mpeg_audio(header):
    """Use the header at the reported frame position. Never scan payload for sync words."""
    if len(header) != 4 or header[0] != 255 or header[1] & 0xe0 != 0xe0:
        return None
    version, layer = header[1] >> 3 & 3, header[1] >> 1 & 3
    frequency, bitrate = header[2] >> 2 & 3, header[2] >> 4
    if version == 1 or not layer or frequency == 3 or bitrate == 15:
        return None
    rate = (44100, 48000, 32000)[frequency] // {0: 4, 2: 2, 3: 1}[version]
    return "mp" + str(4 - layer), rate


def _lines(chunks):
    carry = b""
    for data in chunks:
        *rows, carry = (carry + data).split(b"\n")
        if len(carry) > 8192:
            raise ValueError("Excessive probe row")
        for row in rows:
            if not row:
                continue
            if len(row) > 8192:
                raise ValueError("Excessive probe row")
            yield row.decode("utf-8")
    if carry:
        raise ValueError("Incomplete probe row")


def _parse(line):
    kind, _, raw = line.partition("|")
    if kind == "format":
        # Only creation_time was requested. Escaped metadata is never a row.
        return kind, {"creation_time": raw.removeprefix("tag:creation_time=")}
    if kind not in {"packet", "stream"}:
        raise ValueError("Unrecognized probe row")
    fields = {}
    for field in raw.split("|"):
        name, sep, value = field.partition("=")
        if not name:
            continue
        name = name.rsplit(":", 1)[-1]
        if not sep and name in {"side_data", "side_datum"}:
            continue
        if name == "side_data_type":
            if value in {"New Extradata", "Param Change", "Parameter Change"}:
                fields["configuration"] = value
            continue
        if not sep or name in fields:
            raise ValueError("Incomplete or repeated packet field")
        fields[name] = value
    return kind, fields


def _nominal(counts):
    total = counts.total()
    if not total:
        return 0
    ranks = [(total - 1) // 2, total // 2]
    values, position = [], 0
    for step, n in sorted(counts.items()):
        position += n
        while ranks and position > ranks[0]:
            values.append(step)
            ranks.pop(0)
    return round(sum(values) / 2)


class _Track:
    def __init__(self, index, file):
        self.index, self.file = index, file
        self.events, self.issues = [], set()
        self.pending, self.deltas = [], Counter()
        self.count = self.points = self.skip = self.padding = 0
        self.first = self.last = self.last_dts = self.configuration = None

    def _add(self, event):
        if len(self.events) >= _MAX_CHANGES:
            raise ValueError("Excessive packet changes")
        self.events.append(event)

    def _flush(self):
        start, duration = heapq.heappop(self.pending)
        if self.first is None:
            self.first = start
        if self.last is not None:
            diff = start - self.last[0]
            if diff < 0:
                raise ValueError("Packet outside display-order window")
            if diff:
                self.deltas[diff] += 1
                if len(self.deltas) > 4096:
                    raise ValueError("Excessive interval diversity")
        self.file.write(_ROW.pack(start, duration))
        self.last = start, duration

    def packet(self, fields, mp3):
        flags = fields.get("flags")
        if not flags or "C" in flags or not re.fullmatch(r"[A-Z_]+", flags):
            raise ValueError("Invalid or corrupt packet")
        start, dts = _ms(fields.get("pts_time")), _ms(fields.get("dts_time"))
        duration = _ms(fields.get("duration_time")) or 0
        if duration < 0:
            raise ValueError("Invalid packet duration")
        skip = int(fields.get("skip_samples", 0))
        self.padding = int(fields.get("discard_padding", 0))
        if not 0 <= skip <= 10**8 or not 0 <= self.padding <= 10**8:
            raise ValueError("Invalid audio priming")
        if not self.count:
            self.skip = skip
        elif skip:
            self.issues.add("interior_priming")
        self.count += 1
        if dts is not None:
            if self.last_dts is not None and dts < self.last_dts:
                self._add(dict(kind="dts_reversal", prior_ms=self.last_dts, next_ms=dts,
                               start_ms=dts, end_ms=self.last_dts))
            self.last_dts = dts
        if start is None:
            return
        if "configuration" in fields:
            self._add(dict(kind="codec_configuration_change", start_ms=start,
                           basis=fields["configuration"]))
        if mp3 is not None:
            position, size = fields.get("pos"), int(fields.get("size", 0))
            pos = int(position) if position not in (None, "N/A") else -1
            length, read = mp3
            current = _mpeg_audio(read(pos, 4)) if 0 <= pos <= length - size and size >= 4 else None
            if not current:
                self.issues.add("frame_header_unreadable")
            else:
                for event in _changes(self.index, start, self.configuration, current):
                    self._add(dict(event, byte_offset=pos))
                self.configuration = current
        self.points += 1
        heapq.heappush(self.pending, (start, duration))
        if len(self.pending) > _MAX_REORDER:
            self._flush()

    def _timing(self):
        self.file.seek(0)
        while block := self.file.read(65536):
            yield from _ROW.iter_unpack(block)

    def finish(self, stream):
        kind = stream["codec_type"]
        while self.pending:
            self._flush()
        if self.points != self.count or not self.count:
            self.issues.add("incomplete_pts" if self.points else "missing_pts")
        if self.last_dts is None:
            self.issues.add("missing_dts")
        nominal = _nominal(self.deltas)
        for (start, duration), (following, _) in pairwise(self._timing()):
            expected = start + (duration or nominal)
            if following - expected > max(100, nominal):
                self._add(dict(kind="pts_gap", start_ms=expected, end_ms=following,
                               nominal_interval_ms=nominal))
            elif kind == "video" and nominal and following - start >= max(3 * nominal, nominal + 150):
                self._add(dict(kind="frame_interval_change", start_ms=start, end_ms=following,
                               nominal_interval_ms=nominal))
        for event in self.events:
            event.update(stream=kind, track=self.index)
        row = dict(index=self.index, type=kind, codec=stream.get("codec_name", "unknown"),
                   packets=self.count, timed_packets=self.points, inspected_ms=0,
                   nominal_interval_ms=nominal, start_ms=None, end_ms=None)
        if kind == "audio":
            rate = int(stream.get("sample_rate", 0))
            row.update(channels=int(stream.get("channels", 0)), sample_rate=rate)
            if not 0 < rate <= 768000:
                self.issues.add("sample_rate_unavailable")
        if self.points:
            start, end = self.first, self.last[0] + (self.last[1] or nominal)
            if kind == "audio" and rate:
                start += round(self.skip * 1000 / rate)
                end -= round(self.padding * 1000 / rate)
            if end <= start:
                self.issues.add("packet_duration_unresolved")
            else:
                row.update(start_ms=start, end_ms=end)
        row["issues"] = sorted(self.issues)
        return row


def packet_inventory(chunks, *, mp3=None):
    """Return only track summaries and observations after a complete packet pass."""
    with ExitStack() as stack:
        header = stack.enter_context(byte_reader(mp3)) if mp3 is not None else None
        tracks, streams = {}, {}
        created, count = None, 0
        for line in _lines(chunks):
            kind, fields = _parse(line)
            if kind == "format":
                if created is not None:
                    raise ValueError("Duplicate recording format")
                created = fields["creation_time"]
            elif kind == "stream":
                index = _index(int(fields["index"]))
                if index in streams:
                    raise ValueError("Duplicate recording stream")
                streams[index] = fields
            else:
                index = _index(int(fields["stream_index"]))
                if index not in tracks:
                    tracks[index] = _Track(index, stack.enter_context(TemporaryFile()))
                count += 1
                if count > _MAX_PACKETS:
                    raise ValueError("Excessive packet population")
                tracks[index].packet(fields, header)
        if not streams or not tracks.keys() <= streams.keys() or created is None:
            raise ValueError("Invalid packet inventory")
        result, events = [], []
        for index, stream in sorted(streams.items()):
            if stream["codec_type"] not in ("audio", "video"):
                continue
            track = tracks.get(index) or _Track(index, stack.enter_context(TemporaryFile()))
            result.append(track.finish(stream))
            events.extend(track.events)
            if len(events) > _MAX_CHANGES:
                raise ValueError("Excessive packet changes")
        if not result:
            raise ValueError("No recording tracks")
        return result, events, created
