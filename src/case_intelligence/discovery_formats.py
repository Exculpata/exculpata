"""Canonical inert source formats shared by admission, inspection and catalog projections."""
from types import MappingProxyType

ARCHIVE_MEDIA_TYPES = MappingProxyType({
    ".zip": "application/zip", ".tar": "application/x-tar", ".gz": "application/gzip",
    ".bz2": "application/x-bzip2", ".mbox": "application/mbox",
})
MOBILE_MEDIA_TYPES = MappingProxyType({
    ".xml": "application/xml", ".html": "text/html", ".sqlite": "application/vnd.sqlite3",
})
PPTX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
