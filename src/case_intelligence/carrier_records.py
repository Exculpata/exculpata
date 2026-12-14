"""Map explicitly labeled switch records to conditional signal regions, never device fixes."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import re

from .evidence_clock_values import epoch_seconds
from .source_tables import records


def quantity(value, limit, *, signed=False):
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]{1,10}(?:\.[0-9]{1,18})?", value):
        raise ValueError("invalid or missing fixed point value")
    number = Decimal(value)
    if number.copy_abs() > limit or (not signed and number < 0):
        raise ValueError("value out of range")
    return number


def _exact(value):
    return int(value) if value == int(value) else format(value, "f")


def _geometry(row):
    lat, lon = row.get("tower_lat"), row.get("tower_lon")
    quantity(lat, 90, signed=True)
    quantity(lon, 180, signed=True)
    maximum = quantity(row.get("max_range_m"), 20_000_000)
    minimum = quantity(row.get("min_range_m", "0"), 20_000_000)
    if not maximum or minimum > maximum:
        raise ValueError("invalid range envelope")
    shape = dict(shape="disc", lat=lat, lon=lon, max_m=_exact(maximum), min_m=_exact(minimum))
    direction, width = row.get("azimuth", ""), row.get("beamwidth", "")
    if direction and quantity(direction, 360) == 360 or width and quantity(width, 360) == 0:
        raise ValueError("invalid sector angle")
    if direction and width:
        shape.update(shape="sector", azimuth=direction, beamwidth=width)
    return shape


def _observation(item, ref):
    key, subject = item.get("event_id"), item.get("line")
    if not key or not subject or max(len(key), len(subject)) > 200:
        raise ValueError("missing event identifier or line")
    zone = item.get("switch_zone", "")
    if not zone:
        raise ValueError("switch time zone required")
    local = item.get("local_time", "")
    instant = epoch_seconds(local, zone)
    stated = item.get("clock_error_s")
    if stated is not None and not re.fullmatch(r"[0-9]{1,9}", stated):
        raise ValueError("unresolved clock error bound")
    # With no clock-error column, model only the recorded second. Clock
    # accuracy remains an unverified assumption and a separate source gap.
    skew = int(stated) if stated is not None else None
    ceiling = item.get("max_kph")
    if ceiling is not None and not quantity(ceiling, 1_000_000):
        raise ValueError("invalid speed ceiling")
    return dict(id=key, subject=subject, timestamp=local, zone=zone, epoch=instant,
                earliest=instant - (skew or 0), latest=instant + (skew if skew is not None else 1),
                clock_error_s=skew, max_kph=ceiling, region=_geometry(item), ref=ref)


def carrier(rows, digest):
    parsed = records(rows, digest, required={"tower_lat", "tower_lon"}, aliases={
        "cell_latitude": "tower_lat", "cell_longitude": "tower_lon", "tower_latitude": "tower_lat",
        "tower_longitude": "tower_lon", "switch_timezone": "switch_zone", "max_radius_m": "max_range_m",
        "beamwidth_deg": "beamwidth", "azimuth_deg": "azimuth", "skew_s": "clock_error_s",
        "event": "event_id", "sector_azimuth": "azimuth", "local_timestamp": "local_time",
    })
    if parsed is None:
        return None
    data, gaps = parsed
    ids = Counter(item.get("event_id") for item, _ in data)
    events = []
    for item, ref in data:
        key = item.get("event_id", "")
        try:
            if ids[key] != 1:
                raise ValueError("duplicate carrier event")
            event = _observation(item, ref)
        except (ValueError, OverflowError) as exc:
            gaps.append(dict(**ref, id=key, reason=str(exc)))
            continue
        if event["clock_error_s"] is None:
            gaps.append(dict(**ref, id=key, reason="clock accuracy unknown, recorded second only"))
        if event["region"]["shape"] == "disc":
            gaps.append(dict(**ref, id=key, reason="incomplete sector angles, entire radius retained"))
        events.append(event)
    return dict(sha256=digest, events=events, gaps=gaps, observations=len(data),
                caveat="Radio propagation and serving area are conditional. No handset location or identity established.")
