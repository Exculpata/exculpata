"""Accepted source types, upload errors and shared resource ceilings."""
from __future__ import annotations

from .discovery_formats import ARCHIVE_MEDIA_TYPES, MOBILE_MEDIA_TYPES, PPTX_MEDIA_TYPE
import re
from .source_admission import LOAD_FILE_MEDIA_TYPE, LOAD_FILE_SUFFIXES, LoadFileAdmissionError


MAX_FILES = 10
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_MEDIA_FILE_BYTES = 5 * 1024 * 1024 * 1024
MAX_REQUEST_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_SESSION_ITEMS = 2_000
# One browser selection may be admitted as several independently durable
# sessions so large productions do not require one unbounded control request.
MAX_UPLOAD_INTAKE_ITEMS = 10_000
MAX_UPLOAD_SESSION_BYTES = 5 * 1024 * 1024 * 1024
MAX_UPLOAD_CHUNK_BYTES = 2 * 1024 * 1024
# Raw multipart cap includes the accepted 100 MiB aggregate plus 1 MiB for
# boundaries and part headers. It is enforced before multipart parsing.
MAX_RAW_REQUEST_BYTES = MAX_REQUEST_BYTES + 1024 * 1024
CHUNK_BYTES = 1024 * 1024
MAX_DISPLAY_NAME_BYTES = 240
MAX_TEXT_CHARS = 5_000_000
MAX_TEXT_UTF8_BYTES = MAX_TEXT_CHARS * 4 + 3
MAX_TEXT_LINES = 100_000
MAX_TEXT_LINE_CHARS = 100_000
MAX_TEXT_CHUNKS = 5_000
TEXT_LINES_PER_CHUNK = 20
PDF_TIMEOUT_SECONDS = 15
MAX_PDF_PAGES = 500
MAX_PDF_PAGE_CHARS = 250_000
MAX_PDF_TOTAL_CHARS = 5_000_000
MAX_PDF_CHUNKS = 2_000
MAX_OCR_PAGES = 25
MAX_EXPANDED_OCR_PAGES = 500
MAX_OCR_RASTER_BYTES = 16 * 1024 * 1024
OCR_TIMEOUT_SECONDS = 20
# Tesseract word confidences (0-100) that separate a misoriented reading from
# a confident one. Retried orientations share one additional OCR timeout.
OCR_LOW_WORD_CONFIDENCE = 50
OCR_CONFIDENT_WORD = 80
OCR_REORIENT_LOW_SHARE = 0.25
OCR_REORIENT_DEGREES = (180, 90, 270)
MAX_OCR_TSV_BYTES = 16 * 1024 * 1024
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOCUMENT_MEDIA_TYPES = {
    **MOBILE_MEDIA_TYPES,
    **dict.fromkeys(LOAD_FILE_SUFFIXES, LOAD_FILE_MEDIA_TYPE),
    ".pdf": "application/pdf",
    ".docx": DOCX_MEDIA_TYPE,
    ".pptx": PPTX_MEDIA_TYPE,
    ".txt": "text/plain",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".eml": "message/rfc822",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
IMAGE_MEDIA_TYPES = {"image/jpeg", "image/png", "image/tiff"}
EMAIL_MEDIA_TYPES = {"message/rfc822"}
SPREADSHEET_MEDIA_TYPES = {
    "text/csv", "text/tab-separated-values",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
EXTENDED_SOURCE_SUFFIXES = {
    *LOAD_FILE_SUFFIXES, *ARCHIVE_MEDIA_TYPES, ".jpg", ".jpeg", ".png", ".tif", ".tiff",
    ".eml", ".csv", ".tsv", ".xlsx", ".pptx", *MOBILE_MEDIA_TYPES,
}
AUDIO_MEDIA_TYPES = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".opus": "audio/ogg",
}
VIDEO_MEDIA_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
                     ".mkv": "video/x-matroska"}
MEDIA_TYPES = {**AUDIO_MEDIA_TYPES, **VIDEO_MEDIA_TYPES}
_ALLOWED = {**DOCUMENT_MEDIA_TYPES, **MEDIA_TYPES, **ARCHIVE_MEDIA_TYPES}
_MEDIA_TYPE_ALIASES = {
    ".pptx": {"", PPTX_MEDIA_TYPE, "application/octet-stream"},
    ".xml": {"", "application/xml", "text/xml", "application/octet-stream"},
    ".html": {"", "text/html", "application/octet-stream"},
    ".sqlite": {"", "application/vnd.sqlite3", "application/x-sqlite3", "application/octet-stream"},
    ".zip": {"", "application/zip", "application/x-zip-compressed", "application/octet-stream"},
    ".gz": {"", "application/gzip", "application/x-gzip", "application/x-tar", "application/octet-stream"},
    ".bz2": {"", "application/x-bzip2", "application/x-tar", "application/octet-stream"},
    ".mbox": {"", "application/mbox", "application/octet-stream", "text/plain"},
    ".tar": {"", "application/x-tar", "application/tar", "application/octet-stream"},
    **{suffix: {"", LOAD_FILE_MEDIA_TYPE, "application/octet-stream"} for suffix in LOAD_FILE_SUFFIXES},
    ".wav": {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"},
    ".mp3": {"audio/mpeg", "audio/mp3"},
    ".m4a": {"audio/mp4", "audio/x-m4a", "video/mp4"},
    ".ogg": {"audio/ogg", "application/ogg"},
    ".opus": {"audio/ogg", "audio/opus", "application/ogg"},
    ".mp4": {"video/mp4", "audio/mp4"},
    ".mov": {"video/quicktime"},
    ".webm": {"video/webm", "audio/webm"},
    ".mkv": {"", "video/x-matroska", "audio/x-matroska", "application/octet-stream"},
    ".jpg": {"", "image/jpeg", "image/pjpeg"},
    ".jpeg": {"", "image/jpeg", "image/pjpeg"},
    ".png": {"", "image/png"},
    ".tif": {"", "image/tiff"},
    ".tiff": {"", "image/tiff"},
    ".eml": {"", "message/rfc822", "application/octet-stream"},
    ".csv": {"", "text/csv", "application/csv", "application/vnd.ms-excel", "text/plain"},
    ".tsv": {"", "text/tab-separated-values", "text/tsv", "text/plain"},
    ".xlsx": {
        "",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/octet-stream",
    },
}
_BIDI = {chr(value) for value in (*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x061C, 0x200E, 0x200F)}
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CLOCK$", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_STAGE_NAME = re.compile(r"^\.upload-[0-9a-f]{32}\.part$")
_UPLOAD_ITEM_ID = re.compile(r"^upload-item-([0-9a-f]{32})$")


class UploadProblem(ValueError):
    """An expected upload problem safe to show to staff."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class PlaybackChildStuck(UploadProblem):
    """A conversion child may still be writing protected derived output."""


class LoadFileUploadProblem(UploadProblem):
    """Transport full load-file feedback separately from its bounded ledger value."""

    def __init__(self, error: LoadFileAdmissionError) -> None:
        super().__init__(str(error), 422)
        self.durable_reason = error.durable_reason


def is_media_type(media_type: str) -> bool:
    return media_type in MEDIA_TYPES.values()


def media_kind(media_type: str) -> str:
    if media_type in AUDIO_MEDIA_TYPES.values():
        return "audio"
    if media_type in VIDEO_MEDIA_TYPES.values():
        return "video"
    return ""


def maximum_file_bytes(
    suffix: str, *,
    document_limit: int = MAX_FILE_BYTES, media_limit: int = MAX_MEDIA_FILE_BYTES,
) -> int:
    return media_limit if suffix.casefold() in MEDIA_TYPES else document_limit


def canonical_media_type(suffix: str) -> str:
    try:
        return _ALLOWED[suffix.casefold()]
    except KeyError as exc:
        raise UploadProblem("That source type is not supported.") from exc
