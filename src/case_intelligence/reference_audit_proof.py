"""Replay missing Bates counts over the selected originals, independently of display pages.

Assigned ranges, admission outside the selection and machine-derived text are
workspace observations. Retain the proof root separately to authenticate them.
An outside match discloses only a label already present in selected text.
"""
from __future__ import annotations

import hashlib
from itertools import batched
import json

from .upload_contracts import IMAGE_MEDIA_TYPES, is_media_type
from .workbench_assistant_investigations import BATES_REFERENCE, BatesLabels, document_bates_map


def _require(condition):
    if not condition:
        raise ValueError("Reference audit did not replay.")


def _derived(media_type):
    return is_media_type(media_type) or media_type in IMAGE_MEDIA_TYPES


class _Scan:
    def __init__(self, population, bates, *, elsewhere=None, outside=(), witnesses=()):
        self.known = BatesLabels()
        self.elsewhere = elsewhere
        self.outside = set()
        self.expected_outside = set(outside)
        self.missing = set()
        self.pending = set(witnesses)
        _require(set(bates) == {row["document_id"] for row in population})
        for row in population:
            label = bates[row["document_id"]]
            _require(isinstance(label, str))
            self.known.add(row["source_name"], row["relative_path"], label)
        self._hash = hashlib.sha256()
        self._commit([population, bates])

    def _commit(self, value):
        self._hash.update(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode())
        self._hash.update(b"\n")

    def add(self, key, number, text):
        if not BATES_REFERENCE.search(text):
            return False
        digest = hashlib.sha256(text.encode()).hexdigest()
        self._commit([key, number, digest])
        for match in BATES_REFERENCE.finditer(text):
            raw = match.group()
            normalized = match[1].upper() + match[2]
            if not self.known.contains(raw, normalized):
                self.pending.discard((key, number, digest))
                if self.elsewhere is not None:
                    if self.elsewhere.contains(raw, normalized):
                        self.outside.add(raw)
                elif raw in self.expected_outside:
                    self.outside.add(raw)
                else:
                    self.missing.add(normalized)
        return True

    def finish(self, outside):
        _require(not self.pending and outside == sorted(self.outside))
        self._commit(outside)
        return self._hash.hexdigest()


def bind_reference_audit(bench, matter, store, population):
    """Collect evidence under the caller's source guard and actor/matter authority."""
    scope = {row["document_id"] for row in population}
    bates = {}
    elsewhere = BatesLabels()
    for batch in batched(store.documents.values(), 200):
        labels = document_bates_map(bench, matter.matter_id, [doc.document_id for doc in batch])
        for doc in batch:
            label = labels.get(doc.document_id, "")
            if doc.document_id in scope:
                bates[doc.document_id] = label
            else:
                elsewhere.add(doc.display_name, doc.relative_path, label)
    scan = _Scan(population, bates, elsewhere=elsewhere)
    derived = {}
    for row in population:
        if row["status"] != "ready":
            continue
        key = row["document_id"]
        doc = store.get(key)
        _require(doc.version_id == row["source_version_id"] and doc.digest == row["original_sha256"])
        retain = _derived(doc.media_type) or (
            doc.media_type == "application/pdf" and "OCR returned text" in doc.message
        )
        if retain:
            derived[key] = []
        for unit in doc.iter_parsed_units():
            if scan.add(key, unit.number, unit.text) and retain:
                derived[key].append([unit.number, unit.text])
    outside = sorted(scan.outside)
    return dict(bates=bates, outside=outside, derived=derived, scan_sha256=scan.finish(outside))


def verify_current_reference_audits(bench, matter, actor, store, proof):
    """Recheck mutable assignments and recognition under the caller's live source guard."""
    receipts = [item for item in proof["receipts"] if item["operation"] == "reference_audit"]
    if receipts:
        bench.workspace.membership(matter.matter_id, actor)
        _require(proof["matter_id"] == matter.matter_id)
        current = bind_reference_audit(bench, matter, store, proof["inventory"])
        _require(all(item["audit"] == current for item in receipts))
        bench.workspace.membership(matter.matter_id, actor)


def _units(row, original, retained):
    """Reparse native units. Only OCR and transcript reference passages need retained text."""
    from .proof_extraction import iter_native_units

    recorded = {}
    for number, text in retained:
        _require(type(number) is int and number > 0 and number not in recorded and BATES_REFERENCE.search(text))
        recorded[number] = text
    media_type = row["media_type"]
    if _derived(media_type):
        yield from recorded.items()
    elif media_type == "application/pdf" and recorded:
        native = dict(iter_native_units(row, original))
        for number in sorted(native.keys() | recorded.keys()):
            _require(0 < number <= row["page_count"])
            body = native.get(number, "")
            combined = recorded.get(number, body)
            _require(not body or combined == body or combined.startswith(body + "\n\n"))
            yield number, combined
    else:
        _require(not retained)
        yield from iter_native_units(row, original)


def replay_reference_audit(receipt, inventory, spans, originals, *, anchored=False):
    """Rebuild both counts. Caller verifies every supplied original's digest first."""
    audit = receipt["audit"]
    _require(set(audit) == {"bates", "outside", "derived", "scan_sha256"})
    _require(receipt["unit"] == "gaps" and receipt["precision"] == 6)
    if not anchored:
        _require(not audit["derived"] and not audit["outside"] and not any(audit["bates"].values()))
        _require(not any(_derived(row["media_type"]) for row in inventory if row["status"] == "ready"))
    references, unavailable_input = receipt["inputs"]
    indices = references["spans"]
    _require(type(indices) is list and indices and len(indices) == len(set(indices)))
    witnesses = []
    for i in indices:
        _require(type(i) is int and 0 <= i < len(spans))
        span = spans[i]
        witnesses.append((span["document_id"], span["unit_number"], span["excerpt_digest"]))
    outside = audit["outside"]
    scan = _Scan(inventory, audit["bates"], outside=outside, witnesses=witnesses)
    ready = {row["document_id"] for row in inventory if row["status"] == "ready"}
    _require(set(audit["derived"]) <= ready and ready <= originals.keys())
    for row in inventory:
        key = row["document_id"]
        if key in ready:
            for number, text in _units(row, originals[key], audit["derived"].get(key, ())):
                scan.add(key, number, text)
    _require(scan.finish(outside) == audit["scan_sha256"])
    missing = len(scan.missing)
    unavailable = len(inventory) - len(ready)
    for item, name, value in (
        (references, "missing_bates_refs", missing),
        (unavailable_input, "unavailable_sources", unavailable),
    ):
        _require(item["label"] == name and item["value"] == str(value) and item["receipt_id"] == "")
        _require(isinstance(item["spans"], list) and item["spans"] == references["spans"])
    return str(missing + unavailable)
