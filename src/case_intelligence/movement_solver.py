"""Conditional travel-time checks and communications review on cited, typed observations."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from itertools import pairwise
import json
import re
from typing import Mapping, Sequence

from .case_assistant_verification import is_directive
from .evidence_clock_values import epoch_seconds, read_clock
from .solver_spans import checked_pages, table_rows
from .travel_constraints import _leg, _number, _proof, _whole_seconds, haversine_m, minimal_core
from .travel_regions import order_locations, solve_regions

__all__ = ["haversine_m", "minimal_core", "solve_regions", "solve_movement", "disclosure_core"]

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_CONTACT_CHANNELS = frozenset({"sms", "chat", "cdr", "call", "email"})
_LOCATION_CHANNELS = frozenset({"alpr", "gps", "atm", "pos", "location"})
_TABLE_KEYS = {"event_id", "channel", "subject", "timestamp"}


def _event(row: dict, ref: dict) -> dict:
    if not all(row[k] and len(row[k]) <= 200 for k in _TABLE_KEYS):
        raise ValueError("incomplete or oversized event key")
    if not re.fullmatch(r"[0-9]{1,9}", row.get("skew_s", "")):
        raise ValueError("missing or invalid clock uncertainty")
    epoch = epoch_seconds(row["timestamp"], row.get("zone", ""))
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


def _journey(group):
    """Propagate earliest arrival in a strictly ordered run, checking every leg."""
    first = 0
    elapsed = 0
    legs = []
    for i, (a, b) in enumerate(pairwise(group)):
        leg, ticks = _leg(a, b)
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


def _project_devices(report, identity, result):
    for item in report["events"]:
        ref = dict(**identity, location=item["locator"], row=item["row"], sha256=item["sha256"])
        record = dict(event_id=item["id"], channel=item["kind"], subject="Unconfirmed device",
                      timestamp=item["timestamp"], ref=ref, epoch=item["epoch"], epoch_ms=item["epoch_ms"],
                      deleted=item["deleted"], edited=item["edited"], unsent=item["unsent"])
        if item["epoch_ms"] is None:
            result["unresolved"].append(dict(record, reason="unresolved extraction clock or identifier"))
        else:
            result["events"].append(record)


def _project_carrier(report, identity, result):
    groups = defaultdict(list)
    for item in report["events"]:
        where = item["ref"]
        ref = dict(**where, **identity, location=f"Page {where['page']} row {where['row']}")
        if is_directive(item["subject"]) or is_directive(item["id"]):
            result["unresolved"].append(dict(event_id=item["id"], ref=ref, reason="instruction-like data"))
            result["gaps"].append(f"{ref['document_id']} at {ref['location']}: instruction-like data excluded.")
            continue
        groups[item["subject"]].append(dict(item, ref=ref))
        result["events"].append(dict(item, ref=ref, event_id=item["id"], channel="cdr"))
    for subject, group in groups.items():
        speeds = {item["max_kph"] for item in group}
        if len(speeds) != 1 or None in speeds or any(item["clock_error_s"] is None for item in group):
            result["gaps"].append(f"{identity['document_id']}: require one explicit speed ceiling and clock "
                                  "uncertainty for each sector before drawing travel conclusions.")
            continue
        decision = solve_regions(group, max_kph=next(iter(speeds)))
        result["ordering"].append(dict(subject=subject, **identity, **decision))
        result["proofs"].extend(decision["proofs"])
        result["gaps"].extend(decision["gaps"])


def solve_movement(spans: Sequence[Mapping[str, str]], *, observations=()) -> dict:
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
    proofs, ordering = [], []
    for subject, group in subjects.items():
        if any(a["latest"] >= b["earliest"] for a, b in pairwise(group)):
            decision = order_locations(group)
            ordering.append(dict(subject=subject, **decision))
            gaps.extend(decision["gaps"])
            proofs.extend(decision["proofs"])
        else:
            proofs.extend(_journey(group))
    result = dict(
        label="Cited working draft. Identity, locations and speed limits require review.",
        events=events, unresolved=unresolved, proofs=proofs, ordering=ordering,
        leads=_leads(events), gaps=list(dict.fromkeys(gaps)),
    )
    for report in observations:
        identity = {k: report[k] for k in ("document_id", "source_version_id")}
        if "mobile" in report:
            _project_devices(report["mobile"], identity, result)
        if "carrier" in report:
            _project_carrier(report["carrier"], identity, result)
    if not events:
        result["gaps"].append("No comparable timestamped records. Verify source columns and clocks.")
    return result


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
