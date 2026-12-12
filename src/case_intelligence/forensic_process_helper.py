"""Run a fixed local decoder with bounded time, address space and private output."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


@contextmanager
def media_input(demux: str, raw: bytes):
    """Share one private, seekable copy across the MOV probe and decodes."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 64 * 1024**2:
        raise ValueError("Recording outside inspection budget")
    if demux != "mov":
        yield ["-protocol_whitelist", "pipe", "-f", demux, "-i", "pipe:0"], raw
        return
    with tempfile.TemporaryDirectory(prefix="exculpata-media-") as directory:
        source = Path(directory) / "input"
        with source.open("xb") as staged:
            staged.write(raw)
            os.fchmod(staged.fileno(), 0o400)
        yield [
            "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
            "-use_absolute_path", "0", "-i", str(source),
        ], None


def pgm_pixels(raster: bytes) -> tuple[int, int, memoryview]:
    header = re.match(rb"P5\s+([1-9][0-9]{0,4})\s+([1-9][0-9]{0,4})\s+255\s", raster)
    if not header:
        raise ValueError("Invalid raster")
    width, height = map(int, header.groups())
    pixels = memoryview(raster)[header.end():]
    if width * height != len(pixels):
        raise ValueError("Invalid raster geometry")
    return width, height, pixels


def decode(binary: str, args: list[str], data: bytes | None, *, limit: int, timeout: int = 15) -> bytes:
    from .local_tools import resolve_binary, safe_subprocess_env

    exe = resolve_binary(binary)
    if not exe or not 1 <= limit <= 64 * 1024**2:
        raise ValueError("Local decoder unavailable")
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-S", __file__, str(limit + 1), exe, *args],
                input=data, stdin=subprocess.DEVNULL if data is None else None,
                stdout=output, stderr=diagnostics,
                timeout=timeout, env=safe_subprocess_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Local decoder unavailable") from exc
        if process.returncode or output.tell() > limit:
            raise ValueError("Incomplete or oversized decoder result")
        if binary in {"ffmpeg", "ffprobe"}:
            # ffprobe can log truncated input at error level and still exit zero.
            diagnostics.seek(0)
            log = diagnostics.read(65537)
            if len(log) > 65536 or re.search(rb"\[(?:error|fatal|panic)\]", log):
                raise ValueError("Media decoder reported an error")
        output.seek(0)
        return output.read(limit)


def _limited_exec(args: list[str]) -> int:
    import resource
    import signal

    size, executable, *options = args
    if not Path(executable).is_absolute() or Path(executable).name not in {
        "ffprobe", "ffmpeg", "pdftotext", "pdftoppm", "tesseract",
    }:
        return 125
    if not 1 <= int(size) <= 64 * 1024**2 + 1:
        return 125
    for key, maximum in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, int(size)),
        (resource.RLIMIT_AS, 1536 * 1024**2),
        (resource.RLIMIT_CPU, 20),
    ):
        soft, hard = resource.getrlimit(key)
        limit = min(n for n in (soft, hard, maximum) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (limit, limit))
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    os.execv(executable, [executable, *options])
    return 125


if __name__ == "__main__":
    raise SystemExit(_limited_exec(sys.argv[1:]))
