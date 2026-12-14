"""Shared conservative travel arithmetic and replayable integer difference constraints."""
from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, localcontext
import re
from typing import Mapping, Sequence

from .case_assistant_table_ops import format_exact_decimal_value

_PI = Decimal("3.14159265358979323846264338327950288419716939937510582097494459")
_MEAN_RADIUS = Decimal("6371008.8")
# The WGS84 meridional and prime vertical radii both exceed this many meters.
_MIN_RADIUS = Decimal("6335400")
_TICKS_PER_SECOND = 10**12


def _number(value, *, bound: int, signed=False) -> Decimal:
    if not re.fullmatch(r"[+-]?[0-9]{1,10}(?:\.[0-9]{1,18})?", str(value)):
        raise ValueError("invalid fixed-point quantity")
    n = Decimal(str(value))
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


def _whole_seconds(ticks):
    return -(-ticks // _TICKS_PER_SECOND)


def _leg(a, b, *, lower=None):
    with localcontext() as ctx:
        ctx.prec = 56
        if lower is None:
            distance = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
            lower = distance * _MIN_RADIUS / _MEAN_RADIUS - Decimal(a["radius_m"]) - Decimal(b["radius_m"])
        lower = max(
            Decimal(0),
            (lower - Decimal("0.001")).quantize(Decimal("0.001"), rounding=ROUND_FLOOR),
        )
        speed = max(Decimal(a["max_kph"]), Decimal(b["max_kph"]))
        # Accumulate a conservative fixed-point bound before rounding the entire run.
        ctx.rounding = ROUND_FLOOR
        ticks = int(lower * Decimal("3.6") * _TICKS_PER_SECOND / speed)
        return dict(
            event_ids=[a["event_id"], b["event_id"]], lower_m=str(lower),
            max_kph=format_exact_decimal_value(speed), minimum_seconds=_whole_seconds(ticks),
        ), ticks


def _proof(events, legs, duration_ticks):
    # Only the active lower bound, travel legs and final upper bound
    # participate. Internal windows can be omitted from this certificate.
    start, end = events[0], events[-1]
    ids = [e["event_id"] for e in events]
    labels = [f"t{i}" for i in range(len(events))]
    edges = [
        dict(left="origin", right=labels[0], upper=-start["earliest"], refs=[start["ref"]])
    ]
    for i, leg in enumerate(legs):
        edges.append(
            dict(
                left=labels[i], right=labels[i + 1], upper=-leg["minimum_seconds"],
                refs=[events[i]["ref"], events[i + 1]["ref"]],
            )
        )
    # The integer certificate uses whole-second legs. Give the final clock back
    # all surplus rounding, so the cycle tests ceil(sum(legs)), not sum(ceil(leg)).
    allowance = sum(leg["minimum_seconds"] for leg in legs) - _whole_seconds(duration_ticks)
    edges.append(dict(left=labels[-1], right="origin", upper=end["latest"] + allowance, refs=[end["ref"]]))
    indices = minimal_core(edges)
    if len(indices) != len(edges):
        raise ValueError("The supplied travel constraints do not prove a minimal conflict.")
    duration = end["latest"] - start["earliest"]
    with localcontext() as ctx:
        ctx.prec = 56
        meters = sum(Decimal(leg["lower_m"]) for leg in legs)
        speed = (
            (meters * Decimal("3.6") / duration).quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
            if duration > 0
            else None
        )
    return dict(
        kind="conditional_incompatibility", event_ids=ids, constraints=edges,
        legs=legs, available_seconds=duration, rounding_allowance_seconds=allowance,
        extra_seconds=-sum(e["upper"] for e in edges),
        required_kph=format_exact_decimal_value(speed) if speed is not None else None,
        premise="Common moving subject. Check clock, location radii and travel limits against the originals.",
    )
