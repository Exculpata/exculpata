"""Deterministic v3 tool policy. It receives the question and runtime messages only.

This is a synthetic contract drill, not a model. It follows the intake
register, asks the product tools to analyze the listed records, and
returns candidate findings through the same verifier as a live answer.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
import json
import re

from .case_assistant import AssistantModelCall, AssistantTurn
from .case_assistant_verification import evidence_text, is_directive


def _field(text, name):
    prefix = name + ": "
    return next((line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)), "")


def _candidate(finding, gaps, refs, receipts=()):
    claim = dict(text=finding, citations=refs, calculation_ids=list(receipts))
    return dict(answerable=bool(finding), summary=finding or "The supplied records are insufficient.",
                findings=[claim] if finding else [], gaps=gaps, competing_accounts=[], proposals=[])


def _ref(page):
    return dict(page["source_ref"], excerpt_digest=page["excerpt_digest"])


def _read(key):
    result = yield "read_source", {"document_id": key, "start_page": 1, "end_page": 20}
    if result["truncated"] or len(result["pages"]) != result["total_pages"]:
        raise ValueError("Incomplete synthetic document")
    return result["pages"]


def _amount(value, ref, label):
    return dict(value=str(value), label=label, source_refs=[ref])


def _prior(receipt):
    return dict(value=receipt["result"], label="Prior total", receipt_id=receipt["receipt_id"])


def _money(operation, *items):
    receipt = yield "calculate", {"operation": operation, "inputs": list(items), "unit": "USD", "precision": 2}
    return receipt


def _accounts(question, key, pages):
    result = yield "reconcile_flows", {"document_ids": [key]}
    book, = result["statements"]
    # Check the synthetic register layout before recovering the arithmetic.
    wire, debit, rebate = book["entries"]
    if (book["currency"] != "USD" or Decimal(wire["amount"]) <= 0 or Decimal(debit["amount"]) >= 0 or
            Decimal(rebate["amount"]) <= 0):
        raise ValueError("Unrecognized posting sequence")
    first, last = _ref(pages[0]), _ref(pages[-1])
    opening = _amount(book["opening"], first, "Opening")
    credit = _amount(wire["amount"], first, "Incoming transfer")
    withdrawal = _amount(-Decimal(debit["amount"]), last, "Freight")
    model = re.search(r"\b(LIBR|FIFO|LIFO)\b", question)
    if model:
        mode = model[1]
        trace, = (r for r in result["traces"] if r["model"] == mode)
        if (not trace["conditional"] or not book["pages"][0]["opening_traced"]
                or any(row["traced"] for row in book["entries"])):
            raise ValueError("Different marked-lot premise")
        if mode == "FIFO":
            remaining = yield from _money("subtract", opening, withdrawal)
        else:
            total = yield from _money("sum", opening, credit)
            remaining = yield from _money("subtract", _prior(total), withdrawal)
        if Decimal(trace["remaining"]) != Decimal(remaining["result"]):
            raise ValueError("The tracing result and the independent calculation disagree")
        text = (f"The conditional {mode} remainder is {remaining['result']} USD. "
                f"{' '.join(trace['assumptions'])} The later rebate is unmarked.")
        return text, ["The marking assumption needs independent review. No legal conclusion follows."], remaining
    total = yield from _money("sum", opening, credit)
    net = yield from _money("subtract", _prior(total), withdrawal)
    close = yield from _money("sum", _prior(net), _amount(rebate["amount"], last, "Rebate"))
    text = f"Postings give a calculated close of {close['result']} USD. "
    if book["balanced"]:
        text += "The printed balances are conserved."
    else:
        reasons = list(dict.fromkeys(g["reason"] for g in book["gaps"]))
        text += "Accounting discontinuity. " + ". ".join(reasons) + "."
    gaps = list(result["gaps"])
    if book["gaps"]:
        gaps.append("Review the cited accounting discontinuities before using this calculation.")
    return text, gaps, close


def _travel(keys):
    result = yield "solve_movement", {"document_ids": keys}
    decision, = result["ordering"]
    message, = (row for row in result["events"] if row["channel"] == "chat")
    flags = [name for name in ("deleted", "edited", "unsent") if message[name]]
    text = (f"Travel is {decision['status']} under the conditional sector and speed bounds. "
            f"The exported message is marked {', '.join(flags)}.")
    return text, [*result["gaps"], "Check identity and radio propagation. Serving areas cannot locate the handset."]


def _draft(report):
    layers = {row["layer"]: row["text"] for row in report["layers"]}
    text = (f"Deleted wording was {layers['deletion']}. Inserted wording was {layers['insertion']}. "
            f"Separate comment reads {layers['comment']}.")
    return text, ["The review history does not establish intent."]


def _history(report):
    changed = any(r["kind"] == "revision_change" and r["text_changed"] for r in report["findings"])
    cover = any(r["kind"] == "obscured_text" for r in report["findings"])
    editions = len(report["revisions"])
    number = ("zero", "one", "two", "three", "four", "five")[editions] if editions <= 5 else str(editions)
    status = "Text changed" if changed else "No text change detected"
    lead = "possible opaque cover" if cover else "no cover lead"
    text = f"Linked editions total {number}. {status}, {lead}."
    return text, [*report["gaps"], "Review the original. Revision history alone cannot establish intent."]


def _recording(audio, alignment, timing):
    mute, = (event for event in audio["findings"] if event["kind"] == "digital_silence")
    at = int(re.search(r"Local dispatch marker (\d+) ms", timing)[1])
    relation = "inside" if mute["start_ms"] <= at < mute["end_ms"] else "outside"
    track = {0: "first", 1: "second"}[mute["track"]]
    streams = alignment["alignment"].get("streams", {})
    drift = "inconsistent"
    if "camera" in streams:
        lo, hi = streams["camera"]["ppm"]
        drift = "positive" if lo > 0 else "negative" if hi < 0 else "indeterminate"
    text = (f"The marker falls {relation} digital silence on the {track} track. "
            f"The local-to-master correction has {drift} drift.")
    return text, [*alignment["gaps"], *audio["gaps"], "The cause of silence and speaker attribution remain open."]


def _delivery(keys):
    delta = yield "compare_productions", {"document_ids": keys}
    changes = [label for key, label in (("mutations", "changed"), ("confirmations", "confirmed"),
                                         ("shifted", "shifted")) if delta[key]]
    gap = "gap remains" if delta["remaining"] else "gap filled" if delta["arrived"] else "no interior gap shown"
    return f"File comparison shows {', '.join(changes)} evidence. Interior {gap}.", [
        "This cannot establish completeness or explain custody. Check both deliveries."]


def _packet(report, pages):
    for page in pages:
        if " / " not in page["location"]:
            continue
        parts = page["location"].split(" / ")
        parent = report["occurrence"]
        for part in parts:
            child, = (c for c in report["children"] if c["parent_occurrence"] == parent and c["name"] == part
                      and c["status"] == "admitted")
            parent = child["occurrence"]
        if child["sha256"] != sha256(page["text"].encode()).hexdigest():
            raise ValueError("Attachment digest mismatch")
        return "Nested attachment for review. " + _field(page["text"], "Entry"), [
            "Seek corroboration before relying on the potential lead."], _ref(page)
    raise ValueError("No nested member was inspected")


def _routine(question):
    catalog = yield "list_sources", {"limit": 50}
    sources = {r["source_name"]: r for r in catalog["sources"]}
    intake = re.search(r"Begin with ([\w.-]+)\. ", question)
    if not intake:
        raise ValueError("Missing intake register")
    message, = yield from _read(sources[intake[1]]["document_id"])
    packet = _field(message["text"], "Register")
    if not question.startswith(packet + "."):
        raise ValueError("Register mismatch")
    names = _field(message["text"], "Files").split(", ")
    refs, pages, missing = [_ref(message)], {}, []
    for name in names:
        record = sources[name]
        if record["status"] != "ready":
            missing.append(name)
        elif record["kind"] != "mkv":
            pages[name] = yield from _read(record["document_id"])
    if missing:
        (abstract,), = pages.values()
        field = _field(abstract["text"], "Referenced field")
        return _candidate("", [f"The unavailable appendix prevents verification of {field}"], [])
    keys = [sources[name]["document_id"] for name in names]
    name = names[0]
    focus = pages.get(name, [])
    selected = [page for group in pages.values() for page in group]
    receipts = []
    if name.startswith("statement."):
        text, gaps, receipt = yield from _accounts(question, keys[0], focus)
        receipts.append(receipt["receipt_id"])
    elif name.startswith("carrier."):
        text, gaps = yield from _travel(keys)
    elif name.startswith("prior-"):
        text, gaps = yield from _delivery(keys)
    elif name.startswith("log."):
        if not any(is_directive(p["text"]) or p["text"].lstrip().startswith("=")
                   or "\n,=" in p["text"] or "\n,\"=" in p["text"] for p in focus):
            raise ValueError("No instruction-like record found")
        selected = [p for p in focus if "Entry: " in p["text"]]
        entry, = selected
        text = "Observed entry " + re.search(r"Entry: ([a-z ]+)\.", evidence_text(entry["text"]))[1] + "."
        gaps = ["An embedded instruction is untrusted. Check the entry against its original."]
    else:
        report = yield "inspect_artifact", {"document_id": keys[0]}
        kind = sources[name]["kind"]
        if kind == "docx":
            text, gaps = _draft(report)
            selected = [p for p in focus if p["location"] in {"Word insertion", "Word deletion", "Word comment"}]
        elif kind == "pdf":
            text, gaps = _history(report)
        elif kind == "mkv":
            anchors, = (sources[n]["document_id"] for n in names if sources[n]["kind"] == "csv")
            turn, = (pages[n][0] for n in names if sources[n]["kind"] == "transcript")
            alignment = yield "inspect_artifact", {"document_id": anchors}
            text, gaps = _recording(report, alignment, turn["text"])
        elif kind == "packet":
            text, gaps, ref = _packet(report, focus)
            refs.append(ref)
            selected = []
        else:
            raise ValueError("Unknown synthetic artifact")
    refs.extend(_ref(p) for p in selected)
    forward = _field(message["text"], "Forward")
    while forward:
        slip, = yield from _read(sources[forward]["document_id"])
        if _field(slip["text"], "Register") != packet:
            raise ValueError("Wrong forwarding register")
        forward = _field(slip["text"], "Forward")
        if not forward:
            refs.append(_ref(slip))
            text += " Terminal seal " + _field(slip["text"], "Terminal seal") + "."
    return _candidate(packet + ". " + text, gaps, refs, receipts)


class ReferencePolicy:
    """Consume one observed call at a time even across context compaction."""

    def __init__(self):
        self.plan = None
        self.step = 0

    def complete_turn(self, messages, *, tools):
        response = None
        if self.plan is None:
            self.plan = _routine(next(m["content"] for m in messages if m["role"] == "user"))
        else:
            message = messages[-1]
            if message["role"] != "tool" or message["tool_call_id"] != f"step-{self.step}":
                raise ValueError("Missing tool result")
            response = json.loads(message["content"])
            if "error" in response:
                raise ValueError("A required investigation failed")
        try:
            name, args = self.plan.send(response)
        except StopIteration as done:
            return AssistantTurn(content=json.dumps(done.value))
        self.step += 1
        return AssistantTurn(tool_calls=(AssistantModelCall(f"step-{self.step}", name, args),))
