"""Cited questions from differences in reviewer-attributed accounts of one event."""

from itertools import pairwise
from collections import defaultdict
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import json
import re

from .case_assistant_verification import is_directive
from .evidence_clock_values import read_clock, without_clocks
from .witness_inconsistency import (
    _COLOR, _DIRECTION, _PLACE, _QUANTITY, _TIME, _VISIBILITY, _differences,
)
from .export_contracts import ExportBlock
from .export_rendering import blocks_to_docx, blocks_to_markdown


_DISCOVERY = "discovery_production"
_UNDATED_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\b", re.I)
_EXPOSURE = re.compile(
    r"\bafter (?:I )?(?:viewing|reading|watching|reviewing|seeing|viewed|read|watched|reviewed)"
    r"\s+(?:the |a |an )?(?:[a-z]{1,24}['’]s )?(?:report|video|footage|statement|recording)\b", re.I,
)
_CREDIT = {
    "benefit": re.compile(r"\b(?:promised|benefit|relocation assistance|reward|reduced sentence|payment)\b", re.I),
    "perception": re.compile(r"\b(?:dark|distance|lighting|visibility|obstructed|fog|\d+ feet|could not see)\b", re.I),
}
_STEPS = ("lock_in", "pivot", "confront", "expose")
_REVIEW = "Working draft for review. Compare the originals before relying on any wording."


def identity(kind, data):
    wire = json.dumps([kind, data], sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return sha256(wire.encode()).hexdigest()


def valid_anchor(row):
    """Check the full retained passage. The authorized caller replays original bytes."""
    fields = ("document_id", "source_version_id", "source_name", "location", "support_token",
              "original_sha256", "excerpt", "excerpt_digest")
    return (all(isinstance(row.get(k), str) and row[k].strip() for k in fields)
            and bool(re.fullmatch("[0-9a-f]{64}", row["original_sha256"]))
            and bool(re.fullmatch("[0-9a-f]{40}", row["support_token"]))
            and sha256(row["excerpt"].encode()).hexdigest() == row["excerpt_digest"]
            and not is_directive(row["excerpt"]))


def _attributes(text, *, seen=None):
    plain = without_clocks(text)
    found = {}
    for key, hits in (
        ("visibility", _VISIBILITY.findall(plain.casefold())),
        ("color", _COLOR.findall(plain.casefold())),
        ("direction", _DIRECTION.findall(plain.casefold())),
        ("quantity", _QUANTITY.findall(_TIME.sub("", _UNDATED_CLOCK.sub(" ", plain)))),
    ):
        # Multiple mentions preclude a one-to-one comparison but still establish prior mention.
        if hits and seen is not None:
            seen.add(key)
        if len(hits) == 1:
            found[key] = hits[0]
    return found


def unresolved_clock(words):
    clock = read_clock(words)
    return clock.instant is None and bool(clock.raw or _TIME.search(words))


def _recorded(account):
    raw = account.get("recorded_at", "").strip()
    clock = read_clock(raw)
    return clock.instant if clock.raw == raw else None


def _compare(first, second, seen, ordered):
    left, right = first["excerpt"], second["excerpt"]
    difference = _differences(left, right)
    differences = []
    if difference and difference not in {"time", "unresolved clock", "quantity"}:
        differences.append(difference)
    if difference == "time" and read_clock(left).instant and read_clock(right).instant:
        differences.append("time")
    before, after = _attributes(left, seen=seen), _attributes(right)
    for kind in sorted(before.keys() & after.keys()):
        a, b = before[kind], after[kind]
        if kind in {"color", "visibility"} and a[1] != b[1]:
            continue
        if kind == "color" and a[0].replace("grey", "gray") == b[0].replace("grey", "gray"):
            continue
        if kind == "visibility" and bool(a[0]) == bool(b[0]):
            continue
        if a != b and kind not in differences:
            differences.append(kind)
    new = sorted(after.keys() - seen) if ordered else []
    if not differences and not new:
        return None
    exposure = _EXPOSURE.search(right) if ordered else None
    return dict(label="Difference for review. An omission does not establish a change of belief.",
                first=first, second=second, differences=differences, new_details=new,
                exposure=exposure.group() if exposure else "", ordered=ordered)


def witness_drift(records, *, witness=""):
    """Compare consecutive attributed statements. Never infer identity or chronology from upload order."""
    gaps, groups, accounts, changes = [], defaultdict(list), [], []
    for record in records:
        if record.get("role") != _DISCOVERY:
            continue
        name = record.get("witness", "").strip().casefold()
        if witness and witness.strip().casefold() != name:
            continue
        if not valid_anchor(record) or not name or not record.get("event"):
            gaps.append("A statement lacks a current attribution, event or verified passage.")
            continue
        words = record["excerpt"]
        clock = read_clock(words)
        if unresolved_clock(words):
            gaps.append(f"Unresolved clock in {record['source_name']} · {record['location']}.")
        groups[(record["event"], name)].append(dict(record, raw_clock=clock.stated))

    def ordering(row):
        stamp = _recorded(row)
        return (not row.get("event_date"), row.get("event_date", ""), stamp is None,
                stamp.isoformat() if stamp else "", row["support_token"])

    for rows in groups.values():
        rows.sort(key=ordering)
        times = [_recorded(r) for r in rows]
        ordered = None not in times and len(set(times)) == len(rows)
        if not ordered:
            gaps.append(f"Recording order unresolved for {rows[0]['witness']} · {rows[0]['source_name']}.")
        accounts.extend(rows)
        seen = set()
        for first, second in pairwise(rows):
            change = _compare(first, second, seen, ordered)
            if change:
                changes.append(change)
    return dict(accounts=sorted(accounts, key=ordering), changes=changes, gaps=list(dict.fromkeys(gaps)))


def _quote(text, topic):
    """Select a short verbatim phrase while retaining the full passage on the trigger."""
    if topic == "time":
        return read_clock(text).raw
    pattern = {"color": _COLOR, "direction": _DIRECTION, "visibility": _VISIBILITY, "place": _PLACE}.get(topic)
    if pattern and (match := pattern.search(text)) and match.group().isprintable():
        return match.group()
    if topic == "quantity" and (number := _attributes(text).get(topic)):
        return number
    return text if len(text) <= 160 and text.isprintable() else ""


def draft_chapter(change):
    first, second = change["first"], change["second"]
    if (not all(valid_anchor(a) and a.get("role") == _DISCOVERY for a in (first, second))
            or first["event"] != second["event"]
            or first["witness"].strip().casefold() != second["witness"].strip().casefold()):
        raise ValueError("A chapter requires two verified accounts of the same event and witness.")
    topics = change["differences"] or change["new_details"]
    if not topics:
        raise ValueError("Choose a cited difference for review.")
    topic = topics[0]
    before, after = (_quote(row["excerpt"], topic) for row in (first, second))
    confront = f"That account contains the words “{before}”?" if before else "That was your account on this occasion?"
    expose = f"Your other account uses “{after}”?" if after else f"The wording about {topic} differs here?"
    prompts = (
        (second, f"You gave the account in {second['source_name']}?"),
        (first, f"You also gave the account in {first['source_name']}?"),
        (first, confront),
        (second, expose),
    )
    questions = [dict(step=step, question=text, anchor=anchor, if_admits=next_step,
                      if_denies_or_forgets=anchor)
                 for step, next_step, (anchor, text) in zip(_STEPS, (*_STEPS[1:], "end"), prompts, strict=True)]
    credit = [dict(kind="other account", anchor=first)]
    for source in (first, second):
        for kind, pattern in _CREDIT.items():
            if pattern.search(source["excerpt"]):
                credit.append(dict(kind=kind, anchor=source))
    return dict(chapter_id=identity("chapter", [first, second, topics]), label=_REVIEW,
                revision=0, witness=first["witness"], ordered=change["ordered"],
                topics=topics, questions=questions, credit=credit)


def revise_chapter(chapter, index, question, *, expected_revision):
    if type(expected_revision) is not int or expected_revision != chapter["revision"]:
        raise ValueError("The chapter changed. Read the current questions before saving.")
    if (type(index) is not int or not 0 <= index < len(chapter["questions"])
            or not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000
            or not question.isprintable()):
        raise ValueError("Choose a question and enter up to 2,000 printable characters.")
    updated = deepcopy(chapter)
    updated["revision"] += 1
    updated["questions"][index]["question"] = question.strip()
    return updated


def outline(chapter, format_name):
    title = f"Examination outline · {chapter['witness']}"
    blocks = [ExportBlock(title, "title"), ExportBlock(chapter["label"], "note"),
              ExportBlock(f"Revision {chapter['revision']} · {chapter['chapter_id']}", "metadata")]
    if not chapter["ordered"]:
        blocks.append(ExportBlock("Recording order unresolved. Do not assume which statement came first.", "note"))
    for question in chapter["questions"]:
        anchor = question["anchor"]
        if not valid_anchor(anchor) or anchor != question["if_denies_or_forgets"]:
            raise ValueError("A confrontation anchor changed.")
        if question.get("imported"):
            blocks.append(ExportBlock("Imported question. Check wording against the current originals.", "note"))
        blocks.extend((
            ExportBlock(question["step"].replace("_", " ").title(), "heading1"),
            ExportBlock(question["question"]),
            ExportBlock("If the witness admits, continue to " + question["if_admits"].replace("_", " ") + "."),
            ExportBlock("If the witness denies or forgets, check this passage before confronting."),
            ExportBlock(f"{anchor['source_name']} · {anchor['location']} · {anchor['witness']}", "citation"),
            ExportBlock(anchor["excerpt"], "citation"),
            ExportBlock(f"Original SHA-256 {anchor['original_sha256']} · passage SHA-256 "
                        f"{anchor['excerpt_digest']} · version {anchor['source_version_id']}", "metadata"),
        ))
        for key, label in (("bates", "Bates"), ("bbox", "Page region"), ("clip_ms", "Clip in milliseconds"),
                           ("raw_clock", "Clock wording"), ("recorded_at", "Recording time")):
            if anchor.get(key):
                blocks.append(ExportBlock(f"{label} · {anchor[key]}", "metadata"))
    blocks.append(ExportBlock("Credibility topics for review", "heading1"))
    for link in chapter["credit"]:
        anchor = link["anchor"]
        blocks.append(ExportBlock(f"{link['kind']} · {anchor['source_name']} · {anchor['location']}", "bullet"))
    if format_name == "md":
        return blocks_to_markdown(blocks)
    if format_name == "docx":
        return blocks_to_docx(blocks, title=title, created_at=datetime.now(UTC).isoformat())
    raise ValueError("Choose Markdown or Word.")
