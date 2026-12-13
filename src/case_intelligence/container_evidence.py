"""Stream member occurrences, rejecting unsafe names and excessive expansion.

No member path is ever used to open a file. Embedded message payloads retain
their actual line endings and folded headers rather than a re-serialization.
"""
from __future__ import annotations

import base64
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
import unicodedata
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from .document_forensics import email_hops
from .source_admission import scan_verified_upload

MAX_CHILDREN = 256
MAX_EXPANDED = 50 * 1024**2
MAX_DEPTH = 6
MAX_MEMBER = 25 * 1024**2
_MAX_RATIO = 100
_MAX_ENTRIES = 2048
_MAX_HEADERS = 64 * 1024
_CONTAINER = (".eml", ".zip", ".tar")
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


def _safe(name: str) -> bool:
    parts = name.split("/")
    return bool(len(name.encode("utf-8")) <= 2048 and "\\" not in name and ":" not in name
                and not any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in name)
                and all(part not in ("", ".", "..") and part.rstrip(" .") == part
                        and len(part.encode("utf-8")) <= 240
                        and not re.fullmatch(r"(?i)(?:con|aux|prn|nul|com\d|lpt\d)(?:\..*)?", part)
                        for part in parts))


def _validate_zip(raw: bytes) -> None:
    """Bound central-directory parsing before ZipFile allocates any ZIP records."""
    end = raw.rfind(b"PK\x05\x06", max(0, len(raw) - 65557))
    if end < 0 or end + 22 > len(raw):
        raise ValueError("Missing ZIP directory")
    disk, start, here, total, size, offset, comment = struct.unpack_from("<4H2IH", raw, end + 4)
    if (disk or start or here != total or total > _MAX_ENTRIES or size > 2 * 1024**2
            or offset + size != end or end + 22 + comment != len(raw)
            or (end >= 20 and raw[end-20:end-16] == b"PK\x06\x07")):
        raise ValueError("ZIP directory cannot be bounded")
    for _ in range(total):
        if raw[offset:offset+4] != b"PK\x01\x02":
            raise ValueError("Bad directory entry")
        fields = struct.unpack_from("<3H", raw, offset + 28)
        offset += 46 + sum(fields)
    if offset != end:
        raise ValueError("Directory and count disagree")


def _zip_issue(info):
    mode = stat.S_IFMT(info.external_attr >> 16)
    if mode not in (0, stat.S_IFREG):
        return "non_regular"
    if info.flag_bits & 1:
        return "encrypted"
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        return "unsupported_compression"
    if info.file_size > max(1, info.compress_size) * _MAX_RATIO:
        return "expansion_ratio"
    return ""


def _office(raw: bytes, suffix: str) -> bool:
    _validate_zip(raw)
    with ZipFile(io.BytesIO(raw)) as archive:
        target = "xl/workbook.xml" if suffix == ".xlsx" else "word/document.xml"
        members = archive.infolist()
        names = {item.orig_filename for item in members}
        return (target in names and "[Content_Types].xml" in names
                and len(members) == len(names) and sum(i.file_size for i in members) <= MAX_EXPANDED
                and all(_safe(i.orig_filename.rstrip("/")) and (i.is_dir() or not _zip_issue(i))
                        for i in members))


def _signature(suffix: str, raw: bytes) -> bool:
    if not raw:
        return False
    if suffix in (".txt", ".tsv", ".csv"):
        if b"\x00" in raw or raw.startswith((b"%PDF-", b"PK\x03\x04")):
            return False
        raw.decode("utf-8-sig", errors="strict")
        return True
    if suffix in (".xlsx", ".docx"):
        return _office(raw, suffix)
    if suffix == ".tar":
        return len(raw) >= 512 and raw[257:262] == b"ustar"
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


def _zip_bytes(archive, item, raw):
    # ZipExtFile stops at the declared length. A matching prefix CRC alone
    # cannot establish that all the compressed bytes describe that prefix.
    with archive.open(item):
        flags, method, _, _, crc, size, length, name, extra = struct.unpack_from(
            "<4H3I2H", raw, item.header_offset + 6
        )
        if (flags != item.flag_bits or method != item.compress_type
                or not flags & 8 and (crc, size, length) != (item.CRC, item.compress_size, item.file_size)):
            raise ValueError("Inconsistent ZIP member headers")
        start = item.header_offset + 30 + name + extra
        payload = memoryview(raw)[start:start + item.compress_size]
        if len(payload) != item.compress_size:
            raise ValueError("Incomplete ZIP member")
        if method == ZIP_STORED and item.compress_size == item.file_size:
            data = payload.tobytes()
        elif method == ZIP_DEFLATED:
            stream = zlib.decompressobj(-zlib.MAX_WBITS)
            data = stream.decompress(payload, item.file_size + 1)
            if not stream.eof or stream.unused_data or stream.unconsumed_tail:
                raise ValueError("Inconsistent ZIP stream")
        else:
            raise ValueError("Invalid ZIP member")
        if len(data) != item.file_size or zlib.crc32(data) != item.CRC:
            raise ValueError("ZIP member verification failed")
        return data


def _zip(raw):
    _validate_zip(raw)
    with ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            if item.is_dir() and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFDIR):
                continue

            def read_member(item=item):
                return _zip_bytes(archive, item, raw)
            yield Member(item.orig_filename, item.file_size, read_member, _zip_issue(item))


def _tar(raw):
    # Read only plain ustar entries. Never follow links, GNU sparse maps or PAX lengths.
    offset = 0
    for _ in range(_MAX_ENTRIES):
        header = raw[offset:offset + 512]
        if header == bytes(512):
            if any(raw[offset:]):
                raise ValueError("Unexpected data after tar end")
            return
        info = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        start, end = offset + 512, offset + 512 + info.size
        if info.size < 0 or end > len(raw):
            raise ValueError("Invalid tar size")
        offset = (end + 511) // 512 * 512
        if not info.isdir():
            issue = "" if info.type in (tarfile.REGTYPE, tarfile.AREGTYPE) else "non_regular"
            yield Member(info.name, info.size, lambda a=start, b=end: raw[a:b], issue)
    raise ValueError("Tar directory limit")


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
        members = (_zip(payload) if kind == ".zip" else _tar(payload) if kind == ".tar"
                   else _parts(payload, report["findings"] if parent is report else parent["findings"], gaps, root=True))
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
                if not _safe(name):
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


ARCHIVE_MEDIA_TYPES = {".zip": "application/zip", ".tar": "application/x-tar"}
ARCHIVE_MINIMUM = {".zip": 22, ".tar": 1024}
ARCHIVE_NOTICE = "Archive saved without searchable text. Inspect its members and select individual sources for review."


def validate_archive(raw: bytes, suffix: str):
    """Validate inventory framing before retaining a container. Do not open its members."""
    if not _signature(suffix, raw) or len(raw) < ARCHIVE_MINIMUM[suffix]:
        raise ValueError("Archive signature or length invalid")
    try:
        for entry in (_zip(raw) if suffix == ".zip" else _tar(raw)):
            if entry.size < 0:
                raise ValueError("Invalid size")
    except _TRAPS as exc:
        raise ValueError("Malformed or oversized archive directory") from exc
