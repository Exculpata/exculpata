"""Byte-stable renderers for the synthetic defense-workflow v3 records.

Keep the inputs reviewable as text. No application uploads, filesystem
templates, network services, library-generated timestamps or random ZIP IDs.
"""
from __future__ import annotations

import base64
import csv
from dataclasses import dataclass
from hashlib import sha256
import io
import struct
from xml.sax.saxutils import escape, quoteattr
import zipfile

from .discovery_formats import DOCX_MEDIA_TYPE, XLSX_MEDIA_TYPE
from .office_layers import CONTENT_TYPES_NS, OFFICE_REL_NS, PACKAGE_REL_NS, SPREADSHEET_NS, WORD_NS


@dataclass(frozen=True)
class Material:
    raw: bytes
    passages: tuple[tuple[str, str], ...]
    members: tuple[bytes, ...] = ()

    @property
    def digest(self):
        return sha256(self.raw).hexdigest()


def _zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for path, value in entries.items():
            info = zipfile.ZipInfo(path, (2032, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            bundle.writestr(info, value)
    return buffer.getvalue()


def _office(path, content, media_type, parts):
    main = media_type + ".main+xml"
    return _zip({
        "[Content_Types].xml": (
            f'<Types xmlns="{CONTENT_TYPES_NS}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/{path}" ContentType="{main}"/></Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{PACKAGE_REL_NS}"><Relationship Id="rId1" Type="{OFFICE_REL_NS}/officeDocument" '
            f'Target="{path}"/></Relationships>'
        ),
        path: content, **parts,
    })


def _worksheet(rows):
    for index, row in enumerate(rows, 1):
        cells = "".join(
            f'<c r="{chr(65 + column)}{index}" t="inlineStr"><is><t>{escape(text)}</t></is></c>'
            for column, text in enumerate(row)
        )
        yield f'<row r="{index}">{cells}</row>'


def _workbook(sheets):
    parts, relations, pages = {}, [], []
    for i, rows in enumerate(sheets, 1):
        path = f"worksheets/sheet{i}.xml"
        cells = "".join(_worksheet(rows))
        parts[f"xl/{path}"] = f'<worksheet xmlns="{SPREADSHEET_NS}"><sheetData>{cells}</sheetData></worksheet>'
        relations.append(f'<Relationship Id="p{i}" Type="{OFFICE_REL_NS}/worksheet" Target="{path}"/>')
        pages.append(f'<sheet name="Period {i}" sheetId="{i}" r:id="p{i}"/>')
    parts["xl/_rels/workbook.xml.rels"] = f'<Relationships xmlns="{PACKAGE_REL_NS}">{"".join(relations)}</Relationships>'
    body = f'<workbook xmlns="{SPREADSHEET_NS}" xmlns:r="{OFFICE_REL_NS}"><sheets>{"".join(pages)}</sheets></workbook>'
    return _office("xl/workbook.xml", body, XLSX_MEDIA_TYPE, parts)


def _document(layers):
    ns = f'xmlns:w="{WORD_NS}"'
    attributes = 'w:author="Aster" w:date="2032-05-08T12:00:00Z"'
    text = {k: escape(v) for k, v in layers.items()}
    body = (
        f'<w:document {ns}><w:body><w:p><w:r><w:t>{text["body"]}</w:t></w:r>'
        f'<w:del w:id="7" {attributes}><w:r><w:delText>{text["deletion"]}</w:delText></w:r></w:del>'
        f'<w:ins w:id="8" {attributes}><w:r><w:t>{text["insertion"]}</w:t></w:r></w:ins>'
        f'<w:r><w:rPr><w:vanish/></w:rPr><w:t>{text["hidden"]}</w:t></w:r></w:p></w:body></w:document>'
    )
    extra = {
        "word/comments.xml": (
            f'<w:comments {ns}><w:comment w:id="9" {attributes}><w:p><w:r><w:t>{text["comment"]}</w:t>'
            '</w:r></w:p></w:comment></w:comments>'),
        "word/footnotes.xml": (
            f'<w:footnotes {ns}><w:footnote w:id="10"><w:p><w:r><w:t>{text["footnote"]}</w:t>'
            '</w:r></w:p></w:footnote></w:footnotes>'),
    }
    raw = _office("word/document.xml", body, DOCX_MEDIA_TYPE, extra)
    return Material(raw, tuple((f"Word {key}", value) for key, value in layers.items()))


def _pdf_stream(lines, cover):
    commands = []
    for index, text in enumerate(lines):
        literal = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 10 Tf 40 {756 - index * 20} Td ({literal}) Tj ET")
    if cover:
        commands.append("0 g 36 753 530 16 re f")
    raw = ("\n".join(commands) + "\n").encode("ascii")
    return f"<< /Length {len(raw)} >>\nstream\n".encode() + raw + b"endstream"


def _pdf(editions, cover=False):
    """Use ordinary xref tables so every incremental body can be audited by hand."""
    count = len(editions[0])
    kids = " ".join(f"{4 + i} 0 R" for i in range(count))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {count} /Kids [{kids}] >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for index in range(count):
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 800 820] "
                       b"/Resources << /Font << /F1 3 0 R >> >> "
                       + f"/Contents {index + 4 + count} 0 R >>".encode())
    output = io.BytesIO()
    output.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    previous = None
    for edition, pages in enumerate(editions):
        if len(pages) != count:
            raise ValueError("Synthetic revisions must preserve page positions.")
        content = [_pdf_stream(lines, cover and i == 0 and edition == len(editions) - 1)
                   for i, lines in enumerate(pages)]
        first = 4 + count if edition else 1
        items = content if edition else objects + content
        offsets = []
        for number, body in enumerate(items, first):
            offsets.append(output.tell())
            output.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
        address = output.tell()
        if previous is None:
            output.write(f"xref\n0 {len(items)+1}\n0000000000 65535 f \n".encode())
        else:
            output.write(f"xref\n{first} {len(items)}\n".encode())
        for offset in offsets:
            output.write(f"{offset:010d} 00000 n \n".encode())
        prior = "" if previous is None else f" /Prev {previous}"
        output.write(f"trailer\n<< /Size {4+2*count} /Root 1 0 R{prior} >>\nstartxref\n{address}\n%%EOF\n".encode())
        previous = address
    return output.getvalue()


def _element(key, content):
    # Four-byte EBML sizes keep the generated segment deterministic.
    return bytes.fromhex(key) + (0x10000000 | len(content)).to_bytes(4) + content


def _audio(track, start, duration):
    """Two mono PCM streams. Half-second packets carry an exact known silence."""
    ebml = _element("1a45dfa3", _element("4282", b"matroska") + _element("4287", b"\x04")
                    + _element("4285", b"\x02"))
    info = _element("1549a966", _element("2ad7b1", (1000000).to_bytes(3)) +
                    _element("4d80", b"Synthetic") + _element("5741", b"Synthetic")
                    + _element("4489", struct.pack(">d", 8000)))
    sound = _element("e1", _element("b5", struct.pack(">d", 8000))
                     + _element("9f", b"\x01") + _element("6264", b"\x10"))
    audio = b"".join(_element("ae", _element("d7", bytes([i])) + _element("73c5", bytes([i]))
                              + _element("83", b"\x02") + _element("86", b"A_PCM/INT/LIT") + sound)
                     for i in (1, 2))
    packets = [_element("e7", b"\x00")]
    for ms in range(0, 8000, 500):
        for index in (0, 1):
            amplitude = 0 if index == track and start <= ms < start + duration else 2100
            tone = struct.pack("<hh", amplitude, -amplitude) * 2000
            packets.append(_element("a3", struct.pack(">BhB", 129 + index, ms, 128) + tone))
    return ebml + _element("18538067", info + _element("1654ae6b", audio) + _element("1f43b675", b"".join(packets)))


def _packet(data):
    text = data["text"].encode()
    nested = _zip({data["member"]: text})
    notice_filename = "notice.txt"
    outer = _zip({"attachments/packet.zip": nested, notice_filename: b"See separate packet."})
    payload = base64.encodebytes(outer).replace(b"\n", b"\r\n")
    message = (
        b"From: reed@example.test\r\nTo: fern@example.test\r\nSubject: Delivery\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="fold"\r\n\r\n--fold\r\n'
        b"Content-Type: text/plain\r\n\r\nAttached review packet.\r\n--fold\r\n"
        b"Content-Type: application/zip\r\nContent-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: attachment; filename="records.zip"\r\n\r\n'
        + payload + b"--fold--\r\n"
    )
    path = "records.zip / attachments/packet.zip / " + data["member"]
    return Material(message, (("Message body", "Attached review packet."), (path, data["text"])),
                    (outer, nested, text, b"See separate packet."))


def materialize(record):
    """Return the pinned synthetic bytes and independently addressable source passages."""
    fmt = record["format"]
    if fmt == "docx":
        return _document(record["layers"])
    if fmt == "packet":
        return _packet(record)
    if fmt == "mkv":
        raw = _audio(record["track"], record["start_ms"], record["duration_ms"])
        return Material(raw, ())
    if fmt == "xml":
        attributes = " ".join(f"{key}={quoteattr(value)}" for key, value in record["fields"].items())
        data = f'<extraction><event {attributes}/></extraction>'
        return Material(data.encode(), (("Event 1", data),))
    if fmt == "pdf":
        pages = record["editions"]
        cover = record.get("cover", False)
        raw = _pdf(pages, cover)
        # Do not put historical or covered text into the answerer's visible passages.
        return Material(raw, tuple((f"Page {i}", "\n".join(lines[1:] if cover and i == 1 else lines))
                                   for i, lines in enumerate(pages[-1], 1)))
    if fmt in {"csv", "xlsx", "statement"}:
        sheets = record["sheets"]
        if fmt == "csv":
            stream = io.StringIO()
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerows(row for page in sheets for row in page)
            text = stream.getvalue()
            return Material(text.encode(), (("Table", text),))
        pages = [[" | ".join(row) for row in rows] for rows in sheets]
        raw = _workbook(sheets) if fmt == "xlsx" else _pdf([pages])
        unit = "Sheet" if fmt == "xlsx" else "Page"
        return Material(raw, tuple((f"{unit} {i}", "\n".join(lines)) for i, lines in enumerate(pages, 1)))
    if fmt not in {"text", "email", "transcript"}:
        raise ValueError("Unknown defense workflow record format.")
    body = record["text"]
    return Material(body.encode(), ((record.get("location", "Body"), body),))
