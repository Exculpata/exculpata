"""Read literal xref extents and compare immutable PDF prefixes in a bounded child."""
from __future__ import annotations

from hashlib import sha256
import io
import json
import re
import resource
import sys

_MAX_BYTES = 64 * 1024**2
_MAX_REVISIONS = 64
_MAX_COMPARISONS = 8192
_MAX_PAGES = 500
_END = re.compile(rb"startxref[ \t\r\n]+([0-9]{1,12})[ \t\r\n]+%%EOF[ \t]*(?:\r\n?|\n|\Z)")
_OBJECT = re.compile(rb"([0-9]{1,12})\s+([0-9]{1,5})\s+obj\b\s*")
_SUBSECTION = re.compile(rb"([0-9]{1,12})[ \t]+([0-9]{1,9})[ \t]*(?:\r\n?|\n)")
_ENTRY = re.compile(rb"([0-9]{10})[ \t]([0-9]{5})[ \t]([nf])[ \t]?(?:\r\n?|\n)")
_SPACE = re.compile(rb"[\x00\t\n\f\r ]*")


def _space(raw, position):
    return _SPACE.match(raw, position).end()


def _trailer(raw, offset):
    """Advance by declared subsection sizes, never by searching for 'trailer'."""
    pos = _space(raw, offset + 4)
    entries = 0
    while subsection := _SUBSECTION.match(raw, pos):
        start, count = map(int, subsection.groups())
        entries += count
        if not count or entries > 500_000:
            raise ValueError("xref size")
        pos = subsection.end()
        for i in range(start, start + count):
            row = _ENTRY.match(raw, pos)
            if not row:
                raise ValueError("xref count")
            if row[3] == b"n":
                pointer = int(row[1])
                target = _OBJECT.match(raw, pointer)
                if (pointer >= offset or target is None or int(target[1]) != i
                        or int(target[2]) != int(row[2])):
                    raise ValueError("xref target")
            pos = row.end()
        pos = _space(raw, pos)
    if not entries or raw[pos:pos+7] != b"trailer":
        raise ValueError("xref trailer")
    return _space(raw, pos + 7)


def _extent(raw, reader, offset):
    from pypdf.generic import DictionaryObject, NumberObject, StreamObject, read_object

    obj = _OBJECT.match(raw, offset)
    if obj is not None:
        pos = obj.end()
    elif raw[offset:offset+4] == b"xref":
        pos = _trailer(raw, offset)
    else:
        raise ValueError("xref pointer")
    if raw[pos:pos+2] != b"<<":
        raise ValueError("xref dictionary")
    reader.stream.seek(pos)
    trailer = read_object(reader.stream, reader)
    pos = _space(raw, reader.stream.tell())
    if not isinstance(trailer, DictionaryObject) or "/Size" not in trailer or "/XRefStm" in trailer:
        raise ValueError("xref unsupported")
    if obj:
        if (not isinstance(trailer, StreamObject) or trailer.get("/Type") != "/XRef"
                or raw[pos:pos+6] != b"endobj"):
            raise ValueError("xref stream")
        pos = _space(raw, pos + 6)
    elif isinstance(trailer, StreamObject):
        raise ValueError("xref trailer kind")
    ending = _END.match(raw, pos)
    if ending is None or int(ending[1]) != offset:
        raise ValueError("xref extent")
    prev = trailer.get("/Prev")
    if prev is not None and (not isinstance(prev, NumberObject) or not 0 < prev < offset):
        raise ValueError("xref predecessor")
    return prev, ending.end()


def _chain(raw, reader):
    marker = raw.rfind(b"startxref", max(0, len(raw) - 2048))
    tail = _END.match(raw, marker) if marker >= 0 else None
    if (tail is None or _space(raw, tail.end()) != len(raw)
            or not 0 < int(tail[1]) < tail.start()):
        raise ValueError("xref tail")
    offset = int(tail[1])
    chain = []
    while offset is not None:
        if len(chain) >= _MAX_REVISIONS:
            raise ValueError("xref depth")
        prev, end = _extent(raw, reader, offset)
        if not chain:
            if end != tail.end():
                raise ValueError("xref final extent")
            end = len(raw)
        elif end > chain[-1][0]:
            raise ValueError("xref overlap")
        chain.append((offset, end))
        offset = prev
    return list(reversed(chain))


def _page_parts(page):
    # The child never emits extracted words, comments, hidden objects or
    # per-word digests. Only page-level change flags cross this boundary.
    contents = page.get_contents()
    content_digest = sha256(contents.get_data() if contents is not None else b"").digest()
    text_digest = sha256(page.extract_text().encode("utf-8")).digest()
    annotations = sha256()
    refs = page.get("/Annots", [])
    if hasattr(refs, "get_object"):
        refs = refs.get_object()
    if len(refs) > 4096:
        raise ValueError("annotation limit")
    for ref in refs:
        value = ref.get_object()
        output = io.BytesIO()
        value.write_to_stream(output)
        annotations.update(sha256(output.getbuffer()).digest())
    return text_digest, annotations.digest(), content_digest


def _changes(before, after, prior, current):
    for index in range(max(len(before), len(after))):
        old = before[index] if index < len(before) else None
        new = after[index] if index < len(after) else None
        if old is None or new is None:
            flags = dict(change="added" if old is None else "removed")
        elif old == new:
            continue
        else:
            flags = dict(change="modified", text_changed=old[0] != new[0],
                         annotations_changed=old[1] != new[1], content_changed=old[2] != new[2])
        yield dict(kind="revision_change", page=index + 1, before_sha256=prior["sha256"],
                   after_sha256=current["sha256"], revision=current["revision"], **flags)


def compare(raw):
    from pypdf import PdfReader

    if not raw.startswith(b"%PDF-") or len(raw) > _MAX_BYTES:
        raise ValueError("xref input")
    latest = PdfReader(io.BytesIO(raw), strict=True)
    chain = _chain(raw, latest)
    revisions, findings, gaps = [], [], []
    remaining, before = _MAX_COMPARISONS, None
    for n, (pointer, length) in enumerate(chain, 1):
        reader = latest if length == len(raw) else PdfReader(io.BytesIO(raw[:length]), strict=True)
        if reader.is_encrypted:
            raise ValueError("xref encrypted")
        total = len(reader.pages)
        row = dict(revision=n, startxref=pointer, length=length, pages=total,
                   sha256=sha256(memoryview(raw)[:length]).hexdigest())
        if len(chain) > 1:
            if total > _MAX_PAGES or total > remaining:
                gaps.append(f"revision_{n}_comparison_budget")
                before = None
            else:
                remaining -= total
                try:
                    after = [_page_parts(page) for page in reader.pages]
                except Exception:
                    gaps.append(f"revision_{n}_comparison_unavailable")
                    before = None
                else:
                    if before is not None:
                        findings.extend(_changes(before, after, revisions[-1], row))
                    before = after
        revisions.append(row)
        if reader is not latest:
            reader.close()
    latest.close()
    return dict(total_pages=revisions[-1]["pages"], revisions=revisions, findings=findings, gaps=gaps)


def main():
    for key, cap in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 25), (resource.RLIMIT_AS, 768 * 1024**2),
                     (resource.RLIMIT_FSIZE, 4 * 1024**2), (resource.RLIMIT_NOFILE, 32)):
        limits = resource.getrlimit(key)
        bound = min(n for n in (*limits, cap) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (bound, bound))
    try:
        result = compare(sys.stdin.buffer.read(_MAX_BYTES + 1))
        output = json.dumps(result, separators=(",", ":")).encode("ascii")
        if len(output) > 4 * 1024**2:
            return 2
        sys.stdout.buffer.write(output)
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
