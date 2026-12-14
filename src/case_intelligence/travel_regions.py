"""Regional lower bounds and exact ordering of bounded overlapping clock windows."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from math import factorial, prod
import re

from .travel_constraints import (
    _MEAN_RADIUS, _MIN_RADIUS, _PI, _TICKS_PER_SECOND, _leg, _number, _proof, _sin, haversine_m,
)

_MAX_RADIUS = Decimal(6_400_000)
_MAX_EVENTS = 128
_MAX_STATES = 150_000
_ASSUMPTIONS = (
    "One moving subject, stated time windows and speed ceiling. Regions are conditional signal envelopes, "
    "never device fixes. Terrain, antenna patterns, handoff and RF propagation may violate the assumed "
    "bounds. Bearings are clockwise from true north on the geodetic coordinate sphere. "
    "A surviving ordering does not prove travel or presence."
)


def _decimal(value, limit, *, signed=False):
    if type(value) not in (int, str, Decimal):
        raise ValueError("An exact number is required.")
    return _number(value, bound=limit, signed=signed)


def _sine(degrees):
    angle = degrees % 360
    if angle > 180:
        angle -= 360
    elif angle < -180:
        angle += 360
    return _sin(angle * _PI / 180)


def _sine_range(start, stop):
    points = [_sine(start), _sine(stop)]
    for i in range(-2, 3):
        if start <= 90 + 360 * i <= stop:
            points.append(Decimal(1))
        if start <= -90 + 360 * i <= stop:
            points.append(Decimal(-1))
    return min(points), max(points)


def _multiply(a, b):
    values = [x * y for x in a for y in b]
    return min(values), max(values)


def _add(a, b):
    return a[0] + b[0], a[1] + b[1]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


@dataclass(frozen=True)
class _Envelope:
    lat: Decimal
    lon: Decimal
    outer: Decimal
    inner: Decimal
    center: tuple
    north: tuple
    east: tuple
    bearing: tuple | None

    def project(self, axis):
        """Bound p·axis for p = c cos(r) + (n cos(b) + e sin(b)) sin(r)."""
        start = self.inner * 180 / (_MAX_RADIUS * _PI)
        stop = min(Decimal(180), self.outer * 180 / (_MIN_RADIUS * _PI))
        center = _dot(self.center, axis)
        normal = _multiply((center,), _sine_range(start + 90, stop + 90))
        if self.bearing:
            left, right = self.bearing
            tangent = _add(_multiply((_dot(self.north, axis),), _sine_range(left + 90, right + 90)),
                           _multiply((_dot(self.east, axis),), _sine_range(left, right)))
        else:
            tangent = Decimal(-1), Decimal(1)
        return _add(normal, _multiply(tangent, _sine_range(start, stop)))


def _envelope(region):
    if not isinstance(region, dict) or region.get("shape") not in ("disc", "sector"):
        raise ValueError("Expected a bounded region.")
    lat = _decimal(region.get("lat"), 90, signed=True)
    lon = _decimal(region.get("lon"), 180, signed=True)
    inner = _decimal(region.get("min_m", 0), 20_000_000)
    outer = _decimal(region.get("max_m"), 20_000_000)
    if outer <= 0 or inner > outer:
        raise ValueError("Invalid radio range.")
    bearing = None
    if region["shape"] == "sector":
        direction = _decimal(region.get("azimuth"), 360)
        width = _decimal(region.get("beamwidth"), 360)
        if direction >= 360 or width <= 0:
            raise ValueError("Invalid antenna geometry.")
        bearing = direction - width / 2, direction + width / 2
    slat, clat = _sine(lat), _sine(lat + 90)
    slon, clon = _sine(lon), _sine(lon + 90)
    return _Envelope(lat, lon, outer, inner, (clat * clon, clat * slon, slat),
                     (-slat * clon, -slat * slon, clat), (-slon, clon, Decimal(0)), bearing)


def _distance(a, b):
    angle = haversine_m(a.lat, a.lon, b.lat, b.lon) / _MEAN_RADIUS
    lower = max(angle * _MIN_RADIUS - a.outer - b.outer,
                a.inner - angle * _MAX_RADIUS - b.outer,
                b.inner - angle * _MAX_RADIUS - a.outer)
    if a.bearing or b.bearing:
        # A gap between projections onto any unit axis cannot exceed chord
        # distance, which cannot exceed the central angle in radians.
        axes = [a.east, a.north, b.east, b.north]
        direction = tuple(y - x for x, y in zip(a.center, b.center, strict=True))
        length = _dot(direction, direction).sqrt()
        if length > Decimal("1e-20"):
            axes.append(tuple(component / length for component in direction))
        for axis in axes:
            left, right = a.project(axis), b.project(axis)
            lower = max(lower, _MIN_RADIUS * max(right[0] - left[1], left[0] - right[1]))
    return lower


def _index(events, speed):
    seen, subject, result = set(), None, []
    for row in events:
        if not isinstance(row, dict):
            raise ValueError("A cited regional event is required.")
        key, name, ref = row.get("id"), row.get("subject"), row.get("ref")
        if (not all(isinstance(v, str) and 0 < len(v) <= 200 and v.strip() == v for v in (key, name))
                or key in seen or subject is not None and subject != name):
            raise ValueError("Repeated identifier or inconsistent moving subject.")
        if (not isinstance(ref, dict) or type(ref.get("row")) is not int or ref["row"] < 1
                or not isinstance(ref.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", ref["sha256"])):
            raise ValueError("A source digest and row number are required.")
        first, last = row.get("earliest"), row.get("latest")
        if (not all(type(v) is int and abs(v) < 2**52 for v in (first, last)) or first > last):
            raise ValueError("Invalid time window.")
        result.append(dict(event_id=key, subject=name, ref=ref, earliest=first, latest=last,
                           region=row.get("region"), envelope=_envelope(row.get("region")), max_kph=speed))
        seen.add(key)
        subject = name
    if not result:
        raise ValueError("Supply at least one regional observation.")
    return sorted(result, key=lambda e: (e["earliest"], e["latest"], e["event_id"]))


def _clusters(events):
    groups = []
    end = None
    for i, event in enumerate(events):
        if end is None or event["earliest"] > end:
            groups.append([])
            end = event["latest"]
        groups[-1].append(i)
        end = max(end, event["latest"])
    return groups


class _Limit(Exception):
    pass


def _ordered(events, bound, *, radio):
    groups = _clusters(events)
    sizes = list(map(len, groups))
    base = dict(assumptions=_ASSUMPTIONS if radio else "Common subject and stated clock, distance and speed bounds.",
                max_cluster=bound, cluster_sizes=sizes, explored=0, orders_excluded=0, proofs=[], gaps=[], order=[])

    def stop(reason):
        return dict(base, status="unresolved", gaps=[reason], orders_excluded=0)

    if max(sizes) > bound:
        return stop(f"Overlap cluster of {max(sizes)} events exceeds the exact bound of {bound}.")
    if len(events) > _MAX_EVENTS:
        return stop(f"Selected {len(events)} events. The exact ordering limit is {_MAX_EVENTS}.")
    legs, conflicts = {}, {}
    later = [prod(factorial(n) for n in sizes[i+1:]) for i in range(len(groups))]

    def leg(i, j):
        if (i, j) not in legs:
            first, last = events[i], events[j]
            lower = _distance(first["envelope"], last["envelope"]) if radio else None
            legs[i, j] = _leg(first, last, lower=lower)
        return legs[i, j]

    def visit(group, remaining, prefix, arrivals):
        base["explored"] += 1
        if base["explored"] > _MAX_STATES or len(conflicts) > 4096:
            raise _Limit
        for j in sorted(remaining, key=lambda k: (events[k]["latest"], events[k]["event_id"])):
            item = events[j]
            at, chain = item["earliest"] * _TICKS_PER_SECOND, (j,)
            for i in prefix:
                propagated = arrivals[i][0] + leg(i, j)[1]
                if propagated > at:
                    at, chain = propagated, arrivals[i][1] + (j,)
            if at > item["latest"] * _TICKS_PER_SECOND:
                # No suffix can repair this prefix. Count all its completions.
                count = factorial(len(remaining) - 1) * later[group]
                base["orders_excluded"] += count
                conflicts[chain] = conflicts.get(chain, 0) + count
                continue
            path = prefix + (j,)
            rest = remaining - {j}
            if not rest and group + 1 == len(groups):
                return path
            arrivals[j] = at, chain
            found = (visit(group, rest, path, arrivals) if rest else
                     visit(group + 1, set(groups[group + 1]), path, arrivals))
            del arrivals[j]
            if found:
                return found
        return None

    try:
        found = visit(0, set(groups[0]), (), {})
    except _Limit:
        return stop("Exact ordering budget exceeded (150000 prefixes or 4096 distinct conflicts).")
    if found:
        return dict(base, status="inconclusive", order=[events[j]["event_id"] for j in found])
    for chain, count in conflicts.items():
        steps = [leg(i, j) for i, j in zip(chain[:-1], chain[1:], strict=True)]
        proof = _proof([events[j] for j in chain], [row for row, _ in steps], sum(t for _, t in steps))
        proof.update(excluded_completions=count, premise=base["assumptions"])
        if radio:
            proof["regions"] = [events[j]["region"] for j in chain]
        base["proofs"].append(proof)
    return dict(base, status="infeasible")


def solve_regions(events, *, max_kph, max_cluster=8):
    """Look for a witness to necessary travel bounds. A witness is inconclusive."""
    if type(max_cluster) is not int or not 1 <= max_cluster <= 8:
        raise ValueError("Supported overlap limit is 1 through 8.")
    with localcontext(Context(prec=56)):
        speed = _decimal(max_kph, 1_000_000)
        if not speed:
            raise ValueError("A positive speed ceiling is required.")
        return _ordered(_index(events, speed), max_cluster, radio=True)


def order_locations(group):
    """Resolve overlapping intervals from the existing authorized GPS table grammar."""
    with localcontext(Context(prec=56)):
        return _ordered(sorted(group, key=lambda e: (e["earliest"], e["latest"], e["event_id"])), 8, radio=False)
