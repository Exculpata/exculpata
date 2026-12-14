"""Persistent source records, occurrence identities and streaming unit access."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class PilotUnit:
    number: int
    text: str
    line_start: int | None = None
    line_end: int | None = None
    excerpt_digest: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    speaker_cluster: str = ""
    location_label: str = ""

    @property
    def location(self) -> str:
        if self.location_label:
            return self.location_label
        if self.line_start is not None:
            end = self.line_end or self.line_start
            return f"Lines {self.line_start}–{end}" if end != self.line_start else f"Line {self.line_start}"
        return f"Page {self.number}"


@dataclass(frozen=True)
class _LinkedSourceRegistration:
    relative_path: str
    display_name: str
    media_type: str
    byte_size: int
    stable_device: int
    stable_inode: int
    stable_mtime_ns: int


@dataclass(slots=True)
class PilotDocument:
    document_id: str
    display_name: str
    stored_name: str
    media_type: str
    size: int
    state: str
    message: str
    units: list[dict]
    digest: str = ""
    version_id: str = ""
    name_key: str = ""
    page_count: int = 0
    units_file: str = ""
    origin: str = "upload"
    source_location_id: str = ""
    relative_path: str = ""
    stable_device: int = 0
    stable_inode: int = 0
    stable_mtime_ns: int = 0
    processing_stage: str = ""
    completed_units: int = 0
    total_units: int = 0
    duration_ms: int = 0
    has_video: bool = False
    playback_name: str = ""
    playback_media_type: str = ""
    playback_size: int = 0
    playback_state: str = ""
    playback_message: str = ""
    transcript_index_basis: str = ""
    _units_loader: Callable[[str], tuple[PilotUnit, ...]] | None = field(default=None, repr=False, compare=False)

    _units_iterator: Callable | None = field(default=None, repr=False, compare=False)

    def iter_parsed_units(self, *, budget_check=None, read_check=None, max_record_chars=None):
        """Stream extracted units; budgeted callers never use a whole-file loader."""
        if self.units:
            for unit in self.units:
                if budget_check is not None:
                    budget_check()
                yield PilotUnit(**unit)
            if budget_check is not None:
                budget_check()
        elif self.units_file and self._units_iterator is not None:
            kwargs = {}
            if budget_check is not None:
                kwargs['budget_check'] = budget_check
            if read_check is not None:
                kwargs['read_check'] = read_check
            if max_record_chars is not None:
                kwargs['max_record_chars'] = max_record_chars
            yield from self._units_iterator(self.units_file, **kwargs)
        elif self.units_file and self._units_loader is not None:
            if budget_check is not None or read_check is not None or max_record_chars is not None:
                raise RuntimeError("bounded derived text reader is unavailable")
            yield from self._units_loader(self.units_file)
        elif self.units_file:
            raise RuntimeError("derived text reader is unavailable")

    def parsed_units(self) -> tuple[PilotUnit, ...]:
        if self.units:
            return tuple(PilotUnit(**unit) for unit in self.units)
        if self.units_file and self._units_loader is not None:
            return self._units_loader(self.units_file)
        return ()


@dataclass(frozen=True)
class PilotStoreChange:
    """One committed source-registry delta for downstream projections."""

    upserted: tuple[PilotDocument, ...] = ()
    removed_document_ids: tuple[str, ...] = ()


_PILOT_DOCUMENT_FIELDS = (
    "document_id",
    "display_name",
    "stored_name",
    "media_type",
    "size",
    "state",
    "message",
    "units",
    "digest",
    "version_id",
    "name_key",
    "page_count",
    "units_file",
    "origin",
    "source_location_id",
    "relative_path",
    "stable_device",
    "stable_inode",
    "stable_mtime_ns",
    "processing_stage",
    "completed_units",
    "total_units",
    "duration_ms",
    "has_video",
    "playback_name",
    "playback_media_type",
    "playback_size",
    "playback_state",
    "playback_message",
    "transcript_index_basis",
)
