"""Small, reproducible binary exhibits. All data is synthetic."""
from __future__ import annotations

import bz2
import gzip
import io
import struct
import subprocess
import tarfile
from functools import lru_cache
from hashlib import sha256
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

from PIL import Image, ImageDraw
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from tests.singularity_media import _office


def document(pages, *, cover=0, previous=None):
    writer = PdfWriter(io.BytesIO(previous), incremental=True) if previous else PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for number, lines in enumerate(pages, 1):
        page = writer.pages[number - 1] if previous else writer.add_blank_page(800, 850)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        commands = []
        for line_no, line in enumerate(lines):
            value = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"BT /F1 11 Tf 40 {800 - line_no * 22} Td ({value}) Tj ET")
        if number == cover:
            commands.append("0 g 36 796 610 17 re f")
        content = DecodedStreamObject()
        content.set_data(("\n".join(commands) + "\n").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def workbook(sheets):
    base = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    names, relationships, files = [], [], {}
    for i, rows in enumerate(sheets, 1):
        names.append(f'<sheet name="Period {i}" sheetId="{i}" r:id="rId{i}"/>')
        relationships.append(f'<Relationship Id="rId{i}" Type="{office}/worksheet" Target="worksheets/sheet{i}.xml"/>')
        content = []
        for n, row in enumerate(rows, 1):
            cells = "".join(
                f'<c r="{chr(65 + k)}{n}" t="inlineStr"><is><t>{escape(s)}</t></is></c>'
                for k, s in enumerate(row)
            )
            content.append(f'<row r="{n}">{cells}</row>')
        files[f"xl/worksheets/sheet{i}.xml"] = (
            f'<worksheet xmlns="{base}"><sheetData>{"".join(content)}</sheetData></worksheet>'
        )
    files["xl/_rels/workbook.xml.rels"] = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(relationships) + "</Relationships>"
    )
    return _office("xl/workbook.xml",
                   f'<workbook xmlns="{base}" xmlns:r="{office}"><sheets>{"".join(names)}</sheets></workbook>',
                   "spreadsheetml.sheet", files)


def word():
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    attrs = 'w:author="Finch" w:date="2031-04-28T11:00:00Z"'
    return _office("word/document.xml",
        f'<w:document {ns}><w:body><w:p><w:r><w:t>Visible arrival</w:t></w:r>'
        f'<w:del w:id="1" {attrs}><w:r><w:delText>red cart</w:delText></w:r></w:del>'
        f'<w:ins w:id="2" {attrs}><w:r><w:t>blue cart</w:t></w:r></w:ins>'
        '<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden note</w:t></w:r>'
        '</w:p></w:body></w:document>', "wordprocessingml.document", {
            "word/comments.xml": f'<w:comments {ns}><w:comment w:id="3" {attrs}><w:p><w:r><w:t>Check hue</w:t></w:r></w:p></w:comment></w:comments>',
            "word/footnotes.xml": f'<w:footnotes {ns}><w:footnote w:id="4"><w:p><w:r><w:t>Cloudy</w:t></w:r></w:p></w:footnote></w:footnotes>',
            "docProps/custom.xml": '<Properties><property name="route"><text>West gate</text></property></Properties>',
        })


def slides():
    ns = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
          'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"')

    def part(tag, value, attrs=""):
        return f'<p:{tag} {ns} {attrs}><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{value}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:{tag}>'

    return _office("ppt/presentation.xml", f'<p:presentation {ns}/>', "presentationml.presentation", {
        "ppt/slides/slide1.xml": part("sld", "West gate"),
        "ppt/slides/slide2.xml": part("sld", "East gate", 'show="0"'),
        "ppt/notesSlides/notesSlide1.xml": part("notes", "Check timing"),
    })


def stack(count):
    pages = [Image.new("L", (480, 120), 255) for _ in range(count)]
    for i, page in enumerate(pages, 1):
        ImageDraw.Draw(page).text((24, 20), f"Gate {i:02d}", fill=0, font_size=48)
    output = io.BytesIO()
    pages[0].save(output, format="TIFF", save_all=True, append_images=pages[1:])
    return output.getvalue()


def zip64(name, data):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as zf:
        with zf.open(ZipInfo(name), mode="w", force_zip64=True) as item:
            item.write(data)
    raw = stream.getvalue()
    size, offset = struct.unpack_from("<II", raw, len(raw) - 10)
    directory = struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, size, offset)
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, len(raw) - 22, 1)
    return raw[:-22] + directory + locator + raw[-22:-14] + b"\xff" * 12 + b"\0\0"


def tar(suffix, name="gate.txt", data=b"blue cart"):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        item = tarfile.TarInfo(name)
        item.size = len(data)
        archive.addfile(item, io.BytesIO(data))
    raw = output.getvalue()
    return gzip.compress(raw, mtime=0) if suffix.endswith(".gz") else bz2.compress(raw)


def mailbox():
    return b"".join(
        b"From clerk@example.test Tue Apr 29 12:00:00 2031\n"
        b"From: clerk@example.test\nTo: witness@example.test\nSubject: " + subject +
        b"\nContent-Type: text/plain\n\nCart arrived.\n>From gate.\n\n"
        for subject in (b"Day one", b"Supplement")
    )


@lru_cache(maxsize=2)
def tracks(seconds=12):
    """PCM in Matroska with a mute on the second audio stream only."""
    start = seconds - 7
    return subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-f", "lavfi", "-i", f"sine=frequency=350:sample_rate=8000:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=550:sample_rate=8000:duration={seconds}",
        "-filter_complex", f"[1:a]aeval='if(between(t,{start},{start+3}),0,val(0))'[muted]",
        "-map", "0:a", "-map", "[muted]", "-c:a", "pcm_s16le",
        "-bitexact", "-f", "matroska", "pipe:1",
    ], check=True, capture_output=True, timeout=30).stdout


def digest(raw):
    return sha256(raw).hexdigest()
