"""Compare production occurrences without treating later deliveries as edits to originals."""
from __future__ import annotations

from itertools import pairwise
from collections import defaultdict, deque
from copy import deepcopy
import csv
from datetime import UTC, datetime
from hashlib import sha256
import io
import json
import re

from .export_rendering import md_inline, safe
from .export_contracts import ExportBlock
from .export_rendering import blocks_to_docx


def _digest(value):
    if type(value) is not str or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("A verified SHA-256 digest is required.")
    return value


def single_label(value):
    """Parse a bounded, printable Bates label independently of any source path."""
    if not isinstance(value, str) or len(value) > 66 or not value.isprintable():
        return None
    return re.fullmatch(r"([^\d\s/\\]{0,48})([0-9]{1,18})", value)


def _inventory(rows):
    by_label, by_digest = defaultdict(list), defaultdict(set)
    populations = defaultdict(set)
    for row in rows:
        digest = _digest(row["sha256"])
        label = row["label"]
        match = single_label(label)
        if not match:
            raise ValueError("Only a single, explicit Bates label can identify an occurrence.")
        prefix, digits = match.groups()
        populations[prefix, len(digits)].add(int(digits))
        by_label[label].append(row)
        by_digest[digest].add(label)
    return by_label, by_digest, populations


def _intervals(old, new):
    arrived, remaining = [], []
    for key in sorted(old.keys() | new.keys()):
        prefix, width = key
        previous = old.get(key, set())
        numbers = sorted(previous | new.get(key, set()))
        def label(number, prefix=prefix, width=width):
            return f"{prefix}{number:0{width}d}"
        for left, right in pairwise(numbers):
            if right > left + 1:
                remaining.append([label(left + 1), label(right - 1)])
        if not previous:
            continue
        low, high = min(previous), max(previous)
        last = None
        for number in numbers:
            if low < number < high and number not in previous:
                if last == number - 1:
                    arrived[-1][1] = label(number)
                else:
                    arrived.append([label(number), label(number)])
                last = number
    return arrived, remaining


def affected(digests, dependencies):
    """Transitive closure over direct receipt, proof, answer, chapter and exhibit references."""
    downstream = defaultdict(set)
    for child, parents in dependencies.items():
        for parent in parents:
            downstream[parent].add(child)
    pending, seen = deque(digests), set()
    while pending:
        for child in downstream[pending.popleft()]:
            if child not in seen:
                seen.add(child)
                pending.append(child)
    return sorted(seen)


def compare_productions(before, later, dependencies=None):
    prior, prior_labels, old = _inventory(before)
    incoming, new_labels, new = _inventory(later)
    arrived, remaining = _intervals(old, new)
    mutations, confirmations, shifted = [], set(), []
    for label in sorted(prior.keys() & incoming.keys()):
        previous = {row["sha256"] for row in prior[label]}
        for row in incoming[label]:
            if row["sha256"] in previous:
                confirmations.add(label)
                if len(previous) == 1:
                    continue
            for original in prior[label]:
                if original["sha256"] != row["sha256"]:
                    mutations.append(dict(label=label, before=original, after=row))
    for digest in sorted(prior_labels.keys() & new_labels.keys()):
        for right in sorted(new_labels[digest] - prior_labels[digest]):
            for left in sorted(prior_labels[digest]):
                shifted.append(dict(before=left, after=right, sha256=digest))
    stale = affected((m["before"]["sha256"] for m in mutations), dependencies or {})
    return dict(label="Review leads only. Different bytes do not establish why a record changed.",
                mutations=mutations, confirmations=sorted(confirmations), shifted=shifted,
                arrived=arrived, remaining=remaining, stale=stale)


def fact_pack(items):
    """Render the same reviewed selection in each format. No arbitrary Markdown or formula cells."""
    columns = ("section", "fact", "locator", "sha256")
    title = "Discovery review appendix"
    blocks = [ExportBlock(title, "title"), ExportBlock("Selected for review. Check cited originals.", "note")]
    md = [f"# {title}", "", "| Section | Observation | Original locator | SHA-256 |", "| --- | --- | --- | --- |"]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    for item in items:
        if item.get("approved") is not True:
            continue
        _digest(item.get("sha256"))
        if any(type(item.get(k)) is not str or not item[k].strip() for k in columns):
            raise ValueError("Each selected observation requires a section, fact, locator and original digest.")
        row = tuple(item[k] for k in columns)
        writer.writerow([safe(v) for v in row])
        md.append("| " + " | ".join(map(md_inline, row)) + " |")
        blocks.extend([ExportBlock(row[0], "heading1"), ExportBlock(row[1]),
                       ExportBlock(row[2], "citation"), ExportBlock(row[3], "metadata")])
    now = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {"docx": blocks_to_docx(blocks, title=title, created_at=now),
            "md": ("\n".join(md) + "\n").encode(), "csv": output.getvalue().encode()}


def run_agenda(agenda, saved, visit, checkpoint, *, budget, cancelled=lambda: False):
    """Checkpoint successful read-only steps only. A repeated in-flight step cannot change decisions."""
    if type(budget) is not int or budget < 0 or len(set(agenda)) != len(agenda):
        raise ValueError("Use a non-negative step budget and unique agenda entries.")
    key = sha256(json.dumps(agenda, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    if saved and (saved.get("agenda") != key or saved.get("state") == "cancelled"):
        raise ValueError("The agenda changed or was cancelled. Start a fresh review.")
    rows = deepcopy(saved.get("proposals", []))
    if len(rows) > len(agenda) or [r["step"] for r in rows] != list(agenda[:len(rows)]):
        raise ValueError("Invalid review checkpoint.")
    def save(state):
        data = dict(agenda=key, state=state, proposals=deepcopy(rows))
        checkpoint(data)
        return data
    for step in agenda[len(rows):]:
        if cancelled():
            return save("cancelled")
        if not budget:
            return save("paused")
        proposal = visit(step)
        if cancelled():
            return save("cancelled")
        # A bounded inspection wait can finish while the local job is still processing.
        # Retry the same source on resume instead of counting a pending report as reviewed.
        if isinstance(proposal, dict) and proposal.get("status") == "pending":
            return save("paused")
        rows.append(dict(step=step, proposal=proposal))
        budget -= 1
        save("running")
    return save("complete")
