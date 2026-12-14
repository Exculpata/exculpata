"""Translate committed source records into rebuildable search input.

Only extracted email headers supply mail predicates. File names, upload times
and nearby body text do not establish a sender, date, speaker or Bates number.
"""

from __future__ import annotations

from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from .exact_search_results import ExactScanPolicy, ExactSearchUnavailable, read_exact_units
from .upload_contracts import EMAIL_MEDIA_TYPES, SPREADSHEET_MEDIA_TYPES, is_media_type


def _email_fields(units):
    if not units or units[0].location_label != "Email headers":
        return {}
    result = {}
    for line in units[0].text.splitlines():
        label, _, raw = line.partition(": ")
        if not raw or len(raw) >= 20_000:
            continue
        try:
            if label in {"From", "To"}:
                result[label.lower()] = tuple(address for _, address in getaddresses([raw]) if address)
            elif label == "Date":
                result["date"] = parsedate_to_datetime(raw).date().isoformat()
        except (OverflowError, TypeError, ValueError):
            continue
    return result


def source_fields(document, units, extra=None):
    kind = Path(document.display_name).suffix[1:].lower()
    fields = dict(extra or {})
    kinds = [kind, document.media_type]
    if document.media_type in EMAIL_MEDIA_TYPES:
        fields.update(_email_fields(units))
        kinds.append("email")
    elif document.media_type in SPREADSHEET_MEDIA_TYPES:
        kinds.append("spreadsheet")
    elif document.media_type == "text/plain":
        kinds.append("text")
    elif is_media_type(document.media_type):
        kinds.append("transcript")
        fields["speaker"] = tuple(sorted({u.speaker_cluster for u in units if u.speaker_cluster}))
    fields["kind"] = tuple(kinds)
    return fields


def _no_deadline():
    # Per-record and per-source byte limits remain in force during a rebuild.
    return None


def read_source(document, *, metadata=None):
    """Reject a malformed tail and bound one source independently of matter size."""
    policy = ExactScanPolicy()
    available = [policy.max_characters, policy.max_serialized_characters]

    def failure():
        return ExactSearchUnavailable("A source exceeded the exact-search read budget. No exact total is available.")

    def charge(which, amount):
        available[which] -= amount
        if available[which] < 0:
            raise failure()

    units, layout, gap = read_exact_units(
        document, check_budget=_no_deadline, charge_read=lambda amount: charge(1, amount),
        charge_text=lambda amount: charge(0, amount), max_record_chars=policy.max_record_chars,
        budget_failure=failure,
    )
    if gap == "Not ready":
        state = "pending" if document.state in {"queued", "processing", "pending"} else "unreadable"
    elif gap == "No searchable text":
        state = "unsearchable" if document.units or document.units_file else "unextracted"
    elif gap == "Incomplete page coverage":
        state = "incomplete"
    elif gap:
        raise ExactSearchUnavailable("Unexpected source coverage. No exact total is available.")
    else:
        state = "ready"
    row = {
        "document_id": document.document_id, "source_version_id": document.version_id,
        "original_sha256": document.digest, "state": state, "layout": layout,
        "fields": source_fields(document, units, metadata) if state == "ready" else {},
        "units": tuple(unit.text for unit in units),
    }
    return row, units
