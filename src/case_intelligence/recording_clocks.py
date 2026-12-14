"""Outward millisecond intervals for clocks constrained by cited observations."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from itertools import pairwise
import math

_MILLION = 1_000_000
_TIME_LIMIT = 10**16
_EVENT_KINDS = {"transcript", "report", "silence", "digital_silence", "low_floor", "pts_gap",
                "dts_reversal", "sample_rate_change", "codec_change", "codec_configuration_change",
                "frame_interval_change", "recording", "video", "audio", "desync"}


def _integer(value):
    if type(value) is not int or abs(value) > _TIME_LIMIT:
        raise ValueError("A bounded integer timestamp is required")
    return value


def _stream(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("A clock identifier is required")
    return value


def _support(row):
    value = row.get("support", "")
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Invalid anchor support")
    return value.strip()


class _Envelope:
    """Maximum of lines with integer coefficients and rational crossings."""

    def __init__(self, lines):
        by_slope = {}
        for m, b in lines:
            by_slope[m] = max(b, by_slope.get(m, b))
        self.lines, self.starts = [], []
        for m, b in sorted(by_slope.items()):
            while self.lines:
                last_m, last_b = self.lines[-1]
                start = Fraction(last_b - b, m - last_m)
                if not self.starts or start > self.starts[-1]:
                    self.starts.append(start)
                    break
                self.starts.pop()
                self.lines.pop()
            self.lines.append((m, b))

    def __call__(self, x):
        slope, intercept = self.lines[bisect_right(self.starts, x)]
        return slope * x + intercept


def _minimum(vertices, local):
    # Adding local * drift to a convex envelope preserves convexity.
    def value(i):
        drift, offset = vertices[i]
        return offset + local * drift
    lo, hi = 0, len(vertices) - 1
    while lo < hi:
        middle = (lo + hi) // 2
        if value(middle) <= value(middle + 1):
            hi = middle
        else:
            lo = middle + 1
    return value(lo)


class _Clock:
    def __init__(self, anchors, maximum):
        self.anchors = anchors
        self.extent = [min(row["local_ms"] for row in anchors), max(row["local_ms"] for row in anchors)]

        def constraints(sign):
            for row in anchors:
                t = row["local_ms"]
                delta = row["master_ms"] - t
                yield -sign * t, _MILLION * (sign * delta - row["uncertainty_ms"])

        low, negative_high = _Envelope(constraints(1)), _Envelope(constraints(-1))
        points = {Fraction(-maximum), Fraction(maximum)}
        for hull in (low, negative_high):
            points.update(x for x in hull.starts if -maximum < x < maximum)
        slack = [(x, low(x) + negative_high(x)) for x in sorted(points)]
        # Feasibility requires max(lower) <= min(upper). The difference
        # is linear between consecutive vertices, so crossings are exact.
        feasible = {x for x, error in slack if error <= 0}
        for (left, a), (right, b) in pairwise(slack):
            if a * b < 0:
                feasible.add(left - a * (right - left) / (b - a))
        self.low = [(x, low(x)) for x in sorted(feasible)]
        self.negative_high = [(x, negative_high(x)) for x in sorted(feasible)]

    def project(self, time):
        earliest = _minimum(self.low, time) / _MILLION
        latest = -_minimum(self.negative_high, -time) / _MILLION
        return earliest + time, latest + time

    def summary(self):
        early, late = self.project(0)
        minimum, maximum = self.low[0][0], self.low[-1][0]
        return dict(ppm=[math.floor(minimum), math.ceil(maximum)], exact_ppm=[str(minimum), str(maximum)],
                    offset_ms=[math.floor(early), math.ceil(late)], exact_offset_ms=[str(early), str(late)],
                    local_extent_ms=self.extent, anchors=self.anchors)

    def interval(self, local, radius):
        return [math.floor(self.project(local - radius)[0]), math.ceil(self.project(local + radius)[1])]


def _calibrate(anchors, max_ppm):
    if not 0 <= _integer(max_ppm) < _MILLION:
        raise ValueError("Clock rates must remain positive")
    groups, gaps, accepted = defaultdict(list), [], []
    for index, row in enumerate(anchors, 1):
        if index > 10_000 or not isinstance(row, dict):
            raise ValueError("Invalid calibration population")
        key = _stream(row.get("stream"))
        if key == "master" or type(row.get("confirmed", True)) is not bool:
            raise ValueError("Invalid calibration identity")
        _integer(row.get("master_ms"))
        _integer(row.get("local_ms"))
        if _integer(row.get("uncertainty_ms")) < 0:
            raise ValueError("Negative uncertainty")
        support = _support(row)
        if not support or row.get("confirmed") is False:
            gaps.append(f"{key} · anchor {index} · {support or 'uncited'} · unverified")
            continue
        item = dict(row)
        groups[key].append(item)
        accepted.append(item)
    clocks = {}
    for key, rows in groups.items():
        clock = _Clock(rows, max_ppm)
        if clock.low:
            clocks[key] = clock
        else:
            gaps.append(f"{key} · inconsistent offset or drift · " + " · ".join(r["support"] for r in rows))
    if not groups and not gaps:
        gaps.append("Calibration unavailable")
    mapped = {k: v.summary() for k, v in clocks.items()}
    return clocks, dict(streams=mapped, anchors=accepted, gaps=gaps, max_ppm=max_ppm,
                        offsets={k: model["offset_ms"] for k, model in mapped.items()},
                        assumption="Linear clock within the supplied rate limit. The offset is measured at local zero.")


def clock_bounds(anchors, *, max_ppm):
    """Intersect all timing strips with the stated rate range. Keep conflicts separate."""
    return _calibrate(anchors, max_ppm)[1]


def align_timeline(anchors, events, *, max_ppm):
    """Project both ends of each clip over the joint feasible offset and drift region."""
    clocks, result = _calibrate(anchors, max_ppm)
    timeline, unresolved = [], []
    citations = 0
    for number, supplied in enumerate(events, 1):
        if number > 25_000 or not isinstance(supplied, dict):
            raise ValueError("Invalid timeline population")
        row = dict(supplied)
        key, support = _stream(row.get("stream")), _support(row)
        kind = row.get("kind")
        start, end = _integer(row.get("start_ms")), _integer(row.get("end_ms"))
        radius = _integer(row.get("uncertainty_ms", 0))
        if (kind not in _EVENT_KINDS or not support or end < start or radius < 0
                or any(type(row.get(flag, True)) is not bool for flag in ("asr", "diarization"))):
            raise ValueError("Timeline requires a cited clip and valid uncertainty")
        if kind == "transcript":
            row.setdefault("asr", True)
            row.setdefault("diarization", True)
        if key == "master":
            row.update(master_start=[start - radius, start + radius], master_end=[end - radius, end + radius],
                       clock_support=[], extrapolated=False)
        elif key in clocks and citations + len(clocks[key].anchors) <= 100_000:
            clock = clocks[key]
            citations += len(clock.anchors)
            row.update(master_start=clock.interval(start, radius), master_end=clock.interval(end, radius),
                       clock_support=[r["support"] for r in clock.anchors],
                       extrapolated=start - radius < clock.extent[0] or end + radius > clock.extent[1])
        else:
            issue = "clock unresolved" if key not in clocks else "timeline citation budget"
            result["gaps"].append(f"{key} · {support} · {issue}")
            unresolved.append(supplied)
            continue
        timeline.append(row)
    result.update(events=sorted(timeline, key=lambda row: (*row["master_start"], *row["master_end"])),
                  unresolved=unresolved)
    return result
