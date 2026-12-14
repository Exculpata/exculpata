"""Synthetic originals and independent expectations for the exact scale drill."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
from pathlib import Path

from case_intelligence.exact_sources import read_source
from case_intelligence.malware_scan import MalwareScanResult
from case_intelligence.pilot_uploads import PilotStore, PilotUnit, _ALLOWED
from tests.omega_crucible_media import document as pdf
from tests.singularity_media import wave_record

MATTER = "ci-matter-51000000000000000000000000000001"
PROBES = 50


class SyntheticScanner:
    """This drill admits only the bytes generated below. No live scanner is measured."""
    def scan(self, _path):
        return MalwareScanResult("clean", "synthetic")


def open_sources(folder, *, read_only=False):
    return PilotStore(folder / "sources", malware_scanner=SyntheticScanner(), read_only=read_only)


@dataclass(frozen=True)
class Probe:
    number: int
    query: str
    hybrid: str
    exact_case: bool


def _terms(slot):
    return f"Amber{slot:03d}", f"Juniper{slot:03d}", f"Reservoir{slot:03d}"


def probes(count):
    for slot in range(PROBES):
        index = slot * (count // PROBES)
        a, b, c = _terms(slot)
        expressions = [
            c, f'"{a} {b}"', f"({a} OR phantom) AND {b} NOT indigo", f"{b} NEAR/0 {a}",
            f"{a} ONEAR/0 {b}", f"{a} BEFORE/1 {c}", f"Reservoi*{slot:03d}", f"*voir{slot:03d}",
            f"R?servoir{slot:03d}", f"role:discovery_production AND {c}",
            f"kind:pdf AND {c}", f"collection:North AND {c}", f"from:sender{slot}@example.test",
            f"to:reader{slot}@example.test", f"date:2031-04-01 AND {c}", f"speaker:Elm AND {c}",
            f"bates:JG{index:06d}", f"bates:JG{index:06d}..JG{index + 2:06d} AND {c}",
            f"{c} AND x", f'("by {a}" OR phantom) AND {b}', f"{c} AND straSSe",
            f"{c} AND café", f"{c} AND β猫", f"{c} AND (NOT missing OR blue)",
            "NOT retained" if slot == 24 else f"NOT NOT {c}",
        ]
        yield Probe(index, expressions[slot % 25], a + " " + b, slot % 25 in (0, 4, 11, 22))


def _record(index, count):
    slot, offset = divmod(index, count // PROBES)
    label = f"JG{index:06d}"
    text = "" if slot == 24 and not offset else "retained "
    suffix = ".txt"
    if slot < PROBES and not offset:
        op = slot % 25
        a, b, c = _terms(slot)
        text += f"by {a} {b} {c} x"
        if op in (20, 21, 22):
            text += " Straße CAFE\u0301 β猫"
        suffix = {1: ".csv", 10: ".pdf", 12: ".eml", 13: ".eml", 14: ".eml",
                  15: ".wav"}.get(op, ".txt")
    elif slot < PROBES and offset < 9 and index != count - 1:
        # In a small rehearsal, share distractors between neighboring
        # questions. Each pool still includes at least eight distinct near
        # misses. A distractor never contains both terms of a query.
        neighbors = 1 if count // PROBES >= 10 else 3
        terms = [_terms((slot + i) % PROBES)[offset % 2] for i in range(neighbors)]
        text += "by " + " ".join(terms) + " unrelated"
    elif index == count - 1 or index % 1009 == 0:
        suffix = ".dat"
    elif index % 359 == 0:
        suffix = ".pdf"
    elif index % 79 == 0:
        suffix = ".eml"
    elif index % 29 == 0:
        suffix = ".csv"
    elif index % 4001 == 0:
        suffix = ".wav"
    text = f"{text} entry {label}"
    if suffix == ".dat":
        raw = f"þControlþ\x14þDescriptionþ\r\nþ{label}þ\x14þ{text}þ\r\n".encode()
    elif suffix == ".eml":
        sender = f"sender{slot}" if not offset else "records"
        recipient = f"reader{slot}" if not offset else "exports"
        raw = (f"From: {sender}@example.test\r\nTo: {recipient}@example.test\r\n"
               f"Subject: {label}\r\nDate: Tue, 1 Apr 2031 08:00:00 +0000\r\n\r\n{text}\r\n").encode()
    elif suffix == ".pdf":
        raw = pdf([[text], ["Synthetic register"]])
    elif suffix == ".csv":
        raw = f"Entry,Description\n{label},{text}\n".encode()
    elif suffix == ".wav":
        raw = wave_record(index % 2)
    else:
        raw = ("\n" * 20).join([text, "Intake register", "Collection record", "Exhibit log",
                                "Review entry", "Synthetic receipt"]).encode()
    return label + suffix, raw, text


def admit(store, index, count):
    name, raw, transcript = _record(index, count)
    suffix = Path(name).suffix
    doc, _ = store.store_stream(name, _ALLOWED[suffix], BytesIO(raw))
    if doc.digest != hashlib.sha256(raw).hexdigest():
        raise AssertionError("Stored original differs from the admitted source")
    if suffix == ".wav":
        # Synthetic timed transcript. This measures admission, not speech recognition.
        turns = (transcript, "Checked the synthetic register", "Entry read back")
        units = [PilotUnit(n, word, start_ms=(n - 1) * 1000, end_ms=n * 1000,
                           excerpt_digest=hashlib.sha256(word.encode()).hexdigest(),
                           speaker_cluster="Elm") for n, word in enumerate(turns, 1)]
        store.install_media_transcript(doc.document_id, units)
    if doc.state != "ready":
        raise AssertionError("Unexpected extraction failure")
    return doc


def resolve(store, key):
    doc = store.get(key)
    store.source_path(key, verify_digest=True)
    return projection(doc)


def projection(doc):
    # The synthetic admission manifest supplies explicit role, collection and
    # Bates identifiers. No production adapter infers those from a filename.
    metadata = {"bates": Path(doc.display_name).stem, "collection": "North", "role": "discovery_production"}
    return read_source(doc, metadata=metadata)[0]
