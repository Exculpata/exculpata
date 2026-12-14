"""Shared location-bearing search candidates and ranking interfaces."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence
from .evidence_contracts import format_timestamp


_MEDIA_SUFFIXES = {".wav", ".mp3", ".m4a", ".ogg", ".opus", ".mp4", ".mov", ".webm", ".mkv"}


@dataclass(frozen=True)
class Candidate:
    matter_id: str
    document_id: str
    chunk_id: str
    source_name: str
    page_number: int
    text: str
    score: float = 0.0
    line_start: int | None = None
    line_end: int | None = None
    source_version_id: str = "synthetic-v1"
    excerpt_digest: str = ""
    evidence_kind: str = "document"
    location_label: str | None = None

    @property
    def citation(self) -> str:
        if Path(self.source_name).suffix.casefold() in _MEDIA_SUFFIXES and self.line_start is not None:
            end = self.line_end if self.line_end is not None else self.line_start
            return f"{format_timestamp(self.line_start)}–{format_timestamp(end)}"
        if self.line_start is not None:
            end = self.line_end or self.line_start
            return f"Lines {self.line_start}–{end}" if end != self.line_start else f"Line {self.line_start}"
        if self.source_name.casefold().endswith(".pptx") and self.location_label:
            return self.location_label
        if self.source_name.casefold().endswith(".docx"):
            return f"Section {self.page_number}"
        return f"Page {self.page_number}"


class EmbeddingAdapter(Protocol):
    @property
    def available(self) -> bool: ...

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]: ...


class RerankerAdapter(Protocol):
    @property
    def available(self) -> bool: ...

    def rerank(self, query: str, candidates: Sequence[Candidate]) -> tuple[Candidate, ...]: ...


class HybridBackend(Protocol):
    def lexical(self, matter_id: str, query: str, limit: int) -> Sequence[Candidate]: ...

    def dense(
        self, matter_id: str, query_vector: Sequence[float], query: str, limit: int
    ) -> Sequence[Candidate]: ...
