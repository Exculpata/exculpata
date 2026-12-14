#!/usr/bin/env python3
"""Offline Exculpata v2 verifier. Run a trusted copy with python -I -S.

A root authenticates an export snapshot. An opening proves membership, never
completeness, authorship, interpretation, or the truth of an observation.
The standalone release in tools/ must remain byte-identical to this file.
"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import io
import json
import math
import os
import re
import secrets
import stat
import struct
import sys
import unicodedata
import zipfile
import zlib
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path, PurePosixPath

SCHEMA = "exculpata.proof.v2"
INDEX_MEMBER = PurePosixPath("index").with_suffix(".html").as_posix()
JURY_MEMBER = PurePosixPath("jury").with_suffix(".html").as_posix()
MANIFEST_MEMBER = PurePosixPath("manifest").with_suffix(".json").as_posix()
PROOF_MEMBER = PurePosixPath("proof").with_suffix(".json").as_posix()
_MAX_BYTES = 250 * 1024 * 1024
_DEPTH = 128
_ID = re.compile(r"[a-zA-Z0-9_.-]{1,200}")
_HEX = re.compile(r"[0-9a-f]{64}")
_INVALID = (KeyError, IndexError, ValueError, TypeError, AttributeError, ArithmeticError,
            OSError, RecursionError, zipfile.BadZipFile, zlib.error, struct.error, EOFError, NotImplementedError)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _require(condition):
    if not condition:
        raise ValueError("Evidence commitment or replay failed.")


def _hash(data):
    return hashlib.sha256(data).digest()


def _key(identifier):
    return int.from_bytes(_hash(b"\x02" + identifier.encode())[:_DEPTH // 8], "big")


def _leaf(row):
    return _hash(b"\x00" + canonical(row))


def _combine(left, right):
    return _hash(b"\x01" + left + right)


def _tree(records, seed, selected=()):
    """Sparse tree. Blind every empty subtree with a distinct per-export mask.

    The public proof contains no seed, population size, position counters,
    or recognizable empty digests. Never reuse a seed between exports.
    """
    _require(_HEX.fullmatch(seed))
    mask = b"\x03" + bytes.fromhex(seed)
    level = {_key(r["id"]): _leaf(r) for r in records}
    _require(len(level) == len(records))
    paths = {k: [] for k in selected}
    for height in range(_DEPTH):
        def node(pos, height=height, level=level):
            if pos in level:
                return level[pos]
            return _hash(mask + bytes([height]) + pos.to_bytes(_DEPTH // 8, "big"))

        for key, path in paths.items():
            path.append(node((_key(key) >> height) ^ 1).hex())
        level = {p: _combine(node(p * 2), node(p * 2 + 1)) for p in {n >> 1 for n in level}}
    return level[0].hex(), paths


def _number(raw):
    _require(type(raw) is str and len(raw) <= 256 and
             re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", raw))
    return Fraction(raw)


def _time_delta(op, raw):
    _require(len(raw) == 2 and all(type(v) is str and len(v) <= 64 for v in raw))
    if op == "days_between":
        a, b = map(date.fromisoformat, raw)
        return Fraction((b - a).days)
    media = re.compile(r"(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(\.\d{1,6})?")
    if all(media.fullmatch(v) for v in raw):
        times = []
        for value in raw:
            first, second, third, frac = media.fullmatch(value).groups()
            base = int(first) * 60 + int(second)
            times.append((base * 60 + int(third) if third else base) + Fraction(frac or "0"))
        delta = times[1] - times[0]
    else:
        iso = re.compile(r"\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?"
                         r"(?:[Zz]|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?")
        _require(all(iso.fullmatch(v) and not v.endswith(("-00:00", "-0000")) for v in raw))
        a, b = (datetime.fromisoformat(v.replace("z", "Z")) for v in raw)
        _require(bool(a.tzinfo) == bool(b.tzinfo))
        delta = Fraction((b - a) // timedelta(microseconds=1), 1_000_000)
    return delta / (60 if op == "minutes_between" else 1)


def _calculation(row, by_id):
    _require(set(row) == {"id", "kind", "operation", "inputs", "precision", "result"})
    op, precision, inputs = row["operation"], row["precision"], row["inputs"]
    _require(type(precision) is int and -1 <= precision <= 12)
    _require(type(inputs) is list and 1 <= len(inputs) <= 5000)
    values, deps = [], set()
    for item in inputs:
        _require(set(item) in ({"id", "value"}, {"id", "value", "refs"}))
        key = item["id"]
        source = by_id[key]
        extra = item.get("refs", [])
        _require(type(extra) is list and len(extra) <= 5000)
        if source["kind"] == "calculation":
            _require(not extra and source["result"] == item["value"])
        else:
            _require(source["kind"] in ("original", "locator"))
            _require(all(by_id[k]["kind"] in ("original", "locator") for k in extra))
        deps.update([key, *extra])
        values.append(item["value"])
    if op in ("seconds_between", "minutes_between", "days_between"):
        actual = _time_delta(op, values)
    else:
        actual = _numeric(op, list(map(_number, values)))
    _check_result(actual, precision, row["result"])
    return deps


def _check_result(actual, precision, result):
    _require(type(precision) is int and -1 <= precision <= 12)
    if precision >= 0:
        scale = 10 ** precision
        rounded = math.floor(abs(actual) * scale + Fraction(1, 2))
        actual = Fraction(rounded if actual >= 0 else -rounded, scale)
    _require(actual == _number(result))


def _numeric(op, values):
    if op in ("sum", "running_balance", "count"):
        actual = sum(values)
    elif op == "subtract" and len(values) >= 2:
        actual = values[0] - sum(values[1:])
    elif op == "negate" and len(values) == 1:
        actual = -values[0]
    elif op == "multiply" and 2 <= len(values) <= 50:
        actual = math.prod(values)
    elif op in ("divide", "percent") and len(values) == 2 and values[1]:
        actual = values[0] / values[1] * (100 if op == "percent" else 1)
    elif op == "avg":
        actual = sum(values) / len(values)
    elif op in ("min", "max"):
        actual = min(values) if op == "min" else max(values)
    else:
        raise ValueError("Invalid operation or arity.")
    return actual


def _infeasible(edges):
    distance = {v: 0 for edge in edges for v in (edge["left"], edge["right"])}
    for _ in distance:
        changed = False
        for edge in edges:
            a, b = edge["left"], edge["right"]
            candidate = distance[b] + edge["upper"]
            if candidate < distance[a]:
                distance[a] = candidate
                changed = True
        if not changed:
            return False
    return bool(distance)


def _unsat(row, by_id):
    _require(set(row) == {"id", "kind", "constraints"})
    edges = row["constraints"]
    _require(type(edges) is list and 1 <= len(edges) <= 128)
    deps = set()
    for edge in edges:
        _require(set(edge) == {"left", "right", "upper", "refs"})
        _require(_ID.fullmatch(edge["left"]) and _ID.fullmatch(edge["right"]))
        _require(type(edge["upper"]) is int and abs(edge["upper"]) < 2**53)
        _require(type(edge["refs"]) is list and edge["refs"])
        for key in edge["refs"]:
            _require(by_id[key]["kind"] in ("original", "locator"))
            deps.add(key)
    _require(_infeasible(edges))
    for i in range(len(edges)):
        _require(not _infeasible(edges[:i] + edges[i + 1:]))
    return deps


def safe_member(path):
    member = PurePosixPath(path)
    return bool(member.parts and not member.is_absolute() and str(member) == path
                and ".." not in member.parts and not re.search(r"[\\:]", path)
                and all(unicodedata.category(c) not in {"Cc", "Cf"} for c in path))


def _safe(path):
    _require(safe_member(path))
    return path


def _label_gap(row, by_id):
    _require(set(row) == {"id", "kind", "before", "after", "first", "last"})
    before, after = row["before"], row["after"]
    for edge in (before, after):
        _require(set(edge) == {"source", "label", "basis", "load_sha256"})
        _require(by_id[edge["source"]]["kind"] == "original")
        _require((edge["basis"] == "filename candidate" and edge["load_sha256"] == "")
                 or (edge["basis"] == "load file" and _HEX.fullmatch(edge["load_sha256"])))
    labels = [before["label"], row["first"], row["last"], after["label"]]
    _require(all(type(text) is str and len(text) <= 66 and text.isprintable() for text in labels))
    fields = [re.fullmatch(r"([^\d\s/\\]{0,48})([0-9]{1,18})", text) for text in labels]
    _require(all(fields) and len({(f[1], len(f[2])) for f in fields}) == 1)
    a, b, c, d = (int(f[2]) for f in fields)
    _require(a + 1 == b <= c == d - 1)
    return {before["source"], after["source"]}


def _extremum(planes, bound, direction):
    """Feasible at the claimed bound and infeasible one infinitesimal step beyond it.

    Each a*x + b*y <= c gives a bound on the remaining coordinate y.
    Ordered pairs compare that bound and its directional derivative exactly.
    Convexity means an outward step would exist if a better point existed.
    """
    lower = upper = None
    blocked = False
    for a, b, c in planes:
        residual = c - a * bound
        if not b:
            _require(residual >= 0)
            blocked |= residual == 0 and direction * a > 0
        else:
            item = residual / b, Fraction(-direction * a, b)
            if b > 0:
                upper = min(upper, item) if upper is not None else item
            else:
                lower = max(lower, item) if lower is not None else item
    _require(lower is not None and upper is not None and lower[0] <= upper[0])
    _require(blocked or lower > upper)


def _affine(row):
    limit = row["max_ppm"]
    _require(type(limit) is int and 0 <= limit < 1_000_000)
    planes = [(1, 0, limit), (-1, 0, limit)]
    for item in row["anchors"]:
        local, radius = item["local_ms"], item["uncertainty_ms"]
        delta = item["master_ms"] - local
        for sign in (-1, 1):
            planes.append((sign * local, sign * 1_000_000, (sign * delta + radius) * 1_000_000))
    for key in ("exact_ppm", "exact_offset_ms"):
        values = row[key]
        _require(type(values) is list and len(values) == 2)
        for text, direction in zip(values, (-1, 1), strict=True):
            _require(type(text) is str and len(text) <= 100 and re.fullmatch(r"-?[0-9]+(?:/[1-9][0-9]*)?", text))
            value = Fraction(text)
            _require(str(value) == text)
            _extremum(planes, value, direction)
        planes = [(b, a, c) for a, b, c in planes]
    low, high = map(Fraction, row["exact_offset_ms"])
    _require(row["offsets"] == [math.floor(low), math.ceil(high)])


def _position(step, seen):
    key = step["page"], step["row"]
    _require(all(type(n) is int and 0 < n < 2**31 for n in key) and key not in seen)
    seen.add(key)


def _trace(row):
    _require(set(row) == {"id", "kind", "source", "currency", "model", "steps", "remaining", "spent_traced"})
    _require(row["model"] in ("LIBR", "FIFO", "LIFO") and re.fullmatch("[A-Z]{3}", row["currency"]))
    _require(type(row["steps"]) is list and 1 <= len(row["steps"]) <= 100_000)
    balance = marked = deposited = Fraction(0)
    seen, lots = set(), deque()
    for step in row["steps"]:
        _require(set(step) == {"amount", "traced", "balance", "remaining", "page", "row"})
        _position(step, seen)
        amount = _number(step["amount"])
        _require(type(step["traced"]) is bool and (not step["traced"] or amount > 0))
        balance += amount
        _require(balance >= 0 and balance == _number(step["balance"]))
        if step["traced"]:
            deposited += amount
            marked += amount
        if row["model"] == "LIBR":
            marked = min(marked, balance)
        elif amount > 0:
            lots.append([amount, step["traced"]])
        else:
            fifo = row["model"] == "FIFO"
            while amount < 0:
                lot = lots[0 if fifo else -1]
                used = min(-amount, lot[0])
                amount += used
                lot[0] -= used
                if lot[1]:
                    marked -= used
                if not lot[0]:
                    lots.popleft() if fifo else lots.pop()
        _require(marked == _number(step["remaining"]))
    _require(marked == _number(row["remaining"]) and deposited - marked == _number(row["spent_traced"]))


def _interest(row):
    _require(set(row) == {"id", "kind", "source", "steps", "exact_lower_percent", "exact_upper_percent"})
    _require(type(row["steps"]) is list and 1 <= len(row["steps"]) <= 64)
    seen = set()
    lower = upper = Fraction(100)
    fields = ("shares", "outstanding", "split", "issued", "options", "convertible", "unknown_pool")
    for step in row["steps"]:
        allowed = {"row", "page", *fields}
        _require(allowed <= set(step) <= allowed | {"other_rights"})
        _position(step, seen)
        quantities = [_number(step[key]) if key != "shares" or step[key] != "REDACTED"
                      else Fraction(0) for key in fields]
        other_rights = _number(step["other_rights"]) if "other_rights" in step else Fraction(0)
        _require(min(quantities) >= 0 and other_rights >= 0)
        owned, total, split, issued, options, convertible, pool = quantities
        denominator, held, rights = total * split + issued, owned * split, options + convertible
        _require(split > 0 and total > 0 and owned <= total and held + pool <= denominator)
        lower *= held / (denominator + other_rights)
        upper *= (held + pool + rights) / (denominator + rights)
    _require([str(lower), str(upper)] == [row["exact_lower_percent"], row["exact_upper_percent"]])


def _calibration(row):
    fields = {"id", "kind", "source", "anchors", "offsets", "stream"}
    if row["kind"] == "affine":
        fields.update(("max_ppm", "exact_ppm", "exact_offset_ms"))
    _require(set(row) == fields)
    _require(re.fullmatch(r"[\w .:+-]{1,100}", row["stream"]))
    _require(type(row["anchors"]) is list and 1 <= len(row["anchors"]) <= 10000)
    intervals = []
    for item in row["anchors"]:
        _require(set(item) == {"local_ms", "master_ms", "uncertainty_ms", "support"})
        _require(re.fullmatch(r"Row [0-9]+", item["support"]))
        _require(all(type(item[k]) is int and abs(item[k]) < 2**53
                     for k in ("local_ms", "master_ms", "uncertainty_ms")))
        delta, radius = item["master_ms"] - item["local_ms"], item["uncertainty_ms"]
        _require(radius >= 0)
        intervals.append((delta - radius, delta + radius))
    _require(all(type(n) is int and abs(n) < 2**53 for n in row["offsets"]))
    if row["kind"] == "affine":
        _affine(row)
        return
    low = max(start for start, end in intervals)
    high = min(end for start, end in intervals)
    _require(low <= high and row["offsets"] == [low, high])


def _dependencies(row, by_id):
    kind = row["kind"]
    if kind == "original":
        _require(set(row) == {"id", "kind", "version", "path", "media_type", "sha256"})
        _require(_ID.fullmatch(row["version"]) and _HEX.fullmatch(row["sha256"]))
        _require(_safe(row["path"]).startswith("originals/"))
        _require(type(row["media_type"]) is str)
        return set()
    if kind == "private":
        _require(set(row) == {"id", "kind", "sha256"} and _HEX.fullmatch(row["sha256"]))
        return set()
    if kind == "calculation":
        return _calculation(row, by_id)
    if kind == "unsat":
        return _unsat(row, by_id)
    if kind == "label_gap":
        return _label_gap(row, by_id)
    _require(by_id[row["source"]]["kind"] == "original")
    if kind in ("calibration", "affine"):
        _calibration(row)
    elif kind == "trace":
        _trace(row)
    elif kind == "interest":
        _interest(row)
    elif kind == "locator":
        _require(set(row) == {"id", "kind", "source", "unit", "digest", "token"})
        _require(_HEX.fullmatch(row["digest"]) and re.fullmatch(r"[0-9a-f]{40}", row["token"]))
        _require(type(row["unit"]) is str and row["unit"])
    elif kind == "frame":
        _require(set(row) == {"id", "kind", "source", "sha256", "page", "bbox"})
        _require(_HEX.fullmatch(row["sha256"]) and type(row["page"]) is int and 1 <= row["page"] < 2**53)
        if row["bbox"] is not None:
            _require(type(row["bbox"]) is list and len(row["bbox"]) == 4)
            x0, y0, x1, y1 = map(_number, row["bbox"])
            _require(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)
            _require(float(x0) < float(x1) and float(y0) < float(y1))
    elif kind == "clip":
        _require(set(row) == {"id", "kind", "source", "sha256", "start_ms", "end_ms",
                              "media_type", "subtitle"})
        _require(_HEX.fullmatch(row["sha256"]) and row["media_type"] in ("video/mp4", "audio/wav"))
        _require(type(row["start_ms"]) is type(row["end_ms"]) is int)
        _require(0 <= row["start_ms"] < row["end_ms"] < 2**53 and type(row["subtitle"]) is str)
    else:
        raise ValueError("Unsupported evidence record.")
    return {row["source"]}


def _validate(records):
    _require(type(records) is list and 0 < len(records) <= 100_000)
    by_id = {row["id"]: row for row in records}
    _require(len(records) == len(by_id) and all(_ID.fullmatch(k) for k in by_id))
    paths = [row["path"].casefold() for row in records if row["kind"] == "original"]
    _require(len(set(paths)) == len(paths))
    deps = {k: _dependencies(row, by_id) for k, row in by_id.items()}
    # Reject cycles independent of display order or plausible numeric results.
    pending = {key: len(edges) for key, edges in deps.items()}
    users = {key: [] for key in deps}
    for key, edges in deps.items():
        for target in edges:
            users[target].append(key)
    work = [k for k in pending if not pending[k]]
    while work:
        for key in users[work.pop()]:
            pending[key] -= 1
            if not pending[key]:
                work.append(key)
    _require(not any(pending.values()))
    return by_id, deps


def merkle_evidence(records):
    """Freeze records as a fresh, blinded, full v2 commitment."""
    try:
        rows = sorted(json.loads(canonical(records)), key=lambda r: r["id"])
        _validate(rows)
        seed = secrets.token_hex(32)
        root, _ = _tree(rows, seed)
        return {"schema": SCHEMA, "seed": seed, "root_sha256": root, "records": rows}
    except _INVALID as exc:
        raise ValueError("Invalid evidence records.") from exc


def disclose_evidence(full, identifiers):
    """Open the requested leaves plus the exact dependency closure."""
    try:
        _require(set(full) == {"schema", "seed", "root_sha256", "records"} and full["schema"] == SCHEMA)
        rows = full["records"]
        entries, deps = _validate(rows)
        work = list(identifiers)
        _require(work and not isinstance(identifiers, str))
        selected = set()
        while work:
            key = work.pop()
            if key not in selected:
                _require(entries[key]["kind"] != "private")
                selected.add(key)
                work.extend(deps[key])
        root, paths = _tree(rows, full["seed"], selected)
        _require(root == full["root_sha256"])
        return {"schema": SCHEMA, "root_sha256": root, "paths": paths,
                "records": json.loads(canonical([entries[k] for k in sorted(selected)]))}
    except _INVALID as exc:
        raise ValueError("Cannot disclose this selection.") from exc


def _verify_proof(proof, originals, expected_root):
    root, rows = proof["root_sha256"], proof["records"]
    _require(root == expected_root)
    _require(_HEX.fullmatch(root) and proof["schema"] == SCHEMA)
    by_id, _ = _validate(rows)
    _require(list(by_id) == sorted(by_id))
    if "seed" in proof:
        _require(set(proof) == {"schema", "root_sha256", "records", "seed"})
        _require(_tree(rows, proof["seed"])[0] == root)
    else:
        _require(set(proof) == {"schema", "root_sha256", "records", "paths"})
        _require(type(proof["paths"]) is dict and set(proof["paths"]) == set(by_id))
        for key, row in by_id.items():
            node, position = _leaf(row), _key(key)
            path = proof["paths"][key]
            _require(row["kind"] != "private" and type(path) is list and len(path) == _DEPTH)
            for sibling in path:
                _require(_HEX.fullmatch(sibling))
                other = bytes.fromhex(sibling)
                node = _combine(other, node) if position & 1 else _combine(node, other)
                position >>= 1
            _require(node.hex() == root)
    for row in rows:
        if row["kind"] == "original":
            if isinstance(originals, zipfile.ZipFile):
                with originals.open(row["path"], "r") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                _require(digest == row["sha256"])
                continue
            file = originals[row["id"]]
            if isinstance(file, bytes):
                digest = _hash(file).hex()
            else:
                _require(isinstance(file, Path) and not file.is_symlink() and file.is_file())
                with file.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
            _require(digest == row["sha256"])


def verify_disclosure(proof, originals, *, expected_root):
    """Replay arithmetic and minimal conflicts and authenticate original bytes."""
    try:
        _verify_proof(proof, originals, expected_root)
        return True
    except _INVALID:
        return False


def _bytes(member):
    return member.read_bytes() if isinstance(member, Path) else member


def _size(member):
    return member.stat().st_size if isinstance(member, Path) else len(member)


def _read(member):
    raw = _bytes(member)
    data = json.loads(raw)
    _require(canonical(data) == raw)
    return data


def binder_commitment(manifest):
    """Bind the complete folder including viewer, excluding the proof's own entry."""
    files = [entry for entry in manifest["files"] if entry["path"] != PROOF_MEMBER]
    metadata = {k: v for k, v in manifest.items() if k not in ("total_bytes", "total_files")}
    return _hash(canonical({**metadata, "files": files})).hex()


def _verify_saved_answers(files, manifest):
    evidence = {k: v for k, v in manifest.items() if k not in ("total_bytes", "total_files", "evidence_sha256")}
    entries = evidence["files"] = [e for e in manifest["files"] if e["path"] not in (INDEX_MEMBER, PROOF_MEMBER)]
    _require(_hash(canonical(evidence)).hex() == manifest["evidence_sha256"])
    originals = {}
    for item in entries:
        if item["path"].startswith("originals/"):
            key = item["document_id"]
            _require(key not in originals)
            originals[key] = (item["source_version_id"], item["sha256"])
    saved = [e for e in entries if e["path"].startswith("proofs/")]
    _require(type(manifest["proof_count"]) is int and len(saved) == manifest["proof_count"])
    for entry in saved:
        answer = _read(files[entry["path"]])
        _require(answer.get("schema") == "exculpata.proof.v1" and answer["matter_id"] == manifest["matter_id"])
        chain = bytes(32)
        for key in sorted(answer.keys() - {"root_sha256"}):
            chain = _hash(chain + canonical([key, answer[key]]))
        _require(chain.hex() == entry["root_sha256"] == answer["root_sha256"])
        for source in answer["inventory"] + answer["spans"]:
            _require(originals[source["document_id"]] == (source["source_version_id"], source["original_sha256"]))


def _verify_binder(files, proof):
    manifest = _read(files[MANIFEST_MEMBER])
    _require(manifest["schema"] == "exculpata-courtroom-binder-v4")
    private = [r for r in proof["records"] if r["kind"] == "private"]
    _require(private == [{"id": "binder", "kind": "private", "sha256": binder_commitment(manifest)}])
    entries = manifest["files"]
    _require(type(manifest["total_bytes"]) is int and type(manifest["total_files"]) is int)
    # The sidecar cannot hash itself. Its location, shape, length and digest
    # must all be determined by the verified proof bytes alone.
    _require(entries[-1]["path"] == PROOF_MEMBER and set(entries[-1]) == {"path", "bytes", "sha256"})
    _require(type(entries[-1]["bytes"]) is int)
    names = {row["path"] for row in entries}
    _require(len(names) == len(entries) == manifest["total_files"])
    _require({INDEX_MEMBER, JURY_MEMBER, PROOF_MEMBER, _VERIFIER} <= names)
    _require(set(files) == names | {MANIFEST_MEMBER} and MANIFEST_MEMBER not in names)
    total = 0
    for row in entries:
        member = files[row["path"]]
        _require(type(row["bytes"]) is int and _size(member) == row["bytes"])
        total += row["bytes"]
        _require(_hash(_bytes(member)).hex() == row["sha256"])
    _require(total == manifest["total_bytes"])
    _verify_saved_answers(files, manifest)
    # A presentation label and a Merkle leaf cannot disagree about which
    # version of an original supplied the bytes.
    by_path = {entry["path"]: entry for entry in entries}
    for row in proof["records"]:
        if row["kind"] == "original":
            entry = by_path[row["path"]]
            _require((entry["document_id"], entry["source_version_id"], entry["sha256"], entry["media_type"]) ==
                     (row["id"], row["version"], row["sha256"], row["media_type"]))


_VERIFIER = "verify_exculpata_proof.py"
_MAX_FILES = 65_534
_MAX_DIRECTORY = 16 * 1024**2
_END = struct.Struct("<4s4H2IH")


def _verify_members(files, expected_root, selective, *, check_verifier=True):
    _require(_HEX.fullmatch(expected_root))
    _require(sum(_size(member) for member in files.values()) <= _MAX_BYTES)
    _require(_VERIFIER in files and _size(files[_VERIFIER]) > 0)
    if check_verifier:
        _require(_bytes(files[_VERIFIER]) == Path(__file__).read_bytes())
    proof = _read(files[PROOF_MEMBER])
    originals = {r["id"]: files[r["path"]] for r in proof["records"] if r["kind"] == "original"}
    if "paths" in proof:
        names = {r["path"] for r in proof["records"] if r["kind"] == "original"}
        _require("seed" not in proof and set(files) == names | {_VERIFIER, PROOF_MEMBER})
    else:
        _require(not selective and "seed" in proof)
        _verify_binder(files, proof)
    _verify_proof(proof, originals, expected_root)
    return proof


def _folder_members(directory):
    _require(not directory.is_symlink() and directory.is_dir())
    # Full binders own the entire tree. An extracted opening owns the top-level
    # files and its originals tree. Never follow links into a different folder.
    proof = directory / PROOF_MEMBER
    _require(not proof.is_symlink() and proof.is_file() and proof.stat().st_size <= _MAX_BYTES)
    opened = "paths" in _read(proof)
    files, pending = {}, [directory]
    ignored = False
    while pending:
        folder = pending.pop()
        for path in folder.iterdir():
            _require(not path.is_symlink() and not path.is_junction())
            if path.is_dir():
                if opened and folder == directory and path.name != "originals":
                    ignored = True
                else:
                    pending.append(path)
            else:
                _require(path.is_file() and len(files) < _MAX_FILES)
                files[_safe(path.relative_to(directory).as_posix())] = path
    if ignored:
        print("Warning: unrelated subfolders outside the opening are not authenticated. "
              "Never share this folder. Verify and share only the selective ZIP.", file=sys.stderr)
    return files


def verify_directory(directory, *, expected_root, selective=False):
    """Verify extracted data. Use selective=True to require an opening."""
    try:
        return _verify_members(_folder_members(Path(directory)), expected_root, selective)
    except _INVALID as exc:
        raise ValueError("Invalid binder or disclosure directory.") from exc


def _archive_index(stream):
    """Preflight the single-disk ZIP profile emitted by this exporter before ZipFile allocates."""
    end = stream.seek(0, io.SEEK_END)
    _require(_END.size <= end <= _MAX_BYTES + 2 * _MAX_DIRECTORY + 1024**2)
    stream.seek(end - _END.size)
    signature, disk, first, local, count, size, start, comment = _END.unpack(stream.read(_END.size))
    _require(signature == b"PK\x05\x06" and disk == first == comment == 0)
    _require(0 < local == count <= _MAX_FILES and size <= _MAX_DIRECTORY and start + size == end - _END.size)
    # ZipFile follows a ZIP64 locator immediately before the end record, even
    # when the ordinary index claims to fit. Do not let it replace these bounds.
    _require(size >= 46 * count)
    stream.seek(end - _END.size - 20)
    _require(stream.read(4) != b"PK\x06\x07")
    return count, size, start


def _archive_member(stream, info):
    # Requiring contiguous, matching headers excludes alternate paths, hidden
    # local entries, data descriptors and prepended content.
    _require(stream.tell() == info.header_offset)
    header = info.FileHeader(False)
    _require(stream.read(len(header)) == header)
    remaining = info.compress_size
    inflater = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    body = io.BytesIO()
    while remaining:
        chunk = stream.read(min(65536, remaining))
        _require(chunk)
        remaining -= len(chunk)
        if inflater:
            chunk = inflater.decompress(chunk, info.file_size - body.tell() + 1)
            _require(not inflater.unused_data and not inflater.unconsumed_tail)
        _require(body.tell() + len(chunk) <= info.file_size)
        body.write(chunk)
    _require((not inflater or inflater.eof) and body.tell() == info.file_size)
    data = body.getvalue()
    _require(zlib.crc32(data) == info.CRC)
    return data


def _archive_members(stream):
    count, size, start = _archive_index(stream)
    with zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        _require(len(entries) == count and archive.start_dir == start and not archive.comment)
        _require(size == sum(46 + len(i.filename.encode("utf-8")) for i in entries))
        _require(sum(i.file_size for i in entries) <= _MAX_BYTES)
        _require(len({i.filename.casefold() for i in entries}) == count)
        for info in entries:
            _require(_safe(info.filename) == info.orig_filename and not info.is_dir())
            _require(not info.extra and not info.comment and info.flag_bits in (0, 0x800))
            _require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            _require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG))
            _require(not info.external_attr & 0x10)
        stream.seek(0)
        files = {i.filename: _archive_member(stream, i) for i in entries}
        _require(stream.tell() == start)
    return files


def _zip_files(source):
    if isinstance(source, bytes):
        return _archive_members(io.BytesIO(source))
    if hasattr(source, "read"):
        return _archive_members(source)
    path = Path(source)
    _require(not path.is_symlink() and path.is_file())
    with path.open("rb") as stream:
        return _archive_members(stream)


def verify_zip(source, *, expected_root, selective=False):
    """Verify an unopened ZIP path, bytes or seekable binary stream. Never extract members."""
    try:
        return _verify_members(_zip_files(source), expected_root, selective)
    except _INVALID as exc:
        raise ValueError("Invalid binder or disclosure ZIP.") from exc


def disclosure_zip(full, selected, read):
    proof = disclose_evidence(full, selected)
    files = {r["id"]: read(r["path"]) for r in proof["records"] if r["kind"] == "original"}
    _verify_proof(proof, files, full["root_sha256"])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("verify_exculpata_proof.py", Path(__file__).read_bytes())
        archive.writestr(PROOF_MEMBER, canonical(proof))
        for row in proof["records"]:
            if row["kind"] == "original":
                archive.writestr(row["path"], files[row["id"]])
        _require(sum(info.file_size for info in archive.infolist()) <= _MAX_BYTES)
    package = output.getvalue()
    verify_zip(package, expected_root=full["root_sha256"], selective=True)
    return package


_SECTIONS = ("exhibits", "calculations", "chapters", "gaps")
_SUPPLEMENT = "exculpata.binder-supplement.v1-to-v2"
_RESERVED = {"__proto__", "prototype", "constructor"}


def _check_inventory(inventory):
    _require(type(inventory) is dict and set(inventory) == set(_SECTIONS))
    for rows in inventory.values():
        _require(type(rows) is dict and len(rows) <= 100_000)
        for key, digest in rows.items():
            _require(type(key) is str and key not in _RESERVED and _ID.fullmatch(key))
            _require(type(digest) is str and _HEX.fullmatch(digest))


def _commit(value):
    return _hash(canonical(value)).hex()


def _inventory_commit(inventory):
    # Integer-looking object keys have a different enumeration order in JS.
    return _commit([[key, sorted(inventory[key].items())] for key in _SECTIONS])


def supplement_receipt(before, after, *, previous_root=None, root=None):
    """Recompute the exact directed change set. Only full exports supply trusted roots."""
    _check_inventory(before)
    _check_inventory(after)
    changes = {}
    for section in _SECTIONS:
        old, new = before[section], after[section]
        changes[section] = dict(added=sorted(new.keys() - old.keys()),
                                removed=sorted(old.keys() - new.keys()),
                                changed=sorted(k for k in old.keys() & new.keys() if old[k] != new[k]))
    result = dict(schema=_SUPPLEMENT, previous_sha256=_inventory_commit(before),
                  current_sha256=_inventory_commit(after), changes=changes)
    if previous_root is not None or root is not None:
        _require(type(previous_root) is str and type(root) is str and previous_root != root
                 and _HEX.fullmatch(previous_root) and _HEX.fullmatch(root))
        result.update(previous_root=previous_root, root=root)
    result["sha256"] = _commit(result)
    return result


def verify_supplement(receipt, before, after, *, previous_root=None, root=None):
    """A digest in the receipt is never accepted as an independent trust anchor."""
    try:
        expected = supplement_receipt(before, after, previous_root=previous_root, root=root)
        return type(receipt) is dict and receipt == expected and canonical(receipt) == canonical(expected)
    except _INVALID:
        return False


def _inventory(manifest, records, files):
    inventory = {section: {} for section in _SECTIONS}

    def put(section, key, value):
        _require(key not in inventory[section])
        inventory[section][key] = _commit(value)

    def gaps(origin, values):
        _require(type(values) is list)
        counts = {}
        for item in values:
            key = _commit([origin, item])
            counts[key] = counts.get(key, 0) + 1
            put("gaps", f"gap-{key}-{counts[key]}", item)

    gaps("solver", manifest["solver_gaps"])
    omitted = manifest["omitted_proof_count"]
    _require(type(omitted) is int and omitted >= 0)
    if omitted:
        put("gaps", "answer-omissions", omitted)
    for slide_number, slide in enumerate(manifest["deck"], 1):
        prefix = f"deck-{slide_number}"
        if "clock" in slide:
            clock = slide["clock"]
            receipt = clock["receipt"]
            if receipt is None:
                put("gaps", prefix + "-clock", clock)
            else:
                _require(receipt["operation"] == "seconds_between")
                elapsed = _time_delta(receipt["operation"], [item["value"] for item in receipt["inputs"]])
                _check_result(elapsed, receipt["precision"], receipt["result"])
                put("calculations", prefix + "-clock", clock)
        for panel_number, panel in enumerate(slide["panels"], 1):
            if panel.get("fallback"):
                put("gaps", f"{prefix}-panel-{panel_number}", panel["fallback"])
    for entry in manifest["files"]:
        path = entry["path"]
        if path.startswith("originals/"):
            key = entry["document_id"]
            put("exhibits", key, [entry, manifest["source_roles"].get(key)])
        if path.startswith("proofs/"):
            saved = _read(files[path])
            _require(re.fullmatch(r"proofs/[0-9]+\.json", path))
            prefix = "answer-" + PurePosixPath(path).stem
            for row in saved["receipts"]:
                put("calculations", prefix + "-" + row["receipt_id"], row)
            gaps(prefix, saved["gaps"])
    for chapter in manifest["chapters"]:
        put("chapters", chapter["chapter_id"], chapter)
    for record in records:
        if record["kind"] == "label_gap":
            put("gaps", record["id"], record)
        elif record["kind"] in {"calculation", "unsat", "interest", "trace", "calibration", "affine"}:
            put("calculations", record["id"], record)
    _check_inventory(inventory)
    return inventory


def _comparison_input(source, root, *, check_verifier=True):
    if isinstance(source, (str, Path)) and Path(source).is_dir():
        # Freeze the bytes used by verification and inventory extraction together.
        entries = _folder_members(Path(source))
        _require(sum(_size(member) for member in entries.values()) <= _MAX_BYTES)
        files = {key: _bytes(member) for key, member in entries.items()}
    else:
        files = _zip_files(source)
    proof = _verify_members(files, root, False, check_verifier=check_verifier)
    _require("seed" in proof and "paths" not in proof)
    manifest = _read(files[MANIFEST_MEMBER])
    matter, scope = manifest["matter_id"], manifest["scope"]
    _require(type(matter) is str and matter and scope in {"all", "cited"})
    return (matter, scope), _inventory(manifest, proof["records"], files)


def compare_binders(previous, current, *, previous_root, root):
    """Independently verify two full ZIPs or folders before comparing their saved work."""
    try:
        _require(previous_root != root)
        older, before = _comparison_input(previous, previous_root, check_verifier=False)
        later, after = _comparison_input(current, root, check_verifier=True)
        _require(older == later)
        return supplement_receipt(before, after, previous_root=previous_root, root=root)
    except _INVALID as exc:
        raise ValueError("The two private binders could not be compared.") from exc


def _compare_cli(args):
    _require(args.diff and args.previous and args.previous_root)
    _require(not (args.select or args.output or args.selective))
    for source in (args.previous, args.source):
        _require(not source.is_dir() or not args.diff.resolve().is_relative_to(source.resolve()))
    receipt = compare_binders(args.previous, args.source, previous_root=args.previous_root, root=args.root)
    expected = canonical(receipt)
    path = args.diff
    if path.exists():
        _require(not path.is_symlink() and path.is_file() and path.stat().st_size == len(expected)
                 and path.read_bytes() == expected)
    else:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            _require(stream.write(expected) == len(expected))
    print("Supplement verified against both independently supplied roots.")
    for key, changes in receipt["changes"].items():
        print(key, " ".join(f"{kind}={len(values)}" for kind, values in changes.items()))
    print("Receipt SHA-256", receipt["sha256"])
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="unopened ZIP or extracted folder")
    parser.add_argument("--selective", action="store_true", help="reject full binders and require a selective opening")
    parser.add_argument("--root", required=True, help="independently retained SHA-256 Merkle root")
    parser.add_argument("--select", action="append",
                        help="open this record and its supporting originals under the retained private binder root")
    parser.add_argument("--output", type=Path, help="new selective ZIP outside the folder")
    parser.add_argument("--previous", type=Path, help="earlier private binder ZIP or folder")
    parser.add_argument("--previous-root", help="independently retained Merkle root of the earlier binder")
    parser.add_argument("--diff", type=Path, help="write a new canonical comparison receipt or verify an existing one")
    args = parser.parse_args()
    try:
        if any(v is not None for v in (args.previous, args.previous_root, args.diff)):
            return _compare_cli(args)
        folder = args.source.is_dir()
        files = _folder_members(args.source) if folder else _zip_files(args.source)
        proof = _verify_members(files, args.root, args.selective)
        _require(bool(args.select) == bool(args.output))
        if args.select:
            _require("seed" in proof)
            _require(not folder or not args.output.resolve().is_relative_to(args.source.resolve()))

            def read(name):
                return _bytes(files[name])

            body = disclosure_zip(proof, args.select, read)
            verify_zip(body, expected_root=args.root, selective=True)
            with args.output.open("xb") as stream:
                stream.write(body)
            print("Selective ZIP verified against the retained private binder root.")
        label = "Selective opening" if "paths" in proof else "Private binder"
        print(f"{label} verified. Review all interpretations independently.")
        return 0
    except _INVALID:
        print("Rejected. Check the trusted root, proofs, original bytes and selection.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
