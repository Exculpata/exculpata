"""Canonical inert source formats shared by admission, inspection and catalog projections."""
from types import MappingProxyType

ARCHIVE_MEDIA_TYPES = MappingProxyType({
    ".zip": "application/zip", ".tar": "application/x-tar", ".gz": "application/gzip",
    ".bz2": "application/x-bzip2", ".mbox": "application/mbox",
})
MOBILE_MEDIA_TYPES = MappingProxyType({
    ".xml": "application/xml", ".html": "text/html", ".sqlite": "application/vnd.sqlite3",
})
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

# The original catalog constrains kind to its initial enumeration. Preserve
# that schema and derive the additional labels from the canonical MIME type.
CATALOG_KINDS = MappingProxyType({
    **dict.fromkeys(ARCHIVE_MEDIA_TYPES.values(), "ARCHIVE"),
    **dict.fromkeys(MOBILE_MEDIA_TYPES.values(), "MOBILE"),
    PPTX_MEDIA_TYPE: "PPTX",
})
