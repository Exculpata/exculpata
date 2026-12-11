"""Cited elapsed-time receipts shared by trial preparation and the comparator."""
from dataclasses import asdict, dataclass
import hashlib
import json

from .case_assistant_calculations import CalculationReceipt, SourceRef, run_calculation
from .case_assistant_verification import evidence_text
from .evidence_clock_values import read_clock


@dataclass(frozen=True)
class ClockComparison:
    left: str
    right: str
    receipt: CalculationReceipt | None
    detail: str


def compare_clocks(left_text: str, right_text: str, left_ref: SourceRef, right_ref: SourceRef) -> ClockComparison:
    """Return signed right minus left, retaining each clock as written."""
    left, right = read_clock(evidence_text(left_text)), read_clock(evidence_text(right_text))
    stated = f"{left.stated or 'No dated clock'} → {right.stated or 'No dated clock'}"
    if left.instant is None or right.instant is None:
        reasons = dict.fromkeys(c.reason for c in (left, right) if c.reason)
        detail = f"Clock comparison unresolved ({', '.join(reasons)}). {stated}."
        return ClockComparison(left.raw, right.raw, None, detail)
    inputs = [
        {"label": stamp.stated, "value": stamp.instant.isoformat(), "source_refs": [asdict(ref)]}
        for stamp, ref in ((left, left_ref), (right, right_ref))
    ]
    identity = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    receipt = run_calculation("seconds_between", inputs=inputs, receipt_id=f"clock-{identity[:24]}")
    detail = f"{stated}. Second minus first after stated corrections in UTC. {receipt.expression}."
    return ClockComparison(left.raw, right.raw, receipt, detail)


def account_clocks(item) -> ClockComparison | None:
    accounts = item.get("first"), item.get("second")
    if not all(account and account.get("excerpt") for account in accounts):
        return None
    first, second = (account["excerpt"] for account in accounts)
    if not (read_clock(first).raw or read_clock(second).raw):
        return None
    refs = [
        SourceRef(row["document_id"], row["source_name"], row["location"],
                  row["source_version_id"], row["excerpt_digest"])
        for row in accounts
    ]
    return compare_clocks(first, second, refs[0], refs[1])
