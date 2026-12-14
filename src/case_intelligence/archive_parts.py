"""Bound directory, member and XML interpretation before Office or container review."""
from __future__ import annotations

from contextlib import contextmanager
import io
import re
import stat
import struct
import unicodedata
from xml.etree import ElementTree
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib


class _BoundedTree(ElementTree.TreeBuilder):
    """Reject the DTD before entity replacement, including in UTF-16 XML."""

    def __init__(self, maximum):
        super().__init__()
        self.remaining = maximum
        self.depth = 0

    def doctype(self, name, pubid, system):
        raise ValueError("DTD declarations are unsupported")

    def start(self, tag, attrs):
        self.remaining -= 1 + len(attrs)
        self.depth += 1
        if self.depth > 96 or self.remaining < 0 or len(attrs) > 256:
            raise ValueError("XML structure exceeds the inspection budget")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def bounded_xml(raw: bytes, *, nodes=500_000):
    if not 0 < len(raw) <= 16 * 1024**2:
        raise ValueError("XML outside inspection budget")
    try:
        parser = ElementTree.XMLParser(target=_BoundedTree(nodes))
        return ElementTree.fromstring(raw, parser=parser)
    except (ElementTree.ParseError, LookupError, OverflowError) as exc:
        raise ValueError("Malformed document XML") from exc


def safe_name(name: str) -> bool:
    parts = name.split("/")
    return bool(len(name.encode("utf-8")) <= 2048 and "\\" not in name and ":" not in name
                and not any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in name)
                and all(part not in ("", ".", "..") and part.rstrip(" .") == part
                        and len(part.encode("utf-8")) <= 240
                        and not re.fullmatch(r"(?i)(?:con|aux|prn|nul|com\d|lpt\d)(?:\..*)?", part)
                        for part in parts))


def validate_zip(raw: bytes) -> None:
    """Validate a single-disk ZIP or ZIP64 before ZipFile allocates directory records."""
    end = raw.rfind(b"PK\x05\x06", max(0, len(raw) - 65557))
    if end < 0 or end + 22 > len(raw):
        raise ValueError("Missing ZIP directory")
    disk, start, here, total, size, offset, comment = struct.unpack_from("<4H2IH", raw, end + 4)
    if disk or start or end + 22 + comment != len(raw):
        raise ValueError("Unexpected ZIP volume")
    if end >= 20 and raw[end-20:end-16] == b"PK\x06\x07":
        volume, position, count = struct.unpack_from("<IQI", raw, end - 16)
        if volume or count != 1 or position != end - 76 or raw[position:position+4] != b"PK\x06\x06":
            raise ValueError("Invalid ZIP64 locator")
        length, _, _, disk, start, *values = struct.unpack_from("<Q2H2I4Q", raw, position + 4)
        if disk or start or length != 44:
            raise ValueError("Unsupported ZIP64 directory")
        for old, wide, sentinel in zip((here, total, size, offset), values,
                                       (65535, 65535, 0xffffffff, 0xffffffff), strict=True):
            if old not in (wide, sentinel):
                raise ValueError("Conflicting ZIP64 directory")
        here, total, size, offset = values
        end = position
    if here != total or total > 2048 or size > 2 * 1024**2 or offset + size != end:
        raise ValueError("ZIP directory cannot be bounded")
    for _ in range(total):
        if raw[offset:offset+4] != b"PK\x01\x02" or offset + 46 > end:
            raise ValueError("Bad directory entry")
        name, extra, comment, disk = struct.unpack_from("<4H", raw, offset + 28)
        if disk:
            raise ValueError("Unexpected ZIP volume")
        offset += 46 + name + extra + comment
    if offset != end:
        raise ValueError("Directory and count disagree")


def zip_issue(info):
    mode = stat.S_IFMT(info.external_attr >> 16)
    if mode not in (0, stat.S_IFREG):
        return "non_regular"
    if info.flag_bits & 1:
        return "encrypted"
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        return "unsupported_compression"
    if info.file_size > max(1, info.compress_size) * 100:
        return "expansion_ratio"
    return ""


def _sizes(length, size, extra):
    if 0xffffffff not in (length, size):
        return length, size
    index, wide = 0, None
    while index < len(extra):
        if index + 4 > len(extra):
            raise ValueError("Truncated local extra field")
        tag, count = struct.unpack_from("<HH", extra, index)
        index += 4
        if index + count > len(extra):
            raise ValueError("Truncated local field")
        if tag == 1:
            if wide is not None or count != 16:
                raise ValueError("Ambiguous ZIP64 lengths")
            wide = struct.unpack_from("<QQ", extra, index)
        index += count
    if not wide or any(old not in (new, 0xffffffff) for old, new in zip((length, size), wide, strict=True)):
        raise ValueError("Missing or inconsistent ZIP64 lengths")
    return wide


def zip_bytes(archive, item, raw):
    # ZipExtFile stops at the declared length. A matching prefix CRC alone
    # cannot establish that all compressed bytes describe that prefix.
    with archive.open(item):
        flags, method, _, _, crc, size, length, name, extra = struct.unpack_from(
            "<4H3I2H", raw, item.header_offset + 6
        )
        start = item.header_offset + 30 + name + extra
        length, size = _sizes(length, size, raw[start-extra:start])
        expected = item.CRC, item.compress_size, item.file_size
        if (flags != item.flag_bits or method != item.compress_type
                or (crc, size, length) != expected and not (flags & 8 and (crc, size, length) == (0, 0, 0))):
            raise ValueError("Inconsistent ZIP member headers")
        end = start + item.compress_size
        if flags & 8:
            descriptor = end + (4 if raw[end:end+4] == b"PK\x07\x08" else 0)
            if (raw[descriptor:descriptor+12] != struct.pack("<3I", *expected)
                    and raw[descriptor:descriptor+20] != struct.pack("<IQQ", *expected)):
                raise ValueError("Inconsistent ZIP member descriptor")
        payload = memoryview(raw)[start:end]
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


class OfficeParts:
    def __init__(self, archive, raw):
        self.archive = archive
        self.raw = raw
        self.members = {}
        seen = set()
        total = 0
        for item in archive.infolist():
            name = item.orig_filename.removesuffix("/")
            key = unicodedata.normalize("NFC", name).casefold()
            if not safe_name(name) or key in seen:
                raise ValueError("Ambiguous or unsafe package member")
            seen.add(key)
            if item.is_dir() and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFDIR) and not item.file_size:
                continue
            if zip_issue(item) or item.file_size > 25 * 1024**2 or key.endswith("/vbaproject.bin"):
                raise ValueError("Unsupported Office package member")
            total += item.file_size
            self.members[name] = item
        if total > 50 * 1024**2 or len(seen) > 2000:
            raise ValueError("Office package exceeds review limits")

    def xml(self, name):
        info = self.members.get(name)
        if info is None:
            raise ValueError("Missing Office part")
        return bounded_xml(zip_bytes(self.archive, info, self.raw))


@contextmanager
def office_parts(raw):
    validate_zip(raw)
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            yield OfficeParts(archive, raw)
    except (OSError, BadZipFile, RuntimeError, zlib.error, struct.error,
            NotImplementedError, IndexError, OverflowError) as exc:
        raise ValueError("Unreadable Office package") from exc
