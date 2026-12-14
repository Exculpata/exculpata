"""Stream member occurrences, rejecting unsafe names and excessive expansion.

No member path is ever used to open a file. Embedded message payloads retain
their actual line endings and folded headers rather than a re-serialization.
"""
from __future__ import annotations

import base64
import bz2
from dataclasses import dataclass
from email import policy
from email.parser import BytesHeaderParser
import hashlib
import io
from pathlib import Path
import quopri
import re
import stat
import struct
import tarfile
import tempfile
from zipfile import BadZipFile, ZipFile
import zlib

from .archive_parts import office_parts, safe_name, validate_zip, zip_bytes, zip_issue
from .discovery_formats import ARCHIVE_MEDIA_TYPES
from .document_forensics import email_hops
from .source_admission import scan_verified_upload

MAX_CHILDREN = 256
MAX_EXPANDED = 50 * 1024**2
MAX_DEPTH = 6
MAX_MEMBER = 25 * 1024**2
_MAX_ENTRIES = 2048
_MAX_HEADERS = 64 * 1024
_CONTAINER = (".eml", *ARCHIVE_MEDIA_TYPES)
_TRAPS = (ValueError, TypeError, IndexError, KeyError, OSError, RuntimeError, OverflowError, BadZipFile,
          tarfile.TarError, zlib.error, struct.error, RecursionError, NotImplementedError)


def scanned(raw: bytes, digest: str, scanner) -> bool:
    if scanner is None or not raw:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="exculpata-scan-") as temp:
            path = Path(temp) / "payload"
            path.write_bytes(raw)
            result = scan_verified_upload(path, expected_digest=digest, maximum_bytes=len(raw), scan=scanner.scan)
            return result.state == "clean"
    except (OSError, ValueError, RuntimeError, AttributeError):
        return False


def _office(raw: bytes, suffix: str) -> bool:
    with office_parts(raw) as package:
        target = {".xlsx": "xl/workbook.xml", ".docx": "word/document.xml",
                  ".pptx": "ppt/presentation.xml"}[suffix]
        return target in package.members and "[Content_Types].xml" in package.members


def _signature(suffix: str, raw: bytes) -> bool:
    if not raw:
        return False
    if suffix in (".txt", ".tsv", ".csv"):
        if b"\x00" in raw or raw.startswith((b"%PDF-", b"PK\x03\x04")):
            return False
        raw.decode("utf-8-sig", errors="strict")
        return True
    if suffix in (".xlsx", ".docx", ".pptx"):
        return _office(raw, suffix)
    if suffix in (".xml", ".html"):
        head = raw[:1024].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        return (head.startswith(b"<") if suffix == ".xml"
                else head.startswith((b"<html", b"<!doctype html", b"<table")))
    if suffix == ".sqlite":
        return raw.startswith(b"SQLite format 3\x00")
    if suffix == ".tar":
        return len(raw) >= 512 and raw[257:262] == b"ustar"
    if suffix == ".mbox":
        return raw.startswith(b"From ")
    if suffix in (".gz", ".bz2"):
        return raw.startswith(b"\x1f\x8b\x08" if suffix == ".gz" else b"BZh")
    if suffix == ".eml":
        return re.match(rb"[!-9;-~]+:", raw) is not None
    if suffix in (".wav", ".mp4", ".mov", ".m4a"):
        return ((raw[:4] == b"RIFF" and raw[8:12] == b"WAVE") if suffix == ".wav"
                else raw[4:8] in (b"ftyp", b"moov", b"mdat"))
    prefixes = {
        ".pdf": (b"%PDF-",), ".zip": (b"PK\x03\x04", b"PK\x05\x06"),
        ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
        ".tif": (b"II*\x00", b"MM\x00*"), ".tiff": (b"II*\x00", b"MM\x00*"),
        ".webm": (b"\x1aE\xdf\xa3",), ".mkv": (b"\x1aE\xdf\xa3",),
        ".mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
        ".opus": (b"OggS",), ".ogg": (b"OggS",),
    }
    return raw.startswith(prefixes.get(suffix, ()))


@dataclass
class Member:
    name: str
    size: int
    read: object
    issue: str = ""


def _zip(raw):
    validate_zip(raw)
    with ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            if item.is_dir() and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFDIR):
                continue

            def read_member(item=item):
                return zip_bytes(archive, item, raw)
            yield Member(item.orig_filename, item.file_size, read_member, zip_issue(item))


def _tar(raw):
    # Read only plain ustar entries. Never follow links, GNU sparse maps or PAX lengths.
    if len(raw) % 512 or not _signature(".tar", raw):
        raise ValueError("Incomplete tar framing")
    offset, members = 0, []
    for _ in range(_MAX_ENTRIES):
        header = raw[offset:offset + 512]
        if header == bytes(512):
            if offset + 1024 > len(raw) or any(memoryview(raw)[offset:]):
                raise ValueError("Missing tar terminator or unexpected trailing data")
            yield from members
            return
        if header[257:262] != b"ustar":
            raise ValueError("Unsupported tar header")
        info = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        start, end = offset + 512, offset + 512 + info.size
        if info.size < 0 or end > len(raw):
            raise ValueError("Invalid tar size")
        offset = (end + 511) // 512 * 512
        if not info.isdir():
            issue = "" if info.type in (tarfile.REGTYPE, tarfile.AREGTYPE) else "non_regular"
            members.append(Member(info.name, info.size, lambda a=start, b=end: raw[a:b], issue))
        elif info.size or not safe_name(info.name.rstrip("/")):
            raise ValueError("Invalid tar directory")
    raise ValueError("Tar directory limit")


class _ExpansionLimit(ValueError):
    pass


def _inflate(kind, raw, remaining):
    """Decode a single gzip or bzip2 stream with a hard output boundary, including tar framing."""
    maximum = min(remaining, len(raw) * 100)
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if kind == ".gz" else bz2.BZ2Decompressor()
    data = decoder.decompress(raw, maximum + 1)
    if len(data) > maximum:
        raise _ExpansionLimit("Compressed tar expansion budget")
    if not decoder.eof or decoder.unused_data:
        raise ValueError("Incomplete or concatenated compressed tar")
    return data


_ENVELOPE = re.compile(
    rb"From [^ \t\r\n]{1,320} (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) "
    rb"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) {1,2}(?:[0-2]?[0-9]|3[01]) "
    rb"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?: [A-Za-z0-9+-]{1,8})? [0-9]{4}\r?\n"
)


def _mailbox(raw):
    """Bind messages to byte ranges following strict envelope lines. Preserve escaped From lines."""
    ranges, start = [], None
    for boundary in re.finditer(rb"(?m)^From ", raw):
        envelope = _ENVELOPE.match(raw, boundary.start())
        if envelope is None or len(ranges) >= _MAX_ENTRIES:
            raise ValueError("Ambiguous mailbox separator")
        if start is not None:
            ranges.append((start, boundary.start()))
        start = envelope.end()
    if start is None or not raw.startswith(b"From "):
        raise ValueError("Missing mailbox separator")
    ranges.append((start, len(raw)))
    if len(ranges) > _MAX_ENTRIES:
        raise ValueError("Mailbox directory budget exceeded")
    for ordinal, (start, end) in enumerate(ranges, 1):
        head = raw[start:min(start + _MAX_HEADERS, end)]
        delimiter = re.search(rb"\r?\n\r?\n", head)
        if not delimiter or re.search(rb"(?im)^Content-Length:", head[:delimiter.start()]):
            raise ValueError("Unsupported or incomplete mailbox framing")
        yield Member(f"message-{ordinal:06d}.eml", end-start, lambda a=start, b=end: raw[a:b])


def _members(kind, raw):
    if kind == ".zip":
        return _zip(raw)
    if kind == ".mbox":
        return _mailbox(raw)
    return _tar(raw)


def _attachment(name: str, body: memoryview, encoding: str) -> Member:
    """Charge decoded size to the shared inventory before copying or decoding."""
    if encoding == "base64":
        text = body.tobytes().translate(None, b" \t\r\n")
        if len(text) % 4 or text.endswith(b"==="):
            raise ValueError("Invalid base64 length")
        size = len(text) // 4 * 3 - text.endswith(b"=") - text.endswith(b"==")
        return Member(name, size, lambda: base64.b64decode(text, validate=True))
    if encoding == "quoted-printable":
        text = body.tobytes()
        if re.search(rb"=(?![0-9a-fA-F]{2}|\r?\n)", text):
            raise ValueError("Incomplete quoted-printable escape")
        size = len(text) - 2 * text.count(b"=") - text.count(b"=\r\n")
        return Member(name, size, lambda: quopri.decodestring(text))
    if encoding in ("", "binary", "7bit", "8bit"):
        return Member(name, len(body), body.tobytes)
    raise ValueError("Invalid transfer encoding")


def _parts(raw, findings, gaps, *, root, depth=0, budget=None):
    if budget is None:
        budget = [_MAX_ENTRIES]
    budget[0] -= 1
    if budget[0] < 0 or depth > 16:
        raise ValueError("MIME nesting budget")
    split = re.search(rb"\r?\n\r?\n", raw[:_MAX_HEADERS])
    if not split:
        raise ValueError("Malformed message")
    part = BytesHeaderParser(policy=policy.default).parsebytes(bytes(raw[:split.end()]))
    if part.defects:
        raise ValueError("Malformed email")
    for field in ("Content-Type", "Content-Transfer-Encoding", "Content-Disposition"):
        values = part.get_all(field, [])
        if len(values) > 1 or any(value.defects for value in values):
            raise ValueError("Ambiguous MIME headers")
    if root:
        email_hops(part, findings, gaps)
    body = memoryview(raw)[split.end():]
    media = part.get_content_type()
    name = part.get_filename()
    encoding = str(part.get("Content-Transfer-Encoding", "")).casefold().strip()
    if not root and (name or part.get_content_disposition() == "attachment" or
                     (not media.startswith("multipart/") and media not in ("text/plain", "text/html"))):
        if not name and media == "message/rfc822":
            name = Path("encapsulated").with_suffix(".eml").name
        if not name:
            yield Member("unnamed", len(body), None, "unnamed")
            return
        try:
            member = _attachment(name, body, encoding)
        except ValueError:
            yield Member(name, len(body), None, "encoding_error")
            return
        yield member
    elif media.startswith("multipart/"):
        boundary = (part.get_boundary() or "").encode("ascii")
        if not 0 < len(boundary) <= 70 or encoding not in ("", "binary", "7bit", "8bit"):
            raise ValueError("Invalid multipart")
        delimiter = re.compile(rb"(?m)^--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r?\n|$)")
        start = None
        for match in delimiter.finditer(body):
            if start is not None:
                end = match.start()
                end -= 2 if body[end-2:end] == b"\r\n" else 1
                yield from _parts(body[start:end], findings, gaps, root=False, depth=depth + 1, budget=budget)
            if match.group(1):
                return
            start = match.end()
        raise ValueError("Incomplete multipart")


def inventory(suffix, raw, report, *, scanner, scan_required, max_depth, max_expanded_bytes,
              max_children, selected=None):
    """Enforce the same count and byte budget across the entire occurrence tree."""
    rows, gaps = report["children"], report["gaps"]
    remaining = max_expanded_bytes

    def refuse(row, reason):
        row.update(status="withheld", reason=reason)
        gaps.append(f"{row['occurrence']}: {reason}")

    def walk(kind, payload, parent):
        nonlocal remaining
        if kind in (".gz", ".bz2"):
            try:
                payload = _inflate(kind, payload, remaining)
                remaining -= len(payload)
            except _ExpansionLimit:
                remaining = 0
                refuse(parent, "expanded_bytes")
                return
            except _TRAPS:
                remaining = 0
                refuse(parent, "malformed_container")
                return
        members = (_parts(payload, parent["findings"], gaps, root=True) if kind == ".eml"
                   else _members(kind, payload))
        try:
            for ordinal, member in enumerate(members, 1):
                if len(rows) >= max_children:
                    gaps.append(f"{parent['occurrence']}: child_limit at member {ordinal}")
                    return
                name = member.name
                occurrence = hashlib.sha256(f"{parent['occurrence']}:{ordinal}".encode()).hexdigest()
                row = dict(name=name[:2048], occurrence=occurrence, parent_occurrence=parent["occurrence"],
                           parent_sha256=parent["sha256"], ordinal=ordinal, path=[*parent.get("path", []), name[:2048]],
                           size=member.size, findings=[])
                rows.append(row)
                if not safe_name(name):
                    refuse(row, "unsafe_path")
                    continue
                child_type = Path(name).suffix.casefold()
                if member.issue:
                    refuse(row, member.issue)
                    continue
                if member.size > remaining or member.size > MAX_MEMBER:
                    refuse(row, "expanded_bytes")
                    continue
                remaining -= member.size
                try:
                    data = member.read()
                    if len(data) != member.size:
                        raise ValueError("Incomplete member")
                    digest = hashlib.sha256(data).hexdigest()
                    if scan_required and not scanned(data, digest, scanner):
                        refuse(row, "scan_unverified")
                        continue
                    if not _signature(child_type, data):
                        refuse(row, "type_mismatch")
                        continue
                except _TRAPS:
                    refuse(row, "unreadable")
                    continue
                row.update(sha256=digest, status="admitted")
                if child_type in _CONTAINER:
                    if len(row["path"]) >= max_depth:
                        refuse(row, "depth_limit")
                    else:
                        walk(child_type, data, row)
                if selected is not None and selected["occurrence"] == occurrence and row["status"] == "admitted":
                    selected.update(row=row, data=data)
        except _TRAPS:
            refuse(parent, "malformed_container")
        finally:
            members.close()
    walk(suffix, raw, report)


ARCHIVE_MINIMUM = {".zip": 22, ".tar": 1024, ".gz": 18, ".bz2": 14, ".mbox": 32}
ARCHIVE_NOTICE = "Archive saved without searchable text. Inspect its members and select individual sources for review."


def validate_archive(raw: bytes, suffix: str):
    """Validate inventory framing before retaining a container. Do not open its members."""
    if not _signature(suffix, raw) or len(raw) < ARCHIVE_MINIMUM[suffix]:
        raise ValueError("Archive signature or length invalid")
    try:
        if suffix in (".gz", ".bz2"):
            raw = _inflate(suffix, raw, MAX_EXPANDED)
        for entry in _members(suffix, raw):
            if entry.size < 0:
                raise ValueError("Invalid size")
    except _TRAPS as exc:
        raise ValueError("Malformed or oversized archive directory") from exc
