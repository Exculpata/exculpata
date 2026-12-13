"""Conditional travel-time checks and communications review on cited, typed observations."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR, localcontext
import hashlib
from itertools import pairwise
import json
import re
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .case_assistant_table_ops import format_exact_decimal_value
from .case_assistant_verification import is_directive
from .evidence_clock_values import parse_iso_datetime, read_clock
from .solver_spans import checked_pages, table_rows

_PI = Decimal("3.14159265358979323846264338327950288419716939937510582097494459")
_MEAN_RADIUS = Decimal("6371008.8")
# The WGS84 meridional and prime vertical radii both exceed this many meters.
_MIN_RADIUS = Decimal("6335400")
_TICKS_PER_SECOND = 10**12
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_CONTACT_CHANNELS = frozenset({"sms", "chat", "cdr", "call", "email"})
_LOCATION_CHANNELS = frozenset({"alpr", "gps", "atm", "pos", "location"})
_TABLE_KEYS = {"event_id", "channel", "subject", "timestamp"}


def _number(value, *, bound: int, signed=False) -> Decimal:
    if not re.fullmatch(r"[+-]?[0-9]{1,10}(?:\.[0-9]{1,18})?", str(value)):
        raise ValueError("invalid fixed-point quantity")
    n = Decimal(value)
    if abs(n) > bound or (not signed and n < 0):
        raise ValueError("quantity outside permitted range")
    return n


def _sin(x: Decimal) -> Decimal:
    """Taylor series for reduced angles in [-pi, pi], including zero."""
    total = term = x
    for i in range(2, 180, 2):
        term = -term * x * x / (i * (i + 1))
        candidate = total + term
        if candidate == total:
            return total
        total = candidate
    raise ValueError("sine calculation did not converge")


def _angle(h: Decimal) -> Decimal:
    """Compute 2 asin(sqrt(h)) by half-angle reduction and the arctangent series."""
    if h <= 0:
        return Decimal(0)
    if h >= 1:
        return _PI
    x = h.sqrt() / (1 + (1 - h).sqrt())
    x = x / (1 + (1 + x * x).sqrt())
    total = term = x
    for i in range(3, 241, 2):
        term = -term * x * x
        candidate = total + term / i
        if candidate == total:
            return 8 * total
        total = candidate
    raise ValueError("angle calculation did not converge")


def haversine_m(lat1, lon1, lat2, lon2) -> Decimal:
    """Mean-radius spherical distance. The proof uses a smaller conservative bound."""
    with localcontext() as ctx:
        ctx.prec = 56
        a, b = (_number(v, bound=90, signed=True) for v in (lat1, lat2))
        x, y = (_number(v, bound=180, signed=True) for v in (lon1, lon2))
        delta = min(abs(x - y), 360 - abs(x - y))
        if a == b and (delta == 0 or abs(a) == 90):
            return Decimal(0)
        rad = _PI / 180
        h = _sin((a - b) * rad / 2) ** 2
        h += _sin((90 - a) * rad) * _sin((90 - b) * rad) * _sin(delta * rad / 2) ** 2
        return _MEAN_RADIUS * _angle(h)


def minimal_core(constraints: Sequence[Mapping]) -> list[int]:
    """Return indices of one inclusion-minimal negative cycle, or [] if feasible.

    Each edge encodes left - right <= upper, in integer seconds. Initial zero
    distances model a super-source connected to every variable. A predecessor
    walk from a vertex updated on pass |V| reaches a simple negative cycle.
    """
    distance = {}
    edges = []
    for c in constraints:
        left, right, upper = c.get("left"), c.get("right"), c.get("upper")
        if (
            not all(isinstance(v, str) and v.strip() for v in (left, right))
            or type(upper) is not int
        ):
            raise ValueError("Difference constraints require names and integer bounds.")
        distance[left] = distance[right] = 0
        edges.append((left, right, upper))
    if not edges:
        return []
    parent = {}
    for _ in distance:
        changed = None
        for i, (left, right, upper) in enumerate(edges):
            proposed = distance[right] + upper
            if proposed < distance[left]:
                distance[left] = proposed
                parent[left] = i
                changed = left
        if changed is None:
            return []
    for _ in distance:
        changed = edges[parent[changed]][1]
    first = changed
    found = []
    while True:
        i = parent[changed]
        found.append(i)
        changed = edges[i][1]
        if changed == first:
            break
    if sum(edges[i][2] for i in found) >= 0:
        raise ValueError("A negative cycle could not be certified.")
    return sorted(found)


def _epoch(stamp: str, zone: str) -> int:
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:?[0-9]{2})?",
        stamp,
    ):
        raise ValueError("need full ISO calendar date and whole seconds")
    raw = parse_iso_datetime(stamp)
    if raw is None:
        raise ValueError("invalid timestamp or unknown offset")
    if raw.tzinfo is None and not zone:
        raise ValueError("missing time zone")
    if zone:
        if (
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*", zone)
            or len(zone) > 128
            or ("/" not in zone and zone != "UTC")
        ):
            raise ValueError("invalid zone")
        try:
            tz = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError("unknown time zone") from exc
        if raw.tzinfo is not None:
            if raw.astimezone(tz).replace(tzinfo=None) != datetime.fromisoformat(
                stamp
            ).replace(tzinfo=None):
                raise ValueError("time zone disagrees with offset")
        else:
            candidates = {
                raw.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
                for fold in (0, 1)
            }
            valid = [
                t for t in candidates if t.astimezone(tz).replace(tzinfo=None) == raw
            ]
            if not valid:
                raise ValueError("nonexistent local time")
            if len(valid) != 1:
                raise ValueError("ambiguous local time")
            raw = valid[0]
    dt = raw - _EPOCH
    return dt.days * 86400 + dt.seconds


def _event(row: dict, ref: dict) -> dict:
    if not all(row[k] and len(row[k]) <= 200 for k in _TABLE_KEYS):
        raise ValueError("incomplete or oversized event key")
    if not re.fullmatch(r"[0-9]{1,9}", row.get("skew_s", "")):
        raise ValueError("missing or invalid clock uncertainty")
    epoch = _epoch(row["timestamp"], row.get("zone", ""))
    skew = int(row["skew_s"])
    seq = row.get("sequence", "")
    if seq and not re.fullmatch(r"[0-9]{1,20}", seq):
        raise ValueError("invalid sequence number")
    event = dict(
        event_id=row["event_id"],
        channel=row["channel"].casefold(),
        subject=row["subject"],
        timestamp=row["timestamp"],
        zone=row.get("zone", ""),
        skew_s=skew,
        epoch=epoch,
        earliest=epoch - skew,
        latest=epoch + skew,
        sequence=int(seq) if seq else None,
        handle=row.get("handle", ""),
        ref=ref,
    )
    if event["channel"] in _LOCATION_CHANNELS:
        for field, limit in (
            ("lat", 90),
            ("lon", 180),
            ("radius_m", 40075017),
            ("max_kph", 1000000),
        ):
            value = row.get(field, "")
            parsed = _number(value, bound=limit, signed=field in ("lat", "lon"))
            if field == "max_kph" and not parsed:
                raise ValueError("zero speed bound")
            event[field] = value
    return event


def _leads(events: list[dict]) -> list[dict]:
    channels, handles = defaultdict(list), defaultdict(list)
    leads = []

    def flag(kind, selected):
        leads.append(
            dict(
                kind=kind,
                event_ids=[e["event_id"] for e in selected],
                refs=[e["ref"] for e in selected],
            )
        )

    for e in events:
        if e["handle"]:
            handles[e["handle"]].append(e)
        if e["channel"] in _CONTACT_CHANNELS:
            channels[e["subject"], e["channel"], e["handle"]].append(e)
    for group in handles.values():
        if len({e["subject"] for e in group}) > 1:
            flag("handle", group)
    for group in channels.values():
        # A broad middle interval can defeat a burst or extend into a
        # putative gap. Use the complete windows on both sides of the cut.
        following = [group[-1]]
        for e in reversed(group[:-1]):
            following.append(min(e, following[-1], key=lambda p: p["earliest"]))
        latest = group[0]
        for i, (a, b) in enumerate(pairwise(group)):
            if i:
                triple = group[i - 1 : i + 2]
                if (
                    max(e["latest"] for e in triple)
                    - min(e["earliest"] for e in triple)
                    <= 60
                ):
                    flag("burst", triple)
            latest = max(a, latest, key=lambda p: p["latest"])
            earliest = following[-i - 2]
            if earliest["earliest"] - latest["latest"] >= 3600:
                flag("silence", [latest, earliest])
        numbered = sorted(
            (e for e in group if e["sequence"] is not None), key=lambda e: e["sequence"]
        )
        for a, b in pairwise(numbered):
            if b["sequence"] > a["sequence"] + 1:
                flag("sequence_gap", [a, b])
    return leads


def _whole_seconds(ticks):
    return -(-ticks // _TICKS_PER_SECOND)


def _leg(a, b):
    with localcontext() as ctx:
        ctx.prec = 56
        distance = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
        # Use a lower metric bound, subtract both error discs, and round
        # down by one additional millimeter before any feasibility claim.
        lower = (
            distance * _MIN_RADIUS / _MEAN_RADIUS
            - Decimal(a["radius_m"])
            - Decimal(b["radius_m"])
        )
        lower = max(
            Decimal(0),
            (lower - Decimal("0.001")).quantize(Decimal("0.001"), rounding=ROUND_FLOOR),
        )
        speed = max(Decimal(a["max_kph"]), Decimal(b["max_kph"]))
        # Accumulate a conservative fixed-point bound before rounding the entire run.
        ctx.rounding = ROUND_FLOOR
        ticks = int(lower * Decimal("3.6") * _TICKS_PER_SECOND / speed)
        return dict(
            event_ids=[a["event_id"], b["event_id"]],
            lower_m=str(lower),
            max_kph=format_exact_decimal_value(speed),
            minimum_seconds=_whole_seconds(ticks),
        ), ticks


def _proof(events, legs, duration_ticks):
    # Only the active lower bound, travel legs and final upper bound
    # participate. Internal windows can be omitted from this certificate.
    start, end = events[0], events[-1]
    ids = [e["event_id"] for e in events]
    labels = [f"t{i}" for i in range(len(events))]
    edges = [
        dict(
            left="origin",
            right=labels[0],
            upper=-start["earliest"],
            refs=[start["ref"]],
        )
    ]
    for i, leg in enumerate(legs):
        edges.append(
            dict(
                left=labels[i],
                right=labels[i + 1],
                upper=-leg["minimum_seconds"],
                refs=[events[i]["ref"], events[i + 1]["ref"]],
            )
        )
    # The integer certificate uses whole-second legs. Give the final clock back
    # all surplus rounding, so the cycle tests ceil(sum(legs)), not sum(ceil(leg)).
    allowance = sum(leg["minimum_seconds"] for leg in legs) - _whole_seconds(duration_ticks)
    edges.append(
        dict(left=labels[-1], right="origin", upper=end["latest"] + allowance, refs=[end["ref"]])
    )
    indices = minimal_core(edges)
    if len(indices) != len(edges):
        raise ValueError(
            "The supplied travel constraints do not prove a minimal conflict."
        )
    duration = end["latest"] - start["earliest"]
    with localcontext() as ctx:
        ctx.prec = 56
        meters = sum(Decimal(leg["lower_m"]) for leg in legs)
        speed = (
            (meters * Decimal("3.6") / duration).quantize(
                Decimal("0.000001"), rounding=ROUND_FLOOR
            )
            if duration
            else None
        )
    return dict(
        kind="conditional_incompatibility",
        event_ids=ids,
        constraints=edges,
        legs=legs,
        available_seconds=duration,
        rounding_allowance_seconds=allowance,
        extra_seconds=-sum(e["upper"] for e in edges),
        required_kph=format_exact_decimal_value(speed) if speed is not None else None,
        premise="Common moving subject. Check clock, location radii and travel limits against the originals.",
    )


def _journey(group, gaps):
    """Propagate earliest arrival in a strictly ordered run, checking every leg."""
    first = 0
    elapsed = 0
    legs = []
    for i, (a, b) in enumerate(pairwise(group)):
        leg, ticks = _leg(a, b)
        if a["latest"] >= b["earliest"]:
            # With symmetric uncertainty and centers sorted by UTC, forward
            # separation maximizes absolute time in either order for this pair.
            if b["latest"] - a["earliest"] < leg["minimum_seconds"]:
                yield _proof([a, b], [leg], ticks)
            if len(group) > 2:
                gaps.append(
                    "Overlapping clock intervals. No multi-stop ordering inferred across this pair."
                )
            legs = []
            first, elapsed = i + 1, 0
            continue
        elapsed += ticks
        arrival = group[first]["earliest"] + _whole_seconds(elapsed)
        legs.append(leg)
        if arrival > b["latest"]:
            yield _proof(group[first : i + 2], legs, elapsed)
        elif arrival > b["earliest"]:
            continue
        legs = []
        first, elapsed = i + 1, 0


def _passage_clocks(pages, unresolved, gaps):
    """Display explicit clocks from prose without treating them as physical fixes."""
    for group in pages.values():
        if group[0][0].source_name.lower().endswith((".csv", ".tsv", ".xlsx")):
            continue
        for ref, text in group:
            for number, line in enumerate(text.splitlines(), 1):
                reading = read_clock(line)
                if not reading.raw:
                    continue
                if is_directive(line):
                    gaps.append(
                        f"{ref.document_id}: instruction-like passage excluded."
                    )
                    continue
                identity = [ref.document_id, ref.excerpt_digest, ref.location, number]
                key = (
                    "clock-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                )
                row = dict(
                    event_id=key,
                    channel="passage",
                    subject="",
                    timestamp=reading.raw,
                    correction=reading.correction,
                    ref=asdict(ref),
                    line=number,
                )
                if reading.instant is None:
                    unresolved.append(dict(row, reason=reading.reason))
                    gaps.append(
                        f"{ref.document_id} at {ref.location}: {reading.reason}."
                    )
                    continue
                delta = reading.instant - _EPOCH
                yield dict(
                    row,
                    epoch=delta.days * 86400 + delta.seconds,
                    utc=reading.instant.isoformat(),
                    handle="",
                    skew_s=None,
                    sequence=None,
                )


def solve_movement(spans: Sequence[Mapping[str, str]]) -> dict:
    gaps, unresolved, by_key = [], [], defaultdict(list)
    pages = checked_pages(spans)
    for row, ref in table_rows(pages, _TABLE_KEYS, gaps):
        try:
            event = _event(row, asdict(ref))
        except (ValueError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "out-of-range date"
            gaps.append(f"{ref.document_id} at {ref.location}: {reason}.")
            unresolved.append(
                dict(
                    event_id=row["event_id"],
                    timestamp=row["timestamp"],
                    reason=reason,
                    ref=asdict(ref),
                )
            )
            continue
        if event["channel"] in ("tower", "cell_tower", "cdr"):
            gaps.append(
                f"{ref.document_id} at {ref.location}: a tower or call record is not a device position."
            )
        by_key[event["event_id"]].append(event)
    events = list(_passage_clocks(pages, unresolved, gaps))
    invalid_ids = {row["event_id"] for row in unresolved}
    for key, rows in by_key.items():
        if len(rows) > 1 or key in invalid_ids:
            gaps.append(
                "Repeated event identifier. Verify observations before comparison."
            )
            unresolved.extend(
                dict(
                    event_id=key,
                    timestamp=e["timestamp"],
                    reason="duplicate",
                    ref=e["ref"],
                )
                for e in rows
            )
        else:
            events.append(rows[0])
    events.sort(key=lambda e: (e["epoch"], e["event_id"]))
    subjects = defaultdict(list)
    for e in events:
        if e["channel"] in _LOCATION_CHANNELS:
            subjects[e["subject"]].append(e)
    proofs = [proof for group in subjects.values() for proof in _journey(group, gaps)]
    if not events:
        gaps.append(
            "No comparable timestamped records. Verify source columns and clocks."
        )
    return dict(
        label="Cited working draft. Identity, locations and speed limits require review.",
        events=events,
        unresolved=unresolved,
        proofs=proofs,
        leads=_leads(events),
        gaps=list(dict.fromkeys(gaps)),
    )


def disclosure_core(proof: Mapping) -> dict:
    """Remove local labels and filenames from a recomputed v2 disclosure witness."""
    constraints = [
        {
            **{k: edge[k] for k in ("left", "right", "upper")},
            "refs": list(dict.fromkeys(ref["document_id"] for ref in edge["refs"])),
        }
        for edge in proof["constraints"]
    ]
    if len(constraints) > 128 or any(abs(edge["upper"]) >= 2**53 for edge in constraints):
        raise ValueError("Travel constraints exceed the portable proof limits.")
    if not constraints or len(minimal_core(constraints)) != len(constraints):
        raise ValueError("A disclosure requires an inclusion-minimal infeasible set.")
    key = hashlib.sha256(
        json.dumps([proof["event_ids"], constraints], sort_keys=True).encode()
    ).hexdigest()
    return dict(kind="unsat", id=f"travel-{key}", constraints=constraints)
