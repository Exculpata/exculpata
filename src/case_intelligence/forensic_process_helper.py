"""Run a fixed local decoder with bounded time, address space and private output."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


@contextmanager
def media_input(demux: str, raw: bytes | Path, *, staging_root: Path | None = None):
    """A seekable, private MOV copy. Every other format uses only standard input."""
    from .media_formats import input_options
    from .upload_contracts import MAX_MEDIA_FILE_BYTES

    if isinstance(raw, Path):
        info = raw.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o400
                or stat.S_IMODE(raw.parent.lstat().st_mode) != 0o700
                or not 0 < info.st_size <= MAX_MEDIA_FILE_BYTES):
            raise ValueError("Recording outside private staging")
    elif not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MEDIA_FILE_BYTES:
        raise ValueError("Recording outside inspection budget")
    if demux != "mov":
        yield [*input_options(demux, "pipe"), "-i", "pipe:0"], raw
        return
    with ExitStack() as scope:
        if isinstance(raw, Path):
            source = raw
        else:
            if staging_root is not None and (staging_root.is_symlink() or not staging_root.is_dir()):
                raise ValueError("Recording outside private staging")
            directory = scope.enter_context(
                tempfile.TemporaryDirectory(prefix="exculpata-media-", dir=staging_root)
            )
            source = Path(directory) / "input"
            with source.open("xb") as staged:
                staged.write(raw)
                os.fchmod(staged.fileno(), 0o400)
        yield [*input_options("mov", "file"), "-i", str(source)], None


def pgm_pixels(raster: bytes) -> tuple[int, int, memoryview]:
    header = re.match(rb"P5\s+([1-9][0-9]{0,4})\s+([1-9][0-9]{0,4})\s+255\s", raster)
    if not header:
        raise ValueError("Invalid raster")
    width, height = map(int, header.groups())
    pixels = memoryview(raster)[header.end():]
    if width * height != len(pixels):
        raise ValueError("Invalid raster geometry")
    return width, height, pixels


def _drain(reader, consume, limit):
    def chunks():
        remaining = limit
        while data := reader.read(min(65536, remaining + 1)):
            remaining -= len(data)
            if remaining < 0:
                raise ValueError("Oversized media stream")
            yield data

    with reader:
        source = chunks()
        result = consume(source)
        if next(source, None) is not None:
            raise ValueError("Unconsumed media stream")
        return result


def _pipe(run, consume, limit):
    # Keep subprocess.run in charge of timeout, child reaping and writes to
    # standard input. Reading in parallel keeps the pipe bounded both ways.
    with ThreadPoolExecutor(max_workers=1) as pool:
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader:
            with os.fdopen(write_fd, "wb") as writer:
                future = pool.submit(_drain, reader, consume, limit)
                process = run(writer)
            return process, future.result()


def decode(binary: str, args: list[str], data: bytes | Path | None, *, limit: int,
           timeout: int = 15, consume=None):
    from .local_tools import resolve_binary, safe_subprocess_env

    exe = resolve_binary(binary)
    media = binary in {"ffmpeg", "ffprobe"}
    if not exe or type(limit) is not int or limit < 1:
        raise ValueError("Local decoder unavailable")
    if consume is not None:
        if not media or limit > 12 * 3600 * 8000 * 2 * 8 or not callable(consume):
            raise ValueError("Unsupported decoder stream")
        file_limit = 65537
    else:
        if limit > 64 * 1024**2:
            raise ValueError("Output exceeds local decoder limit")
        file_limit = limit + 1
    with ExitStack() as stack:
        diagnostics = stack.enter_context(tempfile.TemporaryFile())
        stdin = subprocess.DEVNULL if data is None else None
        if isinstance(data, Path):
            if not media:
                raise ValueError("Unsupported decoder input")
            fd = os.open(data, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            stdin = stack.enter_context(os.fdopen(fd, "rb"))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Invalid staged recording")
            data = None

        def run(output):
            return subprocess.run(
                [sys.executable, "-I", "-S", __file__, str(file_limit), exe, *args],
                input=data, stdin=stdin, stdout=output, stderr=diagnostics,
                timeout=timeout, env=safe_subprocess_env(),
            )

        try:
            if consume is None:
                output = stack.enter_context(tempfile.TemporaryFile())
                process = run(output)
                if output.tell() > limit:
                    raise ValueError("Oversized decoder result")
                output.seek(0)
                result = output.read(limit)
            else:
                process, result = _pipe(run, consume, limit)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Local decoder unavailable") from exc
        if process.returncode:
            raise ValueError("Incomplete decoder result")
        if media:
            # ffprobe can log truncated input at error level and still exit zero.
            diagnostics.seek(0)
            log = diagnostics.read(65537)
            if len(log) > 65536 or re.search(rb"\[(?:error|fatal|panic)\]", log):
                raise ValueError("Media decoder reported an error")
        return result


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
