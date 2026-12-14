"""Bounded, read-only TIFF inspection and PNG preview rendering.

Originals are verified by SHA-256 and stat identity before decoding, opened
without following symlinks, and never modified.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat

from ...tiff_codec import (
    MAX_PREVIEW_EDGE, MAX_PREVIEW_PNG_BYTES, MAX_TIFF_BYTES, MAX_TIFF_FRAMES, MAX_TIFF_PIXELS,
    TiffPreviewError, bounded_frame_count as _bounded_frame_count,
)
from ...tiff_pages import frames

__all__ = [
    "MAX_TIFF_BYTES", "MAX_TIFF_FRAMES", "MAX_TIFF_PIXELS", "MAX_PREVIEW_EDGE", "MAX_PREVIEW_PNG_BYTES",
    "TiffMetadata", "TiffPreviewError", "TiffPreviewStale", "inspect_tiff", "inspect_tiff_bytes",
    "read_verified_tiff_bytes", "render_tiff_frame", "render_tiff_frame_bytes", "_bounded_frame_count",
]


class TiffPreviewStale(RuntimeError):
    """The stored TIFF original changed or is no longer available."""


@dataclass(frozen=True, slots=True)
class TiffMetadata:
    frame_count: int
    width: int
    height: int


def read_verified_tiff_bytes(path: Path, expected_digest: str) -> bytes:
    """Read an admitted TIFF safely without following symlinks and verify SHA-256 + stat."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise TiffPreviewStale("The stored TIFF source is unavailable.") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise TiffPreviewStale("The stored TIFF source is not a regular file.")
        if before.st_size <= 0:
            raise TiffPreviewError("The stored TIFF file is empty.")
        if before.st_size > MAX_TIFF_BYTES:
            raise TiffPreviewError("The stored TIFF exceeds the preview byte limit.")
        chunks: list[bytes] = []
        hasher = hashlib.sha256()
        remaining = before.st_size
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            hasher.update(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        same_stat = (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns
        ) == (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
        )
        if remaining or not expected_digest or hasher.hexdigest() != expected_digest or not same_stat:
            raise TiffPreviewStale("The stored TIFF original changed on disk.")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _frame(raw, frame):
    result, = frames(raw, frame, maximum=MAX_TIFF_FRAMES, pixels=MAX_TIFF_PIXELS,
                     edge=MAX_PREVIEW_EDGE, size=MAX_PREVIEW_PNG_BYTES)
    return result


def inspect_tiff_bytes(raw: bytes) -> TiffMetadata:
    total, width, height, _ = _frame(raw, 0)
    return TiffMetadata(total, width, height)


def inspect_tiff(path: Path, expected_digest: str) -> TiffMetadata:
    return inspect_tiff_bytes(read_verified_tiff_bytes(path, expected_digest))


def render_tiff_frame_bytes(raw: bytes, *, frame: int = 1) -> tuple[bytes, int]:
    """Render one 1-based TIFF frame from verified bytes to bounded PNG bytes."""
    if type(frame) is not int or frame < 1 or frame > MAX_TIFF_FRAMES:
        raise TiffPreviewError("The requested TIFF frame number is invalid.")
    total, _, _, png = _frame(raw, frame)
    return png, total


def render_tiff_frame(path: Path, expected_digest: str, *, frame: int = 1) -> tuple[bytes, int]:
    if type(frame) is not int or frame < 1 or frame > MAX_TIFF_FRAMES:
        raise TiffPreviewError("The requested TIFF frame number is invalid.")
    return render_tiff_frame_bytes(read_verified_tiff_bytes(path, expected_digest), frame=frame)
