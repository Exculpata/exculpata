"""Interpret only explicitly dated, zoned clocks. Never update chronology fields."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_STAMP = re.compile(
    r"(?<![\w/])(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})"
    r"(?:[Tt]|[ \t]+)(?P<hour>\d\d?):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?:\.(?P<fraction>\d+))?)?"
    r"(?:[ \t]*(?P<meridian>[ap])\.?m\.?)?"
    r"(?:[ \t]*(?P<zone>(?:UTC|GMT)?[+-]\d{2}:?\d{2}|UTC|GMT|Z|[ECMP][SD]T|BST|CEST|CET|IST|JST|HST|AK[DS]T))?"
    r"(?![\w:+-]|\.\d)", re.I,
)
_DRIFT = re.compile(
    r"\b(?:clock|overlay|timer|camera|device)(?:\s+(?:is|was|reads?|runs?))?"
    r"\s+(\d{1,6}(?:\.\d{1,6})?)\s*(seconds?|secs?|s|minutes?|mins?)"
    r"\s+(fast|slow|ahead|behind)\b", re.I,
)
_DRIFT_HINT = re.compile(
    r"\b(?:clock|overlay|timer|camera|device)\b[^\n]{0,64}\b(?:fast|slow|ahead|behind|offset|skew|skewed|drift)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ClockReading:
    raw: str
    instant: datetime | None
    correction: str = ""
    reason: str = ""

    @property
    def stated(self) -> str:
        return f"{self.raw} ({self.correction})" if self.correction else self.raw


def _utc(match: re.Match[str]) -> datetime:
    if "/" in match["date"]:
        raise ValueError("ambiguous calendar date")
    if not match["zone"]:
        raise ValueError("missing or unsupported time zone")
    zone = match["zone"].upper().removeprefix("UTC").removeprefix("GMT")
    hour = int(match["hour"])
    if match["meridian"]:
        if not 1 <= hour <= 12:
            raise ValueError("invalid 12-hour clock")
        hour = (hour % 12) + (12 if match["meridian"].casefold() == "p" else 0)
    offset = timedelta()
    if zone and zone != "Z":
        if zone[0] not in "+-":
            raise ValueError("unsupported time zone")
        zone = zone.replace(":", "")
        hours, minutes = int(zone[1:3]), int(zone[3:5])
        if hours > 23 or minutes > 59 or zone == "-0000":
            raise ValueError("invalid or unknown UTC offset")
        offset = timedelta(hours=hours, minutes=minutes) * (-1 if zone[0] == "-" else 1)
    fraction = match["fraction"] or ""
    if len(fraction) > 6:
        raise ValueError("precision exceeds microseconds")
    local = datetime.fromisoformat(match["date"]).replace(
        hour=hour, minute=int(match["minute"]), second=int(match["second"] or 0),
        microsecond=int(fraction.ljust(6, "0")), tzinfo=timezone(offset),
    )
    return local.astimezone(timezone.utc)


def read_clock(text: str) -> ClockReading:
    stamps = _STAMP.finditer(text)
    first = next(stamps, None)
    if first is None:
        return ClockReading("", None, reason="no explicit dated clock")
    raw = first.group()
    if next(stamps, None):
        return ClockReading(raw, None, reason="multiple timestamps in one passage")
    corrections = _DRIFT.finditer(text)
    correction = next(corrections, None)
    wording = correction.group() if correction else ""
    try:
        if next(corrections, None) or _DRIFT_HINT.search(_DRIFT.sub(" ", text)):
            raise ValueError("unclear clock correction")
        instant = _utc(first)
        if correction:
            quantity, unit, direction = correction.groups()
            scale = 60 if unit.casefold().startswith("m") else 1
            micros = int(Decimal(quantity) * scale * 1_000_000)
            sign = -1 if direction.casefold() in {"fast", "ahead"} else 1
            instant += timedelta(microseconds=micros * sign)
        return ClockReading(raw, instant, wording)
    except (ValueError, OverflowError) as exc:
        return ClockReading(raw, None, wording, str(exc))


def without_clocks(text: str) -> str:
    """Do not treat clock digits, zone offsets or corrections as quantity evidence."""
    return _DRIFT.sub(" ", _STAMP.sub(" ", text))


_ISO = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(Z|[+-]\d{2}:?\d{2})?", re.I,
)


def parse_iso_datetime(raw: str) -> datetime | None:
    """Use identical precision and offset checks in arithmetic and replay."""
    value = raw.strip()
    match = _ISO.fullmatch(value)
    if not match:
        return None
    if match[1]:
        return read_clock(value).instant
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def grounded_clock_values(text: str) -> Iterator[datetime]:
    """Keep ordinary, literal ISO operands usable where no correction is needed."""
    reading = read_clock(text)
    if reading.instant is not None:
        yield reading.instant
        return
    if _DRIFT.search(text) or _DRIFT_HINT.search(text):
        return
    for match in _STAMP.finditer(text):
        if not match["zone"] and re.match(r"[ \t]*(?:[+-]\d|[A-Z]{2,5}\b)", text[match.end():match.end() + 12]):
            continue
        literal = parse_iso_datetime(match.group())
        if literal is not None:
            yield literal


def epoch_seconds(stamp: str, zone: str) -> int:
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
            candidates = {raw.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
            valid = [
                t for t in candidates if t.astimezone(tz).replace(tzinfo=None) == raw
            ]
            if not valid:
                raise ValueError("nonexistent local time")
            if len(valid) != 1:
                raise ValueError("ambiguous local time")
            raw = valid[0]
    dt = raw - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return dt.days * 86400 + dt.seconds
