"""Deterministic, bounded extractors for images, email, and spreadsheets."""
from __future__ import annotations

import csv
import os
import re
import subprocess
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath

from .archive_parts import office_parts
from .discovery_formats import DOCX_MEDIA_TYPE, XLSX_MEDIA_TYPE
from .office_layers import OFFICE_REL_NS, PACKAGE_REL_NS, SPREADSHEET_NS
from .tiff_codec import MAX_IMAGE_DIMENSION, MAX_IMAGE_FRAMES, MAX_IMAGE_PIXELS, MAX_TIFF_BYTES
from .tiff_pages import read_pages

MAX_EXTRACTED_CHARS = 5_000_000
MAX_EMAIL_PARTS = 500
MAX_EMAIL_BODY_BYTES = 10 * 1024 * 1024
EMAIL_COVERAGE_NOTICE = (
    "Email searches use extracted message text. Attachment contents are not fully "
    "searched; review any attachments separately."
)
MAX_TEXT_CONTAINER_BYTES = 25 * 1024 * 1024
MAX_SHEETS = 200
MAX_ROWS = 100_000
MAX_CELLS = 2_000_000
MAX_COLUMNS = 2_000
ROWS_PER_SECTION = 100


@dataclass(frozen=True)
class ExtractedSection:
    number: int
    label: str
    text: str


class _HtmlText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.parts.append(data.strip())

    def handle_starttag(self, tag: str, _attrs) -> None:
        if tag.casefold() in {"br", "p", "div", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def text(self) -> str:
        return " ".join(self.parts).replace(" \n ", "\n").strip()


def _bounded_text(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(normalized) > MAX_EXTRACTED_CHARS:
        raise ValueError("The extracted content exceeds the supported review limit.")
    return normalized


def extract_image(path: Path, media_type: str) -> tuple[tuple[ExtractedSection, ...], int]:
    if media_type == "image/tiff":
        with path.open("rb") as stream:
            pages = read_pages(stream.read(MAX_TIFF_BYTES + 1))
        sections = tuple(ExtractedSection(page["page"], f"Frame {page['page']} · OCR", page["ocr"])
                         for page in pages if "ocr" in page)
        return sections, len(pages)
    expected = {
        "image/jpeg": {"JPEG", "JPG"},
        "image/png": {"PNG"},
    }.get(media_type)
    if expected is None:
        raise ValueError("That image format is not supported.")
    from .local_tools import resolve_binary, safe_subprocess_env

    environment = safe_subprocess_env(extra={
        "MAGICK_MEMORY_LIMIT": "256MiB",
        "MAGICK_MAP_LIMIT": "512MiB",
        "MAGICK_DISK_LIMIT": "1GiB",
        "MAGICK_THREAD_LIMIT": "1",
    })
    identify_bin = resolve_binary("identify") or "/usr/bin/identify"
    tesseract_bin = resolve_binary("tesseract") or "/usr/bin/tesseract"
    frames = []
    pixels = 0
    try:
        identified = subprocess.run(
            [identify_bin, "-ping", "-format", "%m\t%w\t%h\\n", str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=20,
            env=environment,
        )
    except FileNotFoundError:
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(path) as img:
                fmt = (img.format or "").upper()
                if fmt not in expected:
                    raise ValueError("That image does not match its filename or is too large.")
                n_frames = min(getattr(img, "n_frames", 1), MAX_IMAGE_FRAMES + 1)
                for idx in range(n_frames):
                    img.seek(idx)
                    width, height = img.size
                    if not 0 < width <= MAX_IMAGE_DIMENSION or not 0 < height <= MAX_IMAGE_DIMENSION:
                        raise ValueError("That image does not match its filename or is too large.")
                    pixels += width * height
                    frames.append((width, height))
        except Image.DecompressionBombError as exc:
            raise ValueError("That image contains too many pixels or frames for safe review.") from exc
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("That image is damaged or malformed.") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("The image could not be inspected safely.") from exc
    else:
        if identified.returncode != 0 or len(identified.stdout) > 64 * 1024:
            raise ValueError("That image is damaged or malformed.")
        try:
            for line in identified.stdout.decode("ascii").splitlines():
                image_format, width_text, height_text = line.split("\t")
                width, height = int(width_text), int(height_text)
                if image_format.upper() not in expected:
                    raise ValueError
                if not 0 < width <= MAX_IMAGE_DIMENSION or not 0 < height <= MAX_IMAGE_DIMENSION:
                    raise ValueError
                pixels += width * height
                frames.append((width, height))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("That image does not match its filename or is too large.") from exc
    if not frames or len(frames) > MAX_IMAGE_FRAMES or pixels > MAX_IMAGE_PIXELS:
        raise ValueError("That image contains too many pixels or frames for safe review.")
    language = os.getenv("CASE_INTELLIGENCE_OCR_LANGUAGE", "eng").strip()
    if not re.fullmatch(r"[A-Za-z0-9_+-]{1,40}", language):
        language = "eng"
    try:
        recognized = subprocess.run(
            [tesseract_bin, str(path), "stdout", "-l", language, "--psm", "3"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=120,
            env=safe_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Image text recognition did not finish safely.") from exc
    if recognized.returncode != 0 or len(recognized.stdout) > MAX_EXTRACTED_CHARS * 4:
        raise ValueError("Image text recognition could not read this image.")
    text = _bounded_text(recognized.stdout.decode("utf-8", errors="replace"))
    sections = (ExtractedSection(1, "Recognized image text", text),) if text else ()
    return sections, len(frames)


def _decoded_email_part(part) -> str:
    raw = part.get_payload(decode=True) or b""
    if part.defects:
        raise ValueError("That email is damaged or malformed.")
    if len(raw) > MAX_EMAIL_BODY_BYTES:
        raise ValueError("The email body exceeds the supported review limit.")
    charset = (part.get_content_charset() or "utf-8").casefold()
    if charset not in {"utf-8", "us-ascii", "ascii", "iso-8859-1", "windows-1252"}:
        charset = "utf-8"
    return raw.decode(charset, errors="replace")


def _email_content_id(value: object) -> str:
    """Remove surrounding RFC comment/folding whitespace without changing an ID."""
    output: list[str] = []
    depth = 0
    escaped = False
    inside = quoted = literal = False
    for char in str(value):
        if depth:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            continue
        if not inside:
            if char.isspace():
                continue
            if char == "(":
                depth = 1
                continue
            if char == "<":
                inside = True
            output.append(char)
            continue
        output.append(char)
        if escaped:
            escaped = False
        elif char == "\\" and (quoted or literal):
            escaped = True
        elif char == '"' and not literal:
            quoted = not quoted
        elif char == "[" and not quoted:
            literal = True
        elif char == "]" and not quoted:
            literal = False
        elif char == ">" and not quoted and not literal:
            inside = False
    if depth or inside:
        raise ValueError("That email has a missing or ambiguous message body.")
    return "".join(output)


def extract_email(path: Path) -> tuple[ExtractedSection, ...]:
    if path.stat().st_size > MAX_TEXT_CONTAINER_BYTES:
        raise ValueError("The email exceeds the supported review limit.")
    raw = path.read_bytes()
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception as exc:
        raise ValueError("That email is damaged or malformed.") from exc
    pending = [message]
    part_count = 0
    while pending:
        part = pending.pop()
        part_count += 1
        if part_count > MAX_EMAIL_PARTS:
            raise ValueError("That email contains too many MIME parts.")
        if part.defects:
            raise ValueError("That email is damaged or malformed.")
        # Structured MIME headers are parsed lazily and keep their own defects.
        # A malformed Content-Type can otherwise fall back to text/plain and
        # turn an attached message into apparent parent body text.
        for name in ("Content-Type", "Content-Disposition", "Content-Transfer-Encoding", "Content-ID"):
            headers = part.get_all(name, [])
            if len(headers) > 1 or any(header.defects for header in headers):
                raise ValueError("That email is damaged or malformed.")
        if part.is_multipart():
            pending.extend(part.get_payload())
    header_lines = []
    for label in ("From", "To", "Cc", "Date", "Subject", "Message-ID", "In-Reply-To", "References"):
        value = " ".join(str(message.get(label, "")).split())
        if value:
            header_lines.append(f"{label}: {value[:20_000]}")
    plain: list[str] = []
    rich: list[str] = []
    attachments: list[str] = []
    used = 0
    # Walk the body tree explicitly. A generic MIME walk enters attached
    # messages and multipart attachments, mixing their text into parent evidence.
    pending = [(message, "body")]
    while pending:
        part, role = pending.pop()
        disposition = (part.get_content_disposition() or "").casefold()
        supplied_filename = part.get_filename()
        filename = " ".join((supplied_filename or "").split())[:240]
        media_type = part.get_content_type()
        report_data = role == "report_data"
        attachment = role == "resource" or (part is not message and (
            ((disposition == "attachment" or supplied_filename is not None) and role != "related_root") or
            (part.get_content_maintype() == "message" and not report_data) or
            (not report_data and not part.is_multipart()
                and media_type not in {"text/plain", "text/html"})
        ))
        if attachment:
            attachments.append(
                f"Attachment: {filename or 'unnamed'} ({media_type})"
            )
            continue
        if report_data:
            # The matching second multipart/report part is machine metadata,
            # not an unnamed attachment. Keep the human-readable report body;
            # machine fields remain outside the current text extraction scope.
            continue
        if part.is_multipart():
            children = part.get_payload()
            if media_type == "multipart/related":
                start_id = part.get_param("start")
                normalized_start = _email_content_id(start_id) if start_id is not None else None
                if normalized_start is not None and not normalized_start:
                    raise ValueError("That email has a missing or ambiguous message body.")
                roots = [child for child in children
                    if _email_content_id(child.get("Content-ID", "")) == normalized_start] if normalized_start is not None else children[:1]
                if len(roots) != 1:
                    raise ValueError("That email has a missing or ambiguous message body.")
                pending.extend((child, "related_root" if child is roots[0] else "resource")
                    for child in reversed(children))
            elif media_type == "multipart/report":
                report_type = str(part.get_param("report-type") or "").strip().casefold()
                pending.extend((child, "report_data" if index == 1
                    and child.get_content_maintype() == "message"
                    and child.get_content_subtype().casefold() == report_type else "body")
                    for index, child in reversed(tuple(enumerate(children))))
            else:
                pending.extend((child, "body") for child in reversed(children))
            continue
        if media_type not in {"text/plain", "text/html"}:
            continue
        value = _decoded_email_part(part)
        used += len(value.encode("utf-8"))
        if used > MAX_EMAIL_BODY_BYTES:
            raise ValueError("The email body exceeds the supported review limit.")
        if media_type == "text/plain":
            plain.append(value)
        else:
            parser = _HtmlText()
            parser.feed(value)
            rich.append(parser.text())
    body = "\n\n".join(plain or rich)
    sections: list[ExtractedSection] = []
    if attachments:
        attachments.append(
            "Attachment contents were not processed or searched as part of the parent message. "
            "Supported files can appear as separate search leads. Review attachments separately."
        )
    metadata = "\n".join((*header_lines, *attachments)).strip()
    if metadata:
        sections.append(ExtractedSection(1, "Email headers", _bounded_text(metadata)))
    lines = body.splitlines()
    for start in range(0, len(lines), 100):
        text = _bounded_text("\n".join(lines[start : start + 100]))
        if text:
            sections.append(
                ExtractedSection(
                    len(sections) + 1,
                    f"Email body lines {start + 1}–{min(start + 100, len(lines))}",
                    text,
                )
            )
    if not sections:
        raise ValueError("The email contains no reviewable headers or body text.")
    return tuple(sections)


@dataclass(frozen=True)
class ExtractedEmailAttachment:
    filename: str
    media_type: str
    sections: tuple[ExtractedSection, ...]
    part_index: int = 0


@dataclass(frozen=True)
class UnsearchedEmailAttachment:
    filename: str
    media_type: str
    reason: str
    part_index: int = 0


@dataclass(frozen=True)
class EmailAttachmentExtraction:
    attachments: tuple[ExtractedEmailAttachment, ...]
    unsearched: tuple[UnsearchedEmailAttachment, ...]


_EXTRACTABLE_ATTACHMENT_TYPES: dict[str, str] = {
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".pdf": "application/pdf",
    ".docx": DOCX_MEDIA_TYPE,
    ".xlsx": XLSX_MEDIA_TYPE,
}
_EXTRACTABLE_MIME_TO_SUFFIX: dict[str, str] = {
    "text/plain": ".txt",
    "text/csv": ".csv",
    "text/tab-separated-values": ".tsv",
    "application/pdf": ".pdf",
    DOCX_MEDIA_TYPE: ".docx",
    XLSX_MEDIA_TYPE: ".xlsx",
}


def _extract_pdf_attachment_sections(path: Path) -> tuple[tuple[ExtractedSection, ...], str]:
    import json
    import math
    import sys

    try:
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("pdf_extract_helper.py")), str(path)],
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise ValueError("PDF attachment text extraction timed out or could not run.") from exc
    if completed.returncode != 0 or len(completed.stdout) > 16 * 1024 * 1024:
        raise ValueError("PDF attachment could not be extracted.")
    payload = json.loads(completed.stdout.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("PDF attachment is damaged, encrypted, or exceeds limits.")
    pages = payload.get("pages")
    if not isinstance(pages, list):
        raise ValueError("PDF attachment returned invalid pages.")
    sections: list[ExtractedSection] = []
    image_warning_pages: list[int] = []
    for idx, item in enumerate(pages, 1):
        if not isinstance(item, dict):
            continue
        num = int(item.get("page_number") or idx)
        text = _bounded_text(str(item.get("text") or ""))
        image_coverage = item.get("image_coverage")
        image_evidence_known = item.get("image_evidence_known")
        known = type(image_evidence_known) is bool and image_evidence_known
        cov_valid = (
            type(image_coverage) in (int, float)
            and math.isfinite(float(image_coverage))
            and 0.0 <= float(image_coverage) <= 1.0
        )
        # Match pilot_uploads.py threshold: >= 10% painted image area or unknown image evidence
        # means image-based text may exist outside native PDF extraction.
        if (not known) or (not cov_valid) or float(image_coverage) >= 0.10 or (not text):
            image_warning_pages.append(num)
        if text:
            sections.append(ExtractedSection(num, f"Page {num}", text))
    if not sections:
        if image_warning_pages:
            raise ValueError("PDF attachment contains scanned or image-only pages without extractable text.")
        raise ValueError("PDF attachment contains no extractable text.")
    warning = ""
    if image_warning_pages:
        shown = ", ".join(str(p) for p in image_warning_pages[:10])
        if len(image_warning_pages) > 10:
            shown = f"{shown}, ..."
        warning = (
            "PDF attachment contains scanned or image-based content not searched "
            f"(OCR not run on email PDF attachments; pages: {shown})."
        )
    return tuple(sections), warning


def _extract_attachment_bytes(filename: str, media_type: str, raw: bytes) -> tuple[tuple[ExtractedSection, ...], str]:
    import tempfile

    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.casefold()
    resolved_suffix = suffix if suffix in _EXTRACTABLE_ATTACHMENT_TYPES else _EXTRACTABLE_MIME_TO_SUFFIX.get(media_type, "")
    if not resolved_suffix:
        raise ValueError("Unsupported attachment format.")
    if len(raw) > MAX_EMAIL_BODY_BYTES:
        raise ValueError("Attachment exceeds the supported review size limit.")
    if resolved_suffix == ".txt":
        if b"\x00" in raw or raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ValueError("Text attachment contains binary or non-UTF-8 content.")
        try:
            decoded = raw.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Text attachment is not valid UTF-8.") from exc
        lines = decoded.splitlines()
        sections: list[ExtractedSection] = []
        for start in range(0, len(lines), 100):
            text = _bounded_text("\n".join(lines[start : start + 100]))
            if text:
                sections.append(
                    ExtractedSection(
                        len(sections) + 1,
                        f"Lines {start + 1}–{min(start + 100, len(lines))}",
                        text,
                    )
                )
        if not sections:
            raise ValueError("Text attachment contains no searchable text.")
        return tuple(sections), ""
    with tempfile.TemporaryDirectory(prefix="ci-eml-att-") as tmp_dir:
        staged = Path(tmp_dir) / f"attachment{resolved_suffix}"
        staged.write_bytes(raw)
        if resolved_suffix == ".csv":
            return extract_delimited(staged, ","), ""
        if resolved_suffix == ".tsv":
            return extract_delimited(staged, "\t"), ""
        if resolved_suffix == ".xlsx":
            return extract_xlsx(staged), ""
        if resolved_suffix == ".docx":
            from .docx_extract import extract_docx_sections

            doc_sections = extract_docx_sections(staged)
            if not doc_sections:
                raise ValueError("DOCX attachment contains no searchable text.")
            return tuple(
                ExtractedSection(sec.section_number, f"Section {sec.section_number}", _bounded_text(sec.text))
                for sec in doc_sections
                if sec.text.strip()
            ), ""
        if resolved_suffix == ".pdf":
            return _extract_pdf_attachment_sections(staged)
    raise ValueError("Unsupported attachment format.")


def _header_params_strictly_simple(value: str | None) -> bool:
    if not value:
        return True
    if "*" in value or "\\" in value or "(" in value or ")" in value or "=?" in value:
        return False
    # Split on ';' outside quotes: if quotes are unbalanced or any param has
    # unquoted spaces/specials, fail closed to policy.default.
    if value.count('"') % 2 != 0:
        return False
    parts = value.split(";")
    if not parts[0].strip() or any(ch.isspace() for ch in parts[0].strip()):
        return False
    for param in parts[1:]:
        stripped = param.strip()
        if not stripped:
            continue
        if "=" not in stripped:
            return False
        key, val = stripped.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            return False
        if val.startswith('"'):
            if not (len(val) >= 2 and val.endswith('"') and val.count('"') == 2):
                return False
        elif not re.fullmatch(r"[A-Za-z0-9._+-]+", val):
            return False
    return True


def _compat32_safe_for_attachments(message) -> bool:
    stack = [message]
    seen = 0
    while stack:
        part = stack.pop()
        seen += 1
        if seen > MAX_EMAIL_PARTS:
            return False
        if part.defects:
            return False
        media_type = (part.get_content_type() or "").casefold()
        if media_type in {"multipart/related", "multipart/report"}:
            return False
        for header_name in ("Content-Type", "Content-Disposition"):
            headers = part.get_all(header_name) or ()
            if len(headers) > 1:
                return False
            for raw_hdr in headers:
                if not _header_params_strictly_simple(" ".join(str(raw_hdr).split())):
                    return False
        if part.is_multipart():
            stack.extend(part.get_payload())
    return True


def _parse_email_bytes(raw: bytes):
    use_compat32 = raw.isascii() and b"=?" not in raw and b"*=" not in raw
    if use_compat32:
        message = BytesParser(policy=policy.compat32).parsebytes(raw)
        if _compat32_safe_for_attachments(message):
            return message
    return BytesParser(policy=policy.default).parsebytes(raw)


def extract_email_attachments(path: Path) -> EmailAttachmentExtraction:
    """Extract named document attachments separately from parent email text.

    Parent email boundaries in ``extract_email`` remain unchanged. Encapsulated
    ``message/*`` parts, inline ``multipart/related`` resources, and unnamed
    binary parts are never mixed into search and are returned in ``unsearched``.
    """
    if path.stat().st_size > MAX_TEXT_CONTAINER_BYTES:
        raise ValueError("The email exceeds the supported review limit.")
    raw = path.read_bytes()
    try:
        message = _parse_email_bytes(raw)
    except Exception as exc:
        raise ValueError("That email is damaged or malformed.") from exc
    pending_check = [message]
    part_count = 0
    while pending_check:
        part = pending_check.pop()
        part_count += 1
        if part_count > MAX_EMAIL_PARTS:
            raise ValueError("That email contains too many MIME parts.")
        if part.defects:
            raise ValueError("That email is damaged or malformed.")
        if part.is_multipart():
            pending_check.extend(part.get_payload())

    extracted: list[ExtractedEmailAttachment] = []
    unsearched: list[UnsearchedEmailAttachment] = []
    total_att_bytes = 0
    att_part_index = 0
    pending: list[tuple[object, str]] = [(message, "body")]
    while pending:
        part, role = pending.pop()
        disposition = (part.get_content_disposition() or "").casefold()
        supplied_filename = part.get_filename()
        filename = " ".join((supplied_filename or "").split())[:240]
        media_type = part.get_content_type().casefold()
        report_data = role == "report_data"
        is_attachment = role == "resource" or (part is not message and (
            ((disposition == "attachment" or supplied_filename is not None) and role != "related_root") or
            (part.get_content_maintype() == "message" and not report_data) or
            (not report_data and not part.is_multipart()
                and media_type not in {"text/plain", "text/html"})
        ))
        if is_attachment:
            att_part_index += 1
            display_name = filename or "unnamed"
            if role == "resource" or part.get_content_maintype() == "message" or part.is_multipart() or not filename:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, "Embedded resource, nested message, or unnamed part not extracted.",
                    part_index=att_part_index,
                ))
                continue
            suffix = PurePosixPath(filename.replace("\\", "/")).suffix.casefold()
            if suffix not in _EXTRACTABLE_ATTACHMENT_TYPES and media_type not in _EXTRACTABLE_MIME_TO_SUFFIX:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, f"Unsupported attachment format ({media_type}).",
                    part_index=att_part_index,
                ))
                continue
            payload_bytes = part.get_payload(decode=True)
            if payload_bytes is None:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, "Attachment payload could not be decoded.",
                    part_index=att_part_index,
                ))
                continue
            total_att_bytes += len(payload_bytes)
            if total_att_bytes > MAX_TEXT_CONTAINER_BYTES:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, "Attachment total exceeds the supported review size limit.",
                    part_index=att_part_index,
                ))
                continue
            try:
                att_sections, att_warning = _extract_attachment_bytes(display_name, media_type, payload_bytes)
            except ValueError as exc:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, str(exc), part_index=att_part_index,
                ))
                continue
            extracted.append(ExtractedEmailAttachment(
                display_name, media_type, att_sections, part_index=att_part_index,
            ))
            if att_warning:
                unsearched.append(UnsearchedEmailAttachment(
                    display_name, media_type, att_warning, part_index=att_part_index,
                ))
            continue
        if report_data:
            continue
        if part.is_multipart():
            children = part.get_payload()
            if media_type == "multipart/related":
                start_id = part.get_param("start")
                normalized_start = _email_content_id(start_id) if start_id is not None else None
                if normalized_start is not None and not normalized_start:
                    continue
                roots = [child for child in children
                    if _email_content_id(child.get("Content-ID", "")) == normalized_start] if normalized_start is not None else children[:1]
                if len(roots) != 1:
                    continue
                pending.extend((child, "related_root" if child is roots[0] else "resource")
                    for child in reversed(children))
            elif media_type == "multipart/report":
                report_type = str(part.get_param("report-type") or "").strip().casefold()
                pending.extend((child, "report_data" if index == 1
                    and child.get_content_maintype() == "message"
                    and child.get_content_subtype().casefold() == report_type else "body")
                    for index, child in reversed(tuple(enumerate(children))))
            else:
                pending.extend((child, "body") for child in reversed(children))
    return EmailAttachmentExtraction(tuple(extracted), tuple(unsearched))


def _cell_text(value: object) -> str:
    text = " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())
    if len(text) > 100_000:
        raise ValueError("A spreadsheet cell exceeds the supported review limit.")
    return text


def _tabular_sections(rows, label: str) -> tuple[ExtractedSection, ...]:
    sections: list[ExtractedSection] = []
    block: list[str] = []
    start = 1
    row_count = 0
    cell_count = 0
    total_chars = 0
    for row in rows:
        row_count += 1
        if row_count > MAX_ROWS:
            raise ValueError("The spreadsheet contains too many rows.")
        values = tuple(_cell_text(value) for value in row)
        if len(values) > MAX_COLUMNS:
            raise ValueError("The spreadsheet contains too many columns.")
        cell_count += len(values)
        if cell_count > MAX_CELLS:
            raise ValueError("The spreadsheet contains too many cells.")
        line = " | ".join(f"{index + 1}: {value}" for index, value in enumerate(values) if value)
        if line:
            total_chars += len(line)
            if total_chars > MAX_EXTRACTED_CHARS:
                raise ValueError("The spreadsheet text exceeds the supported review limit.")
            block.append(f"Row {row_count}: {line}")
        if row_count % ROWS_PER_SECTION == 0:
            if block:
                sections.append(
                    ExtractedSection(
                        len(sections) + 1,
                        f"{label}, rows {start}–{row_count}",
                        "\n".join(block),
                    )
                )
            block = []
            start = row_count + 1
    if block:
        sections.append(
            ExtractedSection(
                len(sections) + 1,
                f"{label}, rows {start}–{row_count}",
                "\n".join(block),
            )
        )
    if not sections:
        raise ValueError("The spreadsheet contains no reviewable cell values.")
    return tuple(sections)


def extract_delimited(path: Path, delimiter: str) -> tuple[ExtractedSection, ...]:
    if path.stat().st_size > MAX_TEXT_CONTAINER_BYTES:
        raise ValueError("The spreadsheet exceeds the supported review limit.")
    raw = path.read_bytes()
    if b"\x00" in raw or raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError("Delimited spreadsheets must be valid UTF-8 text.")
    try:
        value = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("Delimited spreadsheets must be valid UTF-8 text.") from exc
    try:
        rows = csv.reader(StringIO(value), delimiter=delimiter, strict=True)
        return _tabular_sections(rows, "Delimited table")
    except csv.Error as exc:
        raise ValueError("That delimited spreadsheet is malformed.") from exc


def column_index(name: str) -> int:
    column = 0
    for character in name.upper():
        column = column * 26 + ord(character) - 64
    if not 0 < column <= MAX_COLUMNS:
        raise ValueError("Unsupported spreadsheet column")
    return column - 1


def xlsx_sheets(raw: bytes):
    """Return sheet labels, cells and their physical worksheet row numbers."""
    with office_parts(raw) as package:
        members = package.members
        namespace = "{" + SPREADSHEET_NS + "}"
        relationships_ns = "{" + OFFICE_REL_NS + "}"
        package_ns = "{" + PACKAGE_REL_NS + "}"
        shared: list[str] = []
        if "xl/sharedStrings.xml" in members:
            root = package.xml("xl/sharedStrings.xml")
            for item in root.findall(f"{namespace}si"):
                shared.append(_cell_text("".join(item.itertext())))
                if len(shared) > MAX_CELLS:
                    raise ValueError("The spreadsheet contains too many shared values.")
        workbook = package.xml("xl/workbook.xml")
        relations = package.xml("xl/_rels/workbook.xml.rels")
        targets = {}
        for relation in relations.findall(f"{package_ns}Relationship"):
            key = relation.get("Id", "")
            if not key or key in targets or relation.get("TargetMode", "Internal") != "Internal":
                raise ValueError("External or ambiguous workbook relationship.")
            targets[key] = relation.get("Target", "")
        sheets = workbook.findall(f".//{namespace}sheet")
        if not sheets or len(sheets) > MAX_SHEETS:
            raise ValueError("The spreadsheet contains no sheets or too many sheets.")
        total_rows = 0
        total_cells = 0
        total_chars = 0
        labels, parts = set(), set()
        parsed_sheets: list[tuple[str, list[tuple[list[tuple[str, str]], int]]]] = []
        for sheet in sheets:
            label = _cell_text(sheet.attrib.get("name", "Sheet")) or "Sheet"
            relation_id = sheet.attrib.get(f"{relationships_ns}id", "")
            target = targets.get(relation_id, "")
            target_path = PurePosixPath("xl") / target
            normalized = target.lstrip("/") if target.startswith("/") else str(target_path)
            if (".." in PurePosixPath(normalized).parts or normalized not in members
                    or label.casefold() in labels or normalized in parts):
                raise ValueError("The spreadsheet references an unsafe worksheet.")
            labels.add(label.casefold())
            parts.add(normalized)
            root = package.xml(normalized)
            if root.tag != f"{namespace}worksheet":
                raise ValueError("Missing worksheet data.")
            sheet_rows: list[tuple[list[tuple[str, str]], int]] = []
            sheet_row = 0
            for row in root.findall(f"{namespace}sheetData/{namespace}row"):
                current = row.get("r", str(sheet_row + 1))
                if not re.fullmatch(r"[1-9][0-9]{0,6}", current) or not sheet_row < int(current) <= 1048576:
                    raise ValueError("Invalid or duplicate worksheet row.")
                sheet_row = int(current)
                total_rows += 1
                if total_rows > MAX_ROWS:
                    raise ValueError("The spreadsheet contains too many rows.")
                cells: list[tuple[str, str]] = []
                coordinates = set()
                for cell in row.findall(f"{namespace}c"):
                    total_cells += 1
                    if total_cells > MAX_CELLS:
                        raise ValueError("The spreadsheet contains too many cells.")
                    coordinate = cell.get("r", "").upper()
                    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", coordinate)
                    if not match or match[2] != current or coordinate in coordinates:
                        raise ValueError("Invalid or inconsistent cell coordinate.")
                    column_index(match[1])
                    coordinates.add(coordinate)
                    cell_type = cell.attrib.get("t", "")
                    formula_node = cell.find(f"{namespace}f")
                    value_node = cell.find(f"{namespace}v")
                    inline = cell.find(f"{namespace}is")
                    value = ""
                    if formula_node is not None:
                        value = "=" + _cell_text(formula_node.text)
                        if value_node is not None and value_node.text:
                            value += " [cached: " + _cell_text(value_node.text) + "]"
                    elif cell_type == "s" and value_node is not None:
                        try:
                            index_text = (value_node.text or "").strip(" \t\r\n")
                            if re.fullmatch(r"[+-]?[0-9]+", index_text) is None:
                                raise ValueError("shared index is not an ASCII decimal integer")
                            shared_index = int(index_text)
                            if not 0 <= shared_index < len(shared):
                                raise ValueError("shared index outside table")
                            value = shared[shared_index]
                        except (ValueError, IndexError) as exc:
                            raise ValueError("The spreadsheet has an invalid shared value.") from exc
                    elif cell_type == "inlineStr" and inline is not None:
                        value = _cell_text("".join(inline.itertext()))
                    elif value_node is not None:
                        value = _cell_text(value_node.text)
                    if value:
                        total_chars += len(value) + len(coordinate)
                        if total_chars > MAX_EXTRACTED_CHARS:
                            raise ValueError("The spreadsheet text exceeds the supported review limit.")
                        cells.append((coordinate, value))
                sheet_rows.append((cells, sheet_row))
            parsed_sheets.append((label, sheet_rows))
        return parsed_sheets


def _spreadsheet_bytes(path: Path | BytesIO):
    if isinstance(path, BytesIO):
        raw = path.getvalue()
    else:
        with path.open("rb") as source:
            raw = source.read(MAX_TEXT_CONTAINER_BYTES + 1)
    if len(raw) > MAX_TEXT_CONTAINER_BYTES:
        raise ValueError("The spreadsheet exceeds the supported review limit.")
    return raw


def extract_xlsx(path: Path | BytesIO) -> tuple[ExtractedSection, ...]:
    parsed_sheets = xlsx_sheets(_spreadsheet_bytes(path))
    all_sections: list[ExtractedSection] = []
    total_chars = 0
    for label, sheet_rows in parsed_sheets:
        block: list[str] = []
        block_start = 1
        last_row = 0
        for cells, sheet_row in sheet_rows:
            last_row = sheet_row
            if cells:
                line = f"Row {sheet_row}: " + " | ".join(f"{coord}: {val}" for coord, val in cells)
                total_chars += len(line)
                if total_chars > MAX_EXTRACTED_CHARS:
                    raise ValueError("The spreadsheet text exceeds the supported review limit.")
                block.append(line)
            if sheet_row % ROWS_PER_SECTION == 0:
                if block:
                    all_sections.append(
                        ExtractedSection(
                            len(all_sections) + 1,
                            f"{label}, rows {block_start}–{sheet_row}",
                            "\n".join(block),
                        )
                    )
                block = []
                block_start = sheet_row + 1
        if block:
            all_sections.append(
                ExtractedSection(
                    len(all_sections) + 1,
                    f"{label}, rows {block_start}–{last_row}",
                    "\n".join(block),
                )
            )
    if not all_sections:
        raise ValueError("The spreadsheet contains no reviewable cell values.")
    return tuple(all_sections)


def extract_xlsx_structured(path: Path | BytesIO, *, sheet: str = "") -> tuple[str, list[str], list[tuple[dict[str, str], int]], int]:
    """Return (sheet_name, headers, [(row_dict, sheet_row), ...], header_row) directly from XLSX XML without delimiter re-parsing."""
    parsed_sheets = xlsx_sheets(_spreadsheet_bytes(path))
    names = [label for label, _ in parsed_sheets]
    requested = sheet.strip()
    if requested:
        chosen = [(label, srows) for label, srows in parsed_sheets if label.casefold() == requested.casefold()]
        if not chosen:
            raise ValueError(f"Worksheet {requested!r} not found (available: {', '.join(names)}).")
        chosen_name, sheet_rows = chosen[0]
    elif len(parsed_sheets) > 1:
        raise ValueError(f"Workbook contains multiple worksheets ({', '.join(names)}); specify 'sheet' to query one worksheet.")
    else:
        chosen_name, sheet_rows = parsed_sheets[0]
    col_re = re.compile(r"^([A-Za-z]+)\d+$")
    coord_headers: list[tuple[str, str]] | None = None
    header_row = 1
    rows: list[tuple[dict[str, str], int]] = []
    for cells, sheet_row in sheet_rows:
        if not cells:
            continue
        row_cells: dict[str, str] = {}
        for raw_coord, val in cells:
            cm = col_re.match(raw_coord)
            coord = cm.group(1).upper() if cm else raw_coord
            row_cells[coord] = val
        if coord_headers is None:
            header_row = sheet_row
            coord_headers = [(c, h) for c, h in row_cells.items() if h]
            seen_h: set[str] = set()
            dupes = [h for _, h in coord_headers if h.casefold() in seen_h or seen_h.add(h.casefold())]
            if dupes:
                raise ValueError(
                    f"Table contains duplicate column header(s): {', '.join(dict.fromkeys(dupes))}; disambiguate headers before querying."
                )
            continue
        rows.append(({col: row_cells.get(c, "") for c, col in coord_headers}, sheet_row))
    return chosen_name, [h for _, h in (coord_headers or [])], rows, header_row

