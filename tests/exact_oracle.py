"""Deterministic differential oracle. Generates semantic trees before rendering.

No production parser, tokenizer, wildcard matcher, candidate selection code,
Boolean evaluator or proximity pairing is used on the reference side.
"""

from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import dataclass
from fnmatch import fnmatchcase
import hashlib
import json
import math
from pathlib import Path
import random
import re
from tempfile import TemporaryDirectory
import time
import unicodedata

from case_intelligence.exact_index import ExactIndex
from tests.omega_crucible_case import population, source

WORDS = ("a", "I", "X", "by", "β猫", "42", "red", "iron", "BLUE", "gate", "Elm", "Reed’s",
         "Café", "CAFE\u0301", "İ", "Æsir", "Ⴀ", "हिंदी", "Straße", "가", "가", "βήτα",
         "𐐷", "Zoë", "e\u0301-d’or", "co-op", "U-17", "Ａ", "mail", "11", "case", "Σ", "ς")
PATTERNS = ("?", "*", "??", "r*d", "*e*", "*fé", "S?R*", "?-??", "i*on", "c**?é", "*eed's",
            "*-op", "*-1?", "β?", "x*", "Stra?e", "???s*", "???ße", "x-?ay", "*42", "*a?*")
FIELDS = {
    "kind": ("pdf", "text", "email", "transcript"),
    "role": ("discovery_production", "defense_background", "unclassified"),
    "speaker": ("Elm", "Reed", "Søren"), "collection": ("First", "Second", "Set One"),
    "date": ("2031-04-01", "2031-04-02", "2031-04-03"),
    "from": ("finch@example.test", "east@example.test"),
    "to": ("reed@example.test", "west@example.test"),
}
_BOUNDARY = re.compile(r"[^\W_][\u0300-\u036f\u0900-\u0903\u093a-\u094f\ufe00-\ufe0f]*"
                       r"(?:(?:['’‘-]?[^\W_])[\u0300-\u036f\u0900-\u0903\u093a-\u094f\ufe00-\ufe0f]*)*")


def _normalize(text, exact):
    text = unicodedata.normalize("NFC", text.replace("’", "'").replace("‘", "'"))
    return text if exact else unicodedata.normalize("NFC", text.casefold())


def _tokenize(text, exact):
    return [(_normalize(match[0], exact), len(text[:match.start()].encode()), len(text[:match.end()].encode()))
            for match in _BOUNDARY.finditer(text)]


def corpus(seed: int):
    rng = random.Random(seed)
    rows = population()
    for number in range(24):
        units = []
        for _ in range(rng.randint(1, 4)):
            terms = rng.choices(WORDS, k=rng.randint(2, 14))
            units.append("".join(rng.choice([" ", "...", ",", "—", "·", "\n", "\0", " : ", "🐚"])
                                 + word for word in terms))
        fields = {name: rng.choice(values) for name, values in FIELDS.items() if rng.randrange(6)}
        fields["bates"] = f"JG{number:04d}"
        fields["to"] = rng.sample(FIELDS["to"], k=rng.randrange(1, 3))
        key = f"synthetic-{number:02d}"
        rows[key] = source(key, *units, **fields)
    return rows


def _phrase(rng):
    return tuple(rng.choice(PATTERNS if rng.random() < 0.22 else WORDS)
                 for _ in range(rng.choice((1, 1, 1, 2, 3))))


def _node(rng, depth=0):
    draw = rng.random()
    if depth < 3 and draw < 0.45:
        op = rng.choice(("AND", "OR", "NOT"))
        return (op, _node(rng, depth + 1)) if op == "NOT" else (op, _node(rng, depth + 1), _node(rng, depth + 1))
    if draw < 0.61:
        return (rng.choice(("NEAR", "ONEAR", "BEFORE")), rng.choice((0, 1, 2, 3, 7, 100)), _phrase(rng), _phrase(rng))
    if draw < 0.82:
        name = rng.choice((*FIELDS, "bates"))
        if name == "bates":
            low = rng.randrange(26)
            suffix = "" if rng.randrange(2) else f"..JG{rng.randint(low, 26):04d}"
            return ("field", name, f"JG{low:04d}" + suffix)
        value = rng.choice(FIELDS[name])
        if name != "date" and rng.random() < 0.25:
            value = value[:2] + "*"
        return ("field", name, value)
    return ("words", _phrase(rng))


def _text(words):
    return words[0] if len(words) == 1 else '"' + " ".join(words) + '"'


def render(node):
    op = node[0]
    if op == "words":
        return _text(node[1])
    if op == "field":
        return f'{node[1]}:"{node[2]}"'
    if op == "NOT":
        return f"(NOT {render(node[1])})"
    if op in ("AND", "OR"):
        return f"({render(node[1])} {op} {render(node[2])})"
    return f"{_text(node[2])} {op}/{node[1]} {_text(node[3])}"


def _contains(field, raw, fields, exact):
    options = fields.get(field, [])
    if isinstance(options, str):
        options = [options]
    for entry in options:
        value, pattern = _normalize(entry, exact), _normalize(raw, exact)
        if field == "bates" and ".." in pattern:
            left, right = pattern.split("..")
            if value.startswith(left[:2]) and int(left[2:]) <= int(value[2:]) <= int(right[2:]):
                return True
        elif fnmatchcase(value, pattern):
            return True
    return False


def _locations(unit, pattern, exact):
    keys = [_normalize(word, exact) for word in pattern]
    return [(i, i + len(keys)) for i in range(1 + len(unit) - len(keys))
            if all(fnmatchcase(unit[i + k][0], word) for k, word in enumerate(keys))]


def _matches(node, units, fields, exact, positive=True):
    op = node[0]
    if op == "NOT":
        return _matches(node[1], units, fields, exact, not positive)
    if op in ("AND", "OR"):
        children = [_matches(child, units, fields, exact, positive) for child in node[1:]]
        valid = [spans for spans in children if spans is not None]
        needed = 2 if (op == "AND") == positive else 1
        return set().union(*valid) if len(valid) >= needed else None
    if op == "field":
        return set() if _contains(node[1], node[2], fields, exact) == positive else None
    spans = set()
    for ordinal, unit in enumerate(units, 1):
        if op == "words":
            pairs = _locations(unit, node[1], exact)
        else:
            pairs = []
            for a, b in _locations(unit, node[2], exact):
                for c, d in _locations(unit, node[3], exact):
                    if 0 <= c - b <= node[1] or op == "NEAR" and 0 <= a - d <= node[1]:
                        pairs.append((min(a, c), max(b, d)))
        for first, last in pairs:
            spans.add((ordinal, unit[first][1], unit[last - 1][2]))
    return spans if bool(spans) == positive else None


def _reference(docs, tokenized, node, exact, scope):
    hits, gaps = [], []
    for key in sorted(docs):
        row = docs[key]
        state = "excluded" if scope is not None and key not in scope else row["state"]
        if state != "ready":
            gaps.append({"document_id": key, "reason": state})
            continue
        spans = _matches(node, tokenized[exact, key], row["fields"], exact)
        if spans is not None:
            hits.append({
                "document_id": key, "source_version_id": row["source_version_id"],
                "original_sha256": row["original_sha256"],
                "spans": [{"unit": unit, "start": start, "end": end} for unit, start, end in sorted(spans)],
            })
    return hits, gaps


def _time_deltas(index, docs, count):
    """Time individual durable commits. Check each phase against an independent inventory."""
    rows = dict(docs)
    baseline = index.bindings("sample")
    generation = index.generation("sample")
    results = {}
    for step, action in enumerate(("add", "replace", "remove"), 1):
        elapsed = []
        for number in range(count):
            key = f"delta-{number}"
            if action == "remove":
                del rows[key]
                started = time.perf_counter_ns()
                index.remove("sample", key)
            else:
                marker = "Initialdelta" if action == "add" else "Replaceddelta"
                rows[key] = source(key, f"{marker} issue {number}", version=action,
                                   role="discovery_production", bates=f"TT{number:06d}")
                started = time.perf_counter_ns()
                index.put("sample", rows[key])
            elapsed.append((time.perf_counter_ns() - started) / 1_000_000)
        current = index.bindings("sample")
        if set(current) != set(rows) or any(current[key] != prior for key, prior in baseline.items()):
            raise AssertionError("Incremental publication damaged the original inventory")
        if index.generation("sample") != generation + step * count:
            raise AssertionError("Only the requested delta may advance the projection")
        for term, expected in (("Initialdelta", "add"), ("Replaceddelta", "replace")):
            result = index.search("sample", term, resolve=rows.get, authorize=lambda: True)
            if result["total"] != (count if action == expected else 0):
                raise AssertionError("Stale or missing delta postings")
        audit = index.audit("sample", resolve=rows.get)
        if audit["corrupt"] or audit["orphans"]:
            raise AssertionError(audit)
        elapsed.sort()
        results[action] = dict(n=count, p50=elapsed[math.ceil(count * .50) - 1],
                               p95=elapsed[math.ceil(count * .95) - 1], max=elapsed[-1])
    return results


@dataclass(frozen=True)
class OracleRun:
    count: int = 10_000
    seed: int = 719_031
    dsn: str | None = None
    updates: int = 0

    def run(self):
        started = time.perf_counter()
        rng = random.Random(self.seed)
        docs = corpus(self.seed)
        tokenized = {(flag, key): [_tokenize(unit, flag) for unit in row["units"]]
                     for flag in (False, True) for key, row in docs.items()}
        with ExitStack() as stack:
            root = stack.enter_context(TemporaryDirectory())
            indexes = {"sqlite": stack.enter_context(closing(ExactIndex(Path(root) / "index.sqlite")))}
            if self.dsn:
                import psycopg
                from tests.postgres_schema import fresh_postgres_schema
                dsn = stack.enter_context(fresh_postgres_schema(self.dsn))
                connection = stack.enter_context(psycopg.connect(dsn, autocommit=True))
                indexes["postgres"] = stack.enter_context(closing(ExactIndex(connection=connection)))
            for index in indexes.values():
                index.put_many("other", docs.values())
                index.put_many("sample", reversed(list(docs.values())))
            checked, coverage = set(), Counter()
            digest = hashlib.sha256()
            while len(checked) < self.count:
                node = _node(rng)
                term = render(node)
                if term in checked:
                    continue
                checked.add(term)
                exact = bool(rng.randrange(2))
                scope = None if rng.randrange(4) else {key for key in docs if rng.randrange(3)}
                hits, gaps = _reference(docs, tokenized, node, exact, scope)
                expectation = [hits, gaps]
                digest.update(json.dumps([term, exact, expectation], sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":")).encode())
                coverage[node[0]] += 1
                coverage["case_sensitive"] += exact
                coverage["scoped"] += scope is not None
                coverage["wildcard"] += "*" in term or "?" in term
                coverage["matches"] += len(hits)
                coverage["spans"] += sum(len(hit["spans"]) for hit in hits)
                for engine, index in indexes.items():
                    page = index.search("sample", term, resolve=docs.get, authorize=lambda: True,
                                        allowed=scope, case_sensitive=exact)
                    if ([page["hits"], page["gaps"]] != expectation or page["total"] != len(hits)
                            or page["next"] is not None or page["population"] != len(docs)
                            or page["eligible"] != len(docs) - len(gaps)):
                        raise AssertionError((engine, len(checked), term, exact, expectation, page))
            timings = {}
            for engine, index in indexes.items():
                audit = index.audit("sample", resolve=docs.get)
                if audit["corrupt"] or audit["orphans"]:
                    raise AssertionError(audit)
                if self.updates:
                    timings[engine] = _time_deltas(index, docs, self.updates)
        return {"queries": len(checked), "seed": self.seed, "corpus_documents": len(docs),
                "engines": list(indexes), "mismatches": 0, "reference_sha256": digest.hexdigest(),
                "update_ms": timings,
                "coverage": dict(coverage), "seconds": round(time.perf_counter() - started, 3)}
