"""Version-bound positional lists and byte confirmation for exact search."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from struct import Struct
from typing import Mapping
import zlib

from .exact_candidates import UNIVERSE
from .exact_search import ParsedQuery, matching_spans
from .exact_terms import ASCII_WORDS, FIELDS, bates_number, canonical, word_ranges

_POSTING_VERSION = "exculpata-positions-v3"
_DIGEST = re.compile("[0-9a-f]{64}")
MAX_POSTING_BYTES = 64 * 1024 * 1024
STATES = {"ready", "pending", "unextracted", "unsearchable", "excluded", "incomplete", "unreadable"}


def encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def identifier(value: str) -> str:
    if type(value) is not str or not value or "\0" in value or len(value.encode()) > 512:
        raise ValueError("Invalid exact-search key")
    return value


def _fields(fields) -> dict[str, tuple[str, ...]]:
    if not isinstance(fields, Mapping) or not set(fields) <= FIELDS:
        raise ValueError("Invalid exact-search metadata")
    result = {}
    for name, values in fields.items():
        if isinstance(values, str):
            values = (values,)
        if not isinstance(values, (list, tuple)) or any(
                type(value) is not str or "\x00" in value for value in values):
            raise ValueError("Invalid exact-search field")
        result[name] = tuple(sorted(set(values)))
    return result


@dataclass(frozen=True, slots=True)
class Source:
    key: str
    version: str
    digest: str
    address: str
    state: str
    units: tuple[str, ...]
    fields: dict[str, tuple[str, ...]]

    @classmethod
    def read(cls, matter: str, row: Mapping) -> Source:
        """Bind both original identity and the *current* authorized extraction."""
        key = identifier(row["document_id"])
        version = identifier(row["source_version_id"])
        digest = row["original_sha256"]
        state = row["state"]
        if state not in STATES or not isinstance(digest, str) or (state == "ready" and not _DIGEST.fullmatch(digest)):
            raise ValueError("Missing exact-search source binding")
        raw = row.get("units", ())
        if not isinstance(raw, (list, tuple)) or any(type(unit) is not str for unit in raw):
            raise ValueError("Invalid extracted units")
        units = tuple(raw) if state == "ready" else ()
        fields = _fields(row.get("fields", {})) if state == "ready" else {}
        # Non-ready or excluded sources contribute an identity and reason only.
        identity = [_POSTING_VERSION, matter, key, version, digest, state, fields, row.get("layout", "")]
        receipt = hashlib.sha256(encode(identity))
        for unit in units:
            payload = unit.encode()
            receipt.update(len(payload).to_bytes(8, "big"))
            receipt.update(payload)
        return cls(key, version, digest, receipt.hexdigest(), state, units, fields)


def field_rows(fields: Mapping):
    """Fixed-width numeric suffixes retain arbitrary leading zeros for exact values."""
    for name, values in fields.items():
        for value in sorted(set(map(canonical, values))):
            prefix = ordinal = ""
            if name == "bates" and "–" in value:
                # A document range cannot be represented by one suffix.
                # Keep it eligible for inclusive verification in either DB.
                ordinal = "interval"
            elif name == "bates":
                try:
                    prefix, number = bates_number(value)
                except ValueError:
                    pass
                else:
                    ordinal = str(number).zfill(64)
            yield name, value, prefix, ordinal


def _positions(unit: str):
    ascii_only = unit.isascii()
    byte = previous = 0
    for start, end in word_ranges(unit):
        original = unit[start:end]
        if ascii_only:
            yield original, start, end
        else:
            byte += len(unit[previous:start].encode())
            boundary = byte + len(original.encode())
            yield canonical(original, True), byte, boundary
            byte, previous = boundary, end


_COUNT = Struct("!I")
_INTERVAL = Struct("!II")


def _frames(raw: bytes):
    """Each unit is a count followed by big-endian UTF-8 start/end pairs."""
    offset = 0
    view = memoryview(raw)
    while offset < len(view):
        if len(view) - offset < _COUNT.size:
            raise ValueError("Truncated unit header")
        count, = _COUNT.unpack_from(view, offset)
        offset += _COUNT.size
        stop = offset + count * _INTERVAL.size
        if stop > len(view):
            raise ValueError("Truncated token locations")
        yield view[offset:stop]
        offset = stop


def _tokens(unit, text, sensitive):
    # Verify every original boundary, including locations outside the query.
    for (word, left, right), span in zip(_positions(text), _INTERVAL.iter_unpack(unit), strict=True):
        if span != (left, right):
            raise ValueError("Stale exact-search locations")
        yield canonical(word, sensitive)


@dataclass(frozen=True, slots=True)
class Posting:
    state: str
    body: str
    data: bytes
    seal: str

    @classmethod
    def build(cls, source: Source) -> Posting:
        raw = bytearray()
        parts: list[str] = [UNIVERSE]
        searchable = False
        pack_interval = _INTERVAL.pack
        for text in source.units:
            header = len(raw)
            if header + _COUNT.size > MAX_POSTING_BYTES:
                raise ValueError("Source exceeds the positional storage budget")
            raw.extend(_COUNT.pack(0))
            parts.append("\n ")
            count = 0
            if text.isascii():
                lowered = text.lower()
                for match in ASCII_WORDS.finditer(lowered):
                    start, end = match.span()
                    if len(raw) + _INTERVAL.size > MAX_POSTING_BYTES or end >= 2 ** 32:
                        raise ValueError("Source exceeds the positional storage budget")
                    raw.extend(pack_interval(start, end))
                    parts.append(match.group(0))
                    parts.append(" ")
                    count += 1
            else:
                for word, start, end in _positions(text):
                    if len(raw) + _INTERVAL.size > MAX_POSTING_BYTES or end >= 2 ** 32:
                        raise ValueError("Source exceeds the positional storage budget")
                    raw.extend(pack_interval(start, end))
                    parts.append(canonical(word))
                    parts.append(" ")
                    count += 1
            _COUNT.pack_into(raw, header, count)
            searchable |= bool(count)
        state = source.state
        if state == "ready" and not searchable:
            state = "unsearchable" if source.units else "unextracted"
        body = "".join(parts)
        data = zlib.compress(raw, level=1)
        return cls(state, body, data, cls.checksum(source.address, state, body, data))

    @staticmethod
    def checksum(address: str, state: str, body: str, data: bytes) -> str:
        digest = hashlib.sha256(encode([address, state, body]))
        digest.update(data)
        return digest.hexdigest()

    def unpack(self, address: str):
        if self.checksum(address, self.state, self.body, self.data) != self.seal:
            raise ValueError("Damaged exact-search projection")
        decoder = zlib.decompressobj()
        raw = decoder.decompress(self.data, MAX_POSTING_BYTES + 1)
        if not decoder.eof or decoder.unused_data or len(raw) > MAX_POSTING_BYTES:
            raise ValueError("Invalid exact-search projection frame")
        return _frames(raw)

    def verify(self, source: Source, plan: ParsedQuery, *, include_spans=True):
        """Reject a bad posting before using it to include *or exclude* a hit.

        The authority already supplied a digest-matching byte stream. Recreate
        the token boundaries, including punctuation between phrase endpoints.
        A posting cannot attest to bytes on its own.
        """
        positions = self.unpack(source.address)
        if self.state != "ready":
            raise ValueError("Stale exact-search projection")
        nodes = plan.positionals()
        occurrences = {}
        for number, (text, unit) in enumerate(zip(source.units, positions, strict=True), 1):
            tokens = tuple(_tokens(unit, text, plan.case_sensitive))
            for node in nodes:
                if not include_spans and node in occurrences:
                    continue
                for start, end in matching_spans(tokens, node, all_pairs=include_spans):
                    bucket = occurrences.setdefault(node, [])
                    if not include_spans:
                        break
                    left, _ = _INTERVAL.unpack_from(unit, start * _INTERVAL.size)
                    _, right = _INTERVAL.unpack_from(unit, (end - 1) * _INTERVAL.size)
                    bucket.append((number, left, right))
        proof = plan.proof(occurrences, source.fields, all_branches=True)
        if proof is None:
            return None
        ranges = sorted({span for node in proof for span in occurrences[node]})
        return proof, [{"unit": unit, "start": start, "end": end} for unit, start, end in ranges]
