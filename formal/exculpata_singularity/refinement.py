"""Closed synthetic trace vocabulary. Never inject arbitrary data into TLC source."""
from __future__ import annotations

import json


INITIAL = dict(
    sources=1, child=False, member=True, attempt=1, crashed=False, recovered=False,
    written=False, progress=0, revision=0, human=0, lastHuman=0, exposed=False,
    delta=False, proof=0, cited=False, checked=False, private=False,
    restored=False, authenticated=False, exiting=False, confirmed=False, purged=False,
)
ACTIONS = frozenset((
    "Start", "Crash", "Resume", "Record", "Edit", "StaleEditor", "LateWorker",
    "Child", "Supplement", "Revoke", "DeniedRead", "Open", "Disclose", "Restore",
    "Exit", "Confirm", "Purge",
))


def _require(condition, step):
    if not condition:
        raise ValueError(f"Invalid trace at observation {step}.")


def _changes(action, before, after, step):
    """A second, executable oracle for the bounded experiment schedule."""
    if action == "Start":
        _require(step == 0, step)
        return INITIAL
    _require(before is not None and not before["purged"], step)
    if before["exiting"]:
        if before["confirmed"]:
            _require(action == "Purge", step)
            return dict(INITIAL, sources=0, member=False, attempt=0,
                        exiting=True, confirmed=True, purged=True)
        _require(action == "Confirm", step)
        return dict(confirmed=True)
    match action:
        case "Crash":
            _require(before["attempt"] == 1 and not before["written"], step)
            return dict(crashed=True)
        case "Resume":
            _require(before["crashed"], step)
            return dict(attempt=2, crashed=False, recovered=True)
        case "Record":
            _require(before["recovered"] and before["member"], step)
            return dict(written=True, progress=1)
        case "Edit":
            _require(before["member"] and before["written"] and after["human"] in (1, 2), step)
            return dict(revision=1, human=after["human"], lastHuman=after["human"])
        case "StaleEditor" | "LateWorker":
            _require(before["revision"] == 1, step)
            return {}
        case "Child":
            return dict(child=True)
        case "Supplement":
            return dict(sources=2, delta=True, proof=0)
        case "Revoke":
            return dict(member=False, exposed=False)
        case "DeniedRead":
            _require(not before["member"], step)
            return {}
        case "Open":
            _require(before["member"], step)
            return dict(exposed=True)
        case "Disclose":
            _require(before["member"], step)
            return dict(proof=before["sources"], cited=True, checked=True, exposed=True)
        case "Restore":
            _require(before["member"], step)
            return dict(authenticated=True, restored=True)
        case "Exit":
            _require(before["written"], step)
            return dict(exiting=True, exposed=False)
        case _:
            raise ValueError("Unknown or premature action.")


def validate(rows):
    _require(type(rows) is list and len(rows) == len(ACTIONS), 0)
    seen = set()
    before = None
    for step, row in enumerate(rows):
        _require(type(row) is dict and set(row) == {"action", "state"}, step)
        action, after = row["action"], row["state"]
        _require(type(action) is str and action in ACTIONS and action not in seen, step)
        _require(type(after) is dict and set(after) == INITIAL.keys(), step)
        for key, expected in INITIAL.items():
            _require(type(after[key]) is type(expected), step)
            if type(expected) is int:
                _require(0 <= after[key] <= 2, step)
        delta = _changes(action, before, after, step)
        _require(after == {**(before or {}), **delta}, step)
        seen.add(action)
        before = after
    _require(before["purged"] and seen == ACTIONS, len(rows))


def canonical(rows):
    validate(rows)
    return json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii")


def tla_sequence(rows):
    validate(rows)
    records = []
    for row in rows:
        fields = ", ".join(f"{k} |-> {str(row['state'][k]).upper()}" for k in INITIAL)
        records.append(f'[action |-> "{row["action"]}", state |-> [{fields}]]')
    return "<<\n" + ",\n".join(records) + "\n>>"
