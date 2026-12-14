"""Isolated classic TIFF parser. No path or file name is supplied by the source."""
from __future__ import annotations

import io
import struct
import sys

MAX_TIFF_BYTES = 32 * 1024**2
MAX_TIFF_PIXELS = 25_000_000
MAX_TIFF_FRAMES = 500
MAX_PREVIEW_EDGE = 2048
MAX_PREVIEW_PNG_BYTES = 12 * 1024**2
MAX_IMAGE_FRAMES = 100
MAX_IMAGE_PIXELS = 100_000_000
MAX_IMAGE_DIMENSION = 30_000
MAX_BATCH_BYTES = 96 * 1024**2
HEADER = struct.Struct(">IIII")


class TiffPreviewError(ValueError):
    """Inspection could not establish a complete frame within the limits."""


def bounded_frame_count(image, maximum=MAX_TIFF_FRAMES):
    count = 1
    try:
        while True:
            try:
                image.seek(count)
            except EOFError:
                break
            count += 1
            if count > maximum:
                raise TiffPreviewError("The TIFF frame count exceeds the preview limit.")
        image.seek(0)
    except TiffPreviewError:
        raise
    except (OSError, ValueError, SyntaxError, KeyError, TypeError) as exc:
        raise TiffPreviewError("The TIFF frame chain could not be read safely.") from exc
    return count


def _directory_count(raw, maximum):
    """Check every directory and storage extent, including ones a tolerant decoder skips."""
    order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(raw[:4])
    if order is None:
        raise ValueError("TIFF magic")
    offset = struct.unpack_from(order + "I", raw, 4)[0]
    seen, remaining = set(), 1_000_000
    while offset:
        if offset in seen or offset < 8:
            raise ValueError("TIFF frame cycle")
        if len(seen) >= maximum:
            raise TiffPreviewError("The TIFF frame count exceeds the preview limit.")
        seen.add(offset)
        count = struct.unpack_from(order + "H", raw, offset)[0]
        if not 0 < count <= 2048:
            raise ValueError("TIFF directory size")
        tags = {}
        for i in range(count):
            pos = offset + 2 + i * 12
            tag, kind, n, pointer = struct.unpack_from(order + "HHII", raw, pos)
            if tag not in {273, 279, 324, 325}:
                continue
            remaining -= n
            if tag in tags or kind not in (3, 4) or not n or remaining < 0:
                raise ValueError("Ambiguous TIFF data extents")
            width = 2 if kind == 3 else 4
            values = pos + 8 if n * width <= 4 else pointer
            if values + n * width > len(raw):
                raise ValueError("Truncated extent list")
            tags[tag] = struct.unpack_from(order + str(n) + ("H" if width == 2 else "I"), raw, values)
        if tags.keys() == {273, 279}:
            offsets, lengths = tags[273], tags[279]
        elif tags.keys() == {324, 325}:
            offsets, lengths = tags[324], tags[325]
        else:
            raise ValueError("Missing strip or tile extents")
        for start, length in zip(offsets, lengths, strict=True):
            if start < 8 or not length or start + length > len(raw):
                raise ValueError("Truncated TIFF frame")
        offset = struct.unpack_from(order + "I", raw, offset + 2 + count * 12)[0]
    return len(seen)


def _preview(image, edge, maximum, Image):
    if image.mode in {"RGB", "RGBA", "L", "LA"}:
        result = image.copy()
    elif image.mode.startswith("I;16") or image.mode == "I":
        result = image.point(lambda value: value * (1.0 / 256.0)).convert("L")
    else:
        result = image.convert("L" if image.mode == "1" else "RGB")
    # Drop potentially identifying profile, comment and EXIF fields in rendered PNGs.
    result.info.clear()
    for _ in range(4):
        if max(result.size) > edge:
            result.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        result.save(output, format="PNG", optimize=True)
        if output.tell() <= maximum:
            return output.getvalue()
        edge = max(400, int(edge * 0.72))
    raise ValueError("Oversize preview")


def _render(frame, maximum, pixels, edge, size):
    from PIL import Image

    raw = sys.stdin.buffer.read(MAX_TIFF_BYTES + 1)
    if (not 0 < len(raw) <= MAX_TIFF_BYTES or not 0 < maximum <= MAX_TIFF_FRAMES
            or not 0 < pixels <= MAX_TIFF_PIXELS or not 0 < edge <= 2400
            or not 0 < size <= MAX_PREVIEW_PNG_BYTES or not -1 <= frame <= maximum):
        raise ValueError("TIFF decoder budget")
    if frame == -1:
        maximum = min(maximum, MAX_IMAGE_FRAMES)
    total = _directory_count(raw, maximum)
    with Image.open(io.BytesIO(raw), formats=["TIFF"]) as image:
        if not total or total != bounded_frame_count(image, maximum):
            raise ValueError("Unreadable directory")
        if frame > total:
            return 4
        remaining = MAX_IMAGE_PIXELS
        for n in range(1, total + 1) if frame == -1 else (max(1, frame),):
            image.seek(n - 1)
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > pixels:
                raise ValueError("Oversize frame")
            remaining -= width * height
            if frame == -1 and (remaining < 0 or max(width, height) > MAX_IMAGE_DIMENSION):
                raise ValueError("Oversize TIFF source")
            blob = _preview(image, edge, size, Image) if frame else b""
            sys.stdout.buffer.write(HEADER.pack(total, width, height, len(blob)))
            sys.stdout.buffer.write(blob)
    return 0


def _main():
    import resource

    for key, cap in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, MAX_BATCH_BYTES),
                     (resource.RLIMIT_CPU, 25), (resource.RLIMIT_AS, 768 * 1024**2),
                     (resource.RLIMIT_NOFILE, 32)):
        limits = resource.getrlimit(key)
        limit = min(n for n in (*limits, cap) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (limit, limit))
    try:
        return _render(*map(int, sys.argv[1:]))
    except TiffPreviewError:
        return 3
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
