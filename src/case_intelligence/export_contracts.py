"""Public value objects and size limits shared by exports and original intake."""
from dataclasses import dataclass


class ExportProblem(ValueError):
    """A bounded export problem safe to show to an authorized staff member."""


@dataclass(frozen=True)
class ExportArtifact:
    body: bytes
    media_type: str
    filename: str


@dataclass(frozen=True)
class ExportBlock:
    text: str
    style: str = "normal"


DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
MARKDOWN_MEDIA_TYPE = "text/markdown; charset=utf-8"
ZIP_MEDIA_TYPE = "application/zip"
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
JSON_MEDIA_TYPE = "application/json; charset=utf-8"
MAX_EXPORT_TEXT_CHARS = 10_000_000
MAX_DOCX_XML_BYTES = 100 * 1024 * 1024
MAX_DOCX_RUNS = 250_000
MAX_WORKFLOW_EXPORT_BYTES = 100 * 1024 * 1024
MAX_BUNDLE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_READABLE_REVIEW_DECISIONS = 500
