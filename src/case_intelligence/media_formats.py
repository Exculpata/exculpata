"""Recording format selection and bounded self-contained movie validation."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import struct

from .upload_contracts import MAX_MEDIA_FILE_BYTES, MEDIA_TYPES, UploadProblem


DEMUX = {
    ".mkv": "matroska", ".webm": "matroska", ".mp4": "mov", ".mov": "mov", ".m4a": "mov",
    ".wav": "wav", ".ogg": "ogg", ".opus": "ogg", ".mp3": "mp3",
}
MAX_TRACKS = 16


def input_options(demux, protocol):
    if demux not in DEMUX.values() or protocol not in ("file", "pipe"):
        raise ValueError("Unsupported recording input")
    flags = ["-protocol_whitelist", protocol, "-max_streams", str(MAX_TRACKS), "-f", demux]
    if demux == "mov":
        flags += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    return flags


def local_options(media_type):
    for suffix, kind in MEDIA_TYPES.items():
        if media_type == kind:
            return input_options(DEMUX[suffix], "file")
    raise UploadProblem("Unsupported recording input.")


@contextmanager
def byte_reader(source: bytes | Path):
    """Read selected bytes without mapping an entire multi-hour original."""
    if isinstance(source, bytes):
        if not 0 < len(source) <= MAX_MEDIA_FILE_BYTES:
            raise ValueError("Recording outside inspection budget")
        yield len(source), lambda pos, size: source[pos:pos + size]
        return
    fd = os.open(source, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_MEDIA_FILE_BYTES:
            raise ValueError("Expected a bounded recording file")
        yield before.st_size, lambda pos, size: os.pread(fd, size, pos)
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Recording changed during inspection")
    finally:
        os.close(fd)


def validate_movie(source: bytes | Path) -> None:
    """Validate atom boundaries and reject nonlocal data references before decoding."""
    remaining = 16384

    def atoms(pos, end):
        nonlocal remaining
        while pos < end:
            remaining -= 1
            header = read(pos, 16)
            if remaining < 0 or end - pos < 8 or len(header) < 8:
                raise ValueError("Invalid or excessive movie atoms")
            size, kind = struct.unpack_from(">I4s", header)
            start = 8
            if size == 1:
                if len(header) < 16:
                    raise ValueError("Incomplete movie atom")
                size, = struct.unpack_from(">Q", header, 8)
                start = 16
            elif size == 0:
                size = end - pos
            if not start <= size <= end - pos:
                raise ValueError("Incomplete movie atom")
            yield kind, pos + start, pos + size
            pos += size

    def inspect(start, end, path):
        for kind, body, stop in atoms(start, end):
            if kind != path[0]:
                continue
            if len(path) > 1:
                inspect(body, stop, path[1:])
                continue
            table = read(body, 8)
            if stop - body < 8 or len(table) != 8 or table[:4] != bytes(4):
                raise ValueError("Invalid data reference table")
            count = 0
            for entry, first, last in atoms(body + 8, stop):
                if (entry not in (b"url ", b"alis") or last - first != 4
                        or read(first, 4) != b"\0\0\0\1"):
                    raise ValueError("External movie reference")
                count += 1
            if not count or count != int.from_bytes(table[4:8], "big"):
                raise ValueError("Invalid data reference count")

    with byte_reader(source) as (length, read):
        inspect(0, length, (b"moov", b"trak", b"mdia", b"minf", b"dinf", b"dref"))
