"""Run a fixed local decoder with bounded time, address space and private output."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def decode(binary: str, args: list[str], data: bytes, *, limit: int, timeout: int = 15) -> bytes:
    from .local_tools import resolve_binary, safe_subprocess_env

    exe = resolve_binary(binary)
    if not exe or not 1 <= limit <= 64 * 1024**2:
        raise ValueError("Local decoder unavailable")
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-S", __file__, str(limit + 1), exe, *args],
                input=data, stdout=output, stderr=diagnostics,
                timeout=timeout, env=safe_subprocess_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Local decoder unavailable") from exc
        if binary in {"ffmpeg", "ffprobe"} and diagnostics.tell():
            raise ValueError("Media decoder reported an error")
        if process.returncode or output.tell() > limit:
            raise ValueError("Incomplete or oversized decoder result")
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
