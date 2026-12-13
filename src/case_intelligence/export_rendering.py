"""Plain text, safe spreadsheet cells, bounded DOCX rendering and portable filenames."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import io
import re
import html
import unicodedata
import zipfile
from datetime import datetime, timezone
from html import escape as xml_escape
from typing import Sequence
from .branding import PRODUCT_NAME
from .export_contracts import (
    DOCX_MEDIA_TYPE, ExportArtifact, ExportBlock, ExportProblem, MARKDOWN_MEDIA_TYPE, MAX_DOCX_RUNS,
    MAX_DOCX_XML_BYTES, MAX_EXPORT_TEXT_CHARS, MAX_WORKFLOW_EXPORT_BYTES,
)
from .derived_text import presentation_text


_TEXT_PRESENTATION_NOTICE = (
    "Unsupported control or Unicode characters were replaced with spaces for this export. "
    "Original source text and saved citation references are unchanged."
)
_DOCX_LINE_ENDING_NOTICE = (
    "Carriage-return line endings were normalized to line breaks in this Word document. "
    "Original source text and saved citation references are unchanged."
)
_DOCX_CAPACITY_MESSAGE = (
    "This Word export contains too much text or formatting to prepare safely. "
    "Export a smaller selection or choose Markdown."
)
_DOCX_STYLE_MAP = {
    "title": "Title", "subtitle": "Subtitle", "heading1": "Heading1",
    "bullet": "ListBullet", "citation": "Citation", "note": "Note",
    "metadata": "Metadata", "footer": "Footer",
}
_DOCX_TEXT_RUN_OPEN = '<w:r><w:t xml:space="preserve">'
_DOCX_TEXT_RUN_CLOSE = "</w:t></w:r>"
_DOCX_TAB_RUN = "<w:r><w:tab/></w:r>"
_DOCX_BREAK_RUN = "<w:r><w:br/></w:r>"
_DOCX_DOCUMENT_OPEN = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:body>'
)
_DOCX_DOCUMENT_CLOSE = (
    '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
    '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr>'
    "</w:body></w:document>"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def safe_file_stem(value: str, fallback: str = f"{LEGACY_STEM}-export") -> str:
    normalized = unicodedata.normalize("NFKD", value or "").encode(
        "ascii", errors="ignore"
    ).decode("ascii")
    stem = re.sub(r"[^A-Za-z0-9]+", "-", normalized).strip("-.")[:90]
    if not stem or stem.upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }:
        stem = fallback
    return stem


def _plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def _staff_label(value: object) -> str:
    """Render a stored workflow value without exposing its machine spelling."""

    return _plain(value).replace("_", " ").title()


def _staff_actor_label(display_name: object) -> str:
    """Retain readable attribution without falling back to a principal key."""

    return _plain(display_name) or "Staff member"


def _source_excerpt(value: object) -> str:
    """Keep structured source snapshots exact; reject limits without truncation."""

    if not isinstance(value, str):
        return ""
    if len(value) > MAX_WORKFLOW_EXPORT_BYTES:
        raise ExportProblem("A source excerpt exceeds the export limit. Export a smaller selection.")
    try:
        encoded_size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ExportProblem(
            "A source excerpt contains invalid Unicode. Review its saved support before exporting again."
        ) from exc
    if encoded_size > MAX_WORKFLOW_EXPORT_BYTES:
        raise ExportProblem("A source excerpt exceeds the export limit. Export a smaller selection.")
    return value


def _csv_safe(value: object) -> str:
    text = presentation_text(_plain(value))
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _markdown_escape(value: str) -> str:
    escaped = value.replace("\\", "\\\\")
    for character in ("*", "_", "[", "]", "<", ">", "#", "`", "|"):
        escaped = escaped.replace(character, "\\" + character)
    return escaped


def blocks_to_markdown(blocks: Sequence[ExportBlock]) -> bytes:
    parts: list[str] = []
    total = 0
    normalized = False
    for block in blocks:
        presented = presentation_text(block.text)
        normalized = normalized or presented != block.text
        value = _markdown_escape(presented)
        total += len(value)
        if total > MAX_EXPORT_TEXT_CHARS:
            raise ExportProblem(
                "This export is too large to prepare at once. Export the conversations individually."
            )
        if block.style == "title":
            rendered = f"# {value}"
        elif block.style == "subtitle":
            rendered = f"## {value}"
        elif block.style == "heading1":
            rendered = f"### {value}"
        elif block.style == "bullet":
            rendered = f"- {value}"
        elif block.style in {"citation", "metadata", "footer"}:
            rendered = f"> {value.replace(chr(10), chr(10) + '> ')}"
        elif block.style == "note":
            rendered = f"**Note:** {value}"
        else:
            rendered = value
        parts.append(rendered)
    if normalized:
        if total + len(_TEXT_PRESENTATION_NOTICE) > MAX_EXPORT_TEXT_CHARS:
            raise ExportProblem(
                "This export is too large to prepare at once. Export the conversations individually."
            )
        parts.append(f"**Note:** {_TEXT_PRESENTATION_NOTICE}")
    return ("\n\n".join(parts).rstrip() + "\n").encode("utf-8")


def _xml_text(value: str) -> str:
    """Escape derived text only after replacing characters XML cannot carry.

    HTML escaping alone leaves XML-invalid controls and surrogate code points
    intact. Keep this defense at serialization so historical stored citations
    and their digest/locator basis remain unchanged.
    """

    # XML normalizes literal CR (including CRLF) before exposing text to a
    # reader. A reference preserves the supported character through parsing;
    # introduce it after escaping so literal source text such as "&#13;" stays
    # literal instead of becoming a character reference of its own.
    return xml_escape(presentation_text(value), quote=False).replace("\r", "&#13;")


def _paragraph_open(block: ExportBlock) -> str:
    style = _DOCX_STYLE_MAP.get(block.style, "Normal")
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'


def _xml_text_byte_count(value: str, *, body: bool = False) -> int:
    """Count escaped UTF-8 bytes without constructing an expanded XML string."""

    total = 0
    for start in range(0, len(value), 16_384):
        part = presentation_text(value[start:start + 16_384])
        total += (len(part.encode("utf-8")) + 4 * part.count("&")
                  + 3 * (part.count("<") + part.count(">")))
        if body:
            # Body delimiters become runs, counted separately. Removing both
            # CR/LF bytes also handles a CRLF pair split across these chunks.
            total -= part.count("\t") + part.count("\r") + part.count("\n")
        else:
            total += 4 * part.count("\r")  # _xml_text emits &#13;.
        if total > MAX_DOCX_XML_BYTES:
            raise ExportProblem(_DOCX_CAPACITY_MESSAGE)
    return total


def _check_docx_capacity(
    blocks: Sequence[ExportBlock], *, title: str, created_at: str, fixed_xml_bytes: int,
) -> None:
    """Reject expanded XML and run-list growth before allocating either one."""

    xml_bytes = fixed_xml_bytes
    for value in (title, PRODUCT_NAME, created_at):
        # One input character needs at least one escaped byte, even when the
        # presentation policy replaces it. Refuse huge metadata before copying.
        if xml_bytes + len(value) > MAX_DOCX_XML_BYTES:
            raise ExportProblem(_DOCX_CAPACITY_MESSAGE)
        xml_bytes += _xml_text_byte_count(value)
    runs = 0
    for block in blocks:
        tabs = block.text.count("\t")
        breaks = (block.text.count("\n") + block.text.count("\r")
                  - block.text.count("\r\n"))
        text_runs = 1 + tabs + breaks
        runs += text_runs + tabs + breaks
        if runs > MAX_DOCX_RUNS:
            raise ExportProblem(_DOCX_CAPACITY_MESSAGE)
        xml_bytes += (
            len(_paragraph_open(block)) + len("</w:p>")
            + text_runs * (len(_DOCX_TEXT_RUN_OPEN) + len(_DOCX_TEXT_RUN_CLOSE))
            + tabs * len(_DOCX_TAB_RUN) + breaks * len(_DOCX_BREAK_RUN)
        )
        if xml_bytes > MAX_DOCX_XML_BYTES:
            raise ExportProblem(_DOCX_CAPACITY_MESSAGE)
        xml_bytes += _xml_text_byte_count(block.text, body=True)
    if xml_bytes > MAX_DOCX_XML_BYTES:
        raise ExportProblem(_DOCX_CAPACITY_MESSAGE)


def _paragraph_xml(block: ExportBlock) -> str:
    runs: list[str] = []
    lines = block.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for index, line in enumerate(lines):
        if index:
            runs.append(_DOCX_BREAK_RUN)
        for part_index, part in enumerate(line.split("\t")):
            if part_index:
                runs.append(_DOCX_TAB_RUN)
            runs.append(
                _DOCX_TEXT_RUN_OPEN
                + _xml_text(part)
                + _DOCX_TEXT_RUN_CLOSE
            )
    return _paragraph_open(block) + "".join(runs) + "</w:p>"


def blocks_to_docx(
    blocks: Sequence[ExportBlock], *, title: str, created_at: str
) -> bytes:
    total = sum(len(block.text) for block in blocks)
    if total > MAX_EXPORT_TEXT_CHARS:
        raise ExportProblem(
            "This export is too large to prepare at once. Export the conversations individually."
        )
    normalized = (
        presentation_text(title) != title
        or presentation_text(created_at) != created_at
        or any(presentation_text(block.text) != block.text for block in blocks)
    )
    notices: list[ExportBlock] = []
    if normalized:
        notices.append(ExportBlock(_TEXT_PRESENTATION_NOTICE, "note"))
    if any("\r" in block.text for block in blocks):
        notices.append(ExportBlock(_DOCX_LINE_ENDING_NOTICE, "note"))
    if notices:
        if total + sum(len(notice.text) for notice in notices) > MAX_EXPORT_TEXT_CHARS:
            raise ExportProblem(
                "This export is too large to prepare at once. Export the conversations individually."
            )
        blocks = (*blocks, *notices)
    # Larger title glyphs can consume an implicit half-inch tab stop in Word
    # readers. Explicit one-inch stops keep title word boundaries visible.
    styles = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:sz w:val="22"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Subtitle"/><w:pPr><w:tabs><w:tab w:val="left" w:pos="1440"/><w:tab w:val="left" w:pos="2880"/><w:tab w:val="left" w:pos="4320"/><w:tab w:val="left" w:pos="5760"/><w:tab w:val="left" w:pos="7200"/><w:tab w:val="left" w:pos="8640"/><w:tab w:val="left" w:pos="10080"/></w:tabs></w:pPr><w:rPr><w:b/><w:color w:val="0A1630"/><w:sz w:val="38"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:rPr><w:color w:val="46566E"/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="280" w:after="100"/></w:pPr><w:rPr><w:b/><w:color w:val="0A1630"/><w:sz w:val="27"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="420" w:hanging="240"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Citation"><w:name w:val="Citation"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="420"/><w:spacing w:after="80"/></w:pPr><w:rPr><w:color w:val="1C4A82"/><w:sz w:val="19"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Note"><w:name w:val="Note"/><w:basedOn w:val="Normal"/><w:rPr><w:i/><w:color w:val="6A554B"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Metadata"><w:name w:val="Metadata"/><w:basedOn w:val="Normal"/><w:rPr><w:color w:val="687487"/><w:sz w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="Footer"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="300"/></w:pPr><w:rPr><w:i/><w:color w:val="687487"/><w:sz w:val="18"/></w:rPr></w:style>
</w:styles>"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""
    package_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""
    document_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
    core_template = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<dc:title>{title}</dc:title><dc:creator>{creator}</dc:creator>
<dcterms:created xsi:type="dcterms:W3CDTF">{created_at}</dcterms:created>
</cp:coreProperties>"""
    fixed_parts = (
        content_types, package_rels, document_rels, styles,
        core_template.format(title="", creator="", created_at=""),
        _DOCX_DOCUMENT_OPEN, _DOCX_DOCUMENT_CLOSE,
    )
    _check_docx_capacity(
        blocks, title=title, created_at=created_at,
        fixed_xml_bytes=sum(len(part.encode("utf-8")) for part in fixed_parts),
    )
    document = (_DOCX_DOCUMENT_OPEN + "".join(_paragraph_xml(block) for block in blocks)
                + _DOCX_DOCUMENT_CLOSE)
    core = core_template.format(
        title=_xml_text(title), creator=_xml_text(PRODUCT_NAME), created_at=_xml_text(created_at),
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", package_rels)
        archive.writestr("docProps/core.xml", core)
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", styles)
        archive.writestr("word/_rels/document.xml.rels", document_rels)
    return output.getvalue()


def _artifact(
    blocks: Sequence[ExportBlock], *, stem: str, format_name: str, created_at: str
) -> ExportArtifact:
    if format_name == "markdown":
        return ExportArtifact(blocks_to_markdown(blocks), MARKDOWN_MEDIA_TYPE, stem + ".md")
    if format_name == "docx":
        return ExportArtifact(
            blocks_to_docx(blocks, title=blocks[0].text, created_at=created_at),
            DOCX_MEDIA_TYPE,
            stem + ".docx",
        )
    raise ExportProblem("Choose Word or Markdown for this export.")


def _export_presentation_text(text: str) -> str:
    text = presentation_text(text)
    return ''.join(' ' if unicodedata.category(c) == 'Cf' or c in '\u2028\u2029' else c for c in text)


def safe(value):
    # Use the notebook presentation/control policy before inspecting formula
    # prefixes. Format characters and Unicode line separators cannot hide them.
    text = _export_presentation_text(str(value or ''))
    text = _csv_safe(text)
    probe = unicodedata.normalize('NFKC', text).replace('\u2212', '-').lstrip()
    return "'" + text if probe.startswith(('=', '+', '-', '@', '|', '%')) else text


def _md_escape(text: str) -> str:
    value = html.escape(_export_presentation_text(text), quote=False)
    for character in ('\\', '`', '*', '_', '[', ']', '(', ')', '#', '|', '!', '~', '='):
        value = value.replace(character, '\\' + character)
    value = value.replace('—', '&#8212;').replace('·', '&#183;')
    value = re.sub(r'^([-+]|[0-9]{1,9}[.)])',
                   lambda match: match[0][:-1] + '\\' + match[0][-1], value)
    return re.sub(r'^[ \t]+', lambda match: ''.join(f'&#{ord(c)};' for c in match[0]), value)


def _md_single_line(text: str) -> str:
    return _md_escape(_export_presentation_text(text).rstrip())


def md_inline(text: object) -> str:
    value = re.sub(r'\r\n|[\n\r\u2028\u2029]', ' ', '' if text is None else str(text))
    return _md_single_line(value)


def md_block_quoted(text: object) -> str:
    value = re.sub(r'\r\n|[\r\u2028\u2029]', '\n', '' if text is None else str(text))
    return '\n'.join('> ' + _md_single_line(line) for line in value.split('\n'))
