"""Safe, digest-verified on-demand page/frame rasterizer for the Visual Evidence Studio."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import io
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import threading

from .local_tools import resolve_binary, safe_subprocess_env
from .modules.discovery_review.tiff_preview import (
    MAX_TIFF_BYTES,
    TiffPreviewError,
    _check_frame_bounds,
    _open_tiff,
    _to_preview_mode,
)
from .workbench_assistant_vision import _load_verified_original_bytes

VISUAL_MEDIA_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/tiff",
    }
)
_IMAGE_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
MAX_VISUAL_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PHOTO_READ_BYTES = 16 * 1024 * 1024
MAX_PDF_SOURCE_BYTES = 50 * 1024 * 1024
_MAX_VISUAL_PIXELS = 25_000_000
_MAX_PAGES = 5_000
_RENDER_TIMEOUT_SECONDS = 30
_CACHE_MAX_ENTRIES = 64
_MAX_COORDINATE_BYTES = 4 * 1024 * 1024
BBox = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class RenderedPage:
    content: bytes
    media_type: str
    page_number: int
    page_count: int
    width: int
    height: int
    source_digest: str
    bbox: BBox | None = None
    bbox_basis: str = "page"


class VisualEvidenceUnavailable(Exception):
    """Raised when an original page or image cannot be rendered safely."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


_CACHE_LOCK = threading.Lock()
_RENDER_CACHE: OrderedDict[tuple[str, str, str, str, int, int], RenderedPage] = OrderedDict()


def supports_visual_render(media_type: str) -> bool:
    return str(media_type or "").strip().casefold() in VISUAL_MEDIA_TYPES


def _cache_get(key: tuple[str, str, str, str, int, int]) -> RenderedPage | None:
    with _CACHE_LOCK:
        hit = _RENDER_CACHE.get(key)
        if hit is not None:
            _RENDER_CACHE.move_to_end(key)
        return hit


def _cache_put(key: tuple[str, str, str, str, int, int], value: RenderedPage) -> None:
    with _CACHE_LOCK:
        _RENDER_CACHE[key] = value
        _RENDER_CACHE.move_to_end(key)
        while len(_RENDER_CACHE) > _CACHE_MAX_ENTRIES:
            _RENDER_CACHE.popitem(last=False)


def _cache_evict_document(matter_id: str, document_id: str) -> None:
    with _CACHE_LOCK:
        stale = [k for k in _RENDER_CACHE if k[0] == matter_id and k[1] == document_id]
        for k in stale:
            _RENDER_CACHE.pop(k, None)


def _pillow():
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise VisualEvidenceUnavailable(503, "Pillow image rendering is unavailable in this environment.") from exc
    return Image, ImageOps, UnidentifiedImageError


def _parse_png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise VisualEvidenceUnavailable(422, "Rendered output is not a valid PNG image.")
    ihdr_len = struct.unpack(">I", data[8:12])[0]
    if ihdr_len != 13:
        raise VisualEvidenceUnavailable(422, "Rendered PNG header is invalid.")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0 or width * height > _MAX_VISUAL_PIXELS:
        raise VisualEvidenceUnavailable(422, "Rendered image dimensions exceed the safe display pixel limit.")
    return width, height


def _encode_png_bounded(image, *, max_edge: int, Image) -> tuple[bytes, int, int]:
    working = image.copy()
    edge = max_edge
    for _ in range(4):
        if max(working.size) > edge:
            working.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        working.save(out, format="PNG", optimize=True)
        payload = out.getvalue()
        if len(payload) <= MAX_VISUAL_IMAGE_BYTES:
            return payload, working.size[0], working.size[1]
        edge = max(400, int(edge * 0.72))
    raise VisualEvidenceUnavailable(422, "Rendered page image exceeds the safe 8 MiB display limit.")


def _render_pdf_page(pdf_bytes: bytes, *, page: int, max_edge: int) -> tuple[bytes, int, int, int]:
    pdftoppm_bin = resolve_binary("pdftoppm")
    data: bytes | None = None
    inferred_pages: int | None = None
    if pdftoppm_bin:
        try:
            with tempfile.TemporaryDirectory(prefix="ci-visual-pdf-") as tmp_dir:
                tmp_root = Path(tmp_dir)
                tmp_pdf = (tmp_root / "source").with_suffix(".pdf")
                out_prefix = tmp_root / "page"
                tmp_pdf.write_bytes(pdf_bytes)
                edge = max_edge
                produced_output = False
                for attempt in range(4):
                    out_png = out_prefix.with_suffix(".png")
                    try:
                        out_png.unlink()
                    except OSError:
                        pass
                    proc = subprocess.run(
                        [
                            pdftoppm_bin,
                            "-png",
                            "-f",
                            str(page),
                            "-l",
                            str(page),
                            "-scale-to",
                            str(edge),
                            "-singlefile",
                            str(tmp_pdf),
                            str(out_prefix),
                        ],
                        capture_output=True,
                        check=False,
                        timeout=_RENDER_TIMEOUT_SECONDS,
                        env=safe_subprocess_env(),
                    )
                    if proc.returncode != 0 or not out_png.is_file():
                        if attempt == 0:
                            break
                        raise VisualEvidenceUnavailable(422, "Rendered PDF page could not be scaled safely.")
                    produced_output = True
                    with out_png.open("rb") as handle:
                        candidate = handle.read(MAX_VISUAL_IMAGE_BYTES + 1)
                    width, height = _parse_png_dimensions(candidate)
                    if len(candidate) <= MAX_VISUAL_IMAGE_BYTES and max(width, height) <= max_edge:
                        return candidate, width, height, page
                    edge = max(400, int(edge * 0.72))
                if produced_output:
                    raise VisualEvidenceUnavailable(422, "Rendered page image exceeds the safe 8 MiB display limit.")
        except subprocess.TimeoutExpired as exc:
            raise VisualEvidenceUnavailable(504, "PDF page rendering timed out.") from exc
        except OSError as exc:
            raise VisualEvidenceUnavailable(503, f"PDF page rendering failed: {exc}") from exc

    if data is None:
        try:
            import pypdfium2 as pdfium  # type: ignore[import-not-found]
        except ImportError as exc:
            if pdftoppm_bin:
                raise VisualEvidenceUnavailable(404, f"Requested PDF page {page} could not be rendered.") from exc
            raise VisualEvidenceUnavailable(
                503,
                "PDF visual rendering requires poppler-utils (pdftoppm) or pypdfium2 in this environment.",
            ) from exc
        Image, _ImageOps, UnidentifiedImageError = _pillow()
        pdf = pdfium.PdfDocument(pdf_bytes)
        try:
            inferred_pages = len(pdf)
            if page < 1 or page > inferred_pages:
                raise VisualEvidenceUnavailable(404, f"Requested page {page} is out of range (1..{inferred_pages}).")
            pdf_page = pdf[page - 1]
            try:
                scale = max(1.0, min(3.0, max_edge / 1000.0))
                bitmap = pdf_page.render(scale=scale)
                pil_image = bitmap.to_pil()
                buf = io.BytesIO()
                pil_image.save(buf, format="PNG")
                data = buf.getvalue()
            finally:
                pdf_page.close()
        finally:
            pdf.close()

        try:
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                width, height = img.size
                if len(data) > MAX_VISUAL_IMAGE_BYTES or max(width, height) > max_edge:
                    data, width, height = _encode_png_bounded(img, max_edge=max_edge, Image=Image)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise VisualEvidenceUnavailable(422, f"Rendered PDF output could not be decoded safely: {exc}") from exc
        return data, width, height, inferred_pages or page

    raise VisualEvidenceUnavailable(404, f"Requested PDF page {page} could not be rendered.")


def _render_tiff_page(raw: bytes, *, page: int, max_edge: int) -> tuple[bytes, int, int, int]:
    Image, _ImageOps, _UnidentifiedImageError = _pillow()
    try:
        image, frame_count, _ = _open_tiff(raw)
    except TiffPreviewError as exc:
        raise VisualEvidenceUnavailable(422, str(exc)) from exc
    try:
        if page > frame_count:
            raise VisualEvidenceUnavailable(404, f"TIFF frame {page} is outside the {frame_count}-frame image.")
        try:
            if page > 1:
                image.seek(page - 1)
            _check_frame_bounds(image)
            converted = _to_preview_mode(image)
        except TiffPreviewError as exc:
            raise VisualEvidenceUnavailable(422, str(exc)) from exc
        except (Image.DecompressionBombError, OSError, ValueError, TypeError, EOFError, SyntaxError, KeyError) as exc:
            raise VisualEvidenceUnavailable(422, "The requested TIFF frame could not be decoded safely.") from exc
        payload, width, height = _encode_png_bounded(converted, max_edge=max_edge, Image=Image)
        return payload, width, height, frame_count
    finally:
        image.close()


def _render_image_via_ffmpeg(raw: bytes, *, media_type: str, max_edge: int) -> tuple[bytes, int, int, int]:
    ffmpeg_bin = resolve_binary("ffmpeg")
    ffprobe_bin = resolve_binary("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        raise VisualEvidenceUnavailable(
            503,
            "Image rendering requires Pillow or ffmpeg/ffprobe in this environment.",
        )
    suffix = _IMAGE_SUFFIXES.get(media_type)
    if not suffix:
        raise VisualEvidenceUnavailable(415, f"Visual rendering is not supported for '{media_type or 'unknown'}'.")
    try:
        with tempfile.TemporaryDirectory(prefix="ci-visual-img-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_in = (tmp_root / "source").with_suffix(suffix)
            tmp_in.write_bytes(raw)
            probe = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height",
                    "-of",
                    "csv=p=0:s=x",
                    str(tmp_in),
                ],
                capture_output=True,
                check=False,
                text=True,
                timeout=_RENDER_TIMEOUT_SECONDS,
                env=safe_subprocess_env(),
            )
            dims_line = next((line.strip() for line in (probe.stdout or "").splitlines() if line.strip()), "")
            parts = dims_line.split("x")
            if probe.returncode != 0 or len(parts) != 2 or not all(part.isdigit() for part in parts):
                raise VisualEvidenceUnavailable(422, "Source image could not be decoded safely.")
            src_w, src_h = int(parts[0]), int(parts[1])
            if src_w <= 0 or src_h <= 0 or src_w * src_h > _MAX_VISUAL_PIXELS:
                raise VisualEvidenceUnavailable(422, "Image dimensions exceed the safe display pixel limit.")
            edge = max_edge
            for _ in range(4):
                out_png = (tmp_root / "rendered").with_suffix(".png")
                try:
                    out_png.unlink()
                except OSError:
                    pass
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-v",
                        "error",
                        "-nostdin",
                        "-i",
                        str(tmp_in),
                        "-map_metadata",
                        "-1",
                        "-vf",
                        f"scale=min({edge}\\,iw):min({edge}\\,ih):force_original_aspect_ratio=decrease",
                        "-frames:v",
                        "1",
                        str(out_png),
                    ],
                    capture_output=True,
                    check=False,
                    timeout=_RENDER_TIMEOUT_SECONDS,
                    env=safe_subprocess_env(),
                )
                if proc.returncode != 0 or not out_png.is_file():
                    raise VisualEvidenceUnavailable(422, "Source image could not be decoded safely.")
                with out_png.open("rb") as handle:
                    candidate = handle.read(MAX_VISUAL_IMAGE_BYTES + 1)
                out_w, out_h = _parse_png_dimensions(candidate)
                if len(candidate) <= MAX_VISUAL_IMAGE_BYTES and max(out_w, out_h) <= max_edge:
                    return candidate, out_w, out_h, 1
                edge = max(400, int(edge * 0.72))
            raise VisualEvidenceUnavailable(422, "Rendered page image exceeds the safe 8 MiB display limit.")
    except subprocess.TimeoutExpired as exc:
        raise VisualEvidenceUnavailable(504, "Source image rendering timed out.") from exc
    except OSError as exc:
        raise VisualEvidenceUnavailable(503, f"Source image rendering failed: {exc}") from exc


def _render_standard_image(
    raw: bytes,
    *,
    page: int,
    max_edge: int,
    media_type: str = "image/png",
) -> tuple[bytes, int, int, int]:
    if page != 1:
        raise VisualEvidenceUnavailable(404, f"Single-image source has no page {page}.")
    try:
        Image, ImageOps, UnidentifiedImageError = _pillow()
    except VisualEvidenceUnavailable:
        return _render_image_via_ffmpeg(raw, media_type=media_type, max_edge=max_edge)
    try:
        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > _MAX_VISUAL_PIXELS:
                raise VisualEvidenceUnavailable(422, "Image dimensions exceed the safe display pixel limit.")
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode not in {"RGB", "RGBA", "L", "LA"}:
                transposed = transposed.convert("RGBA" if "A" in transposed.getbands() else "RGB")
            payload, out_w, out_h = _encode_png_bounded(transposed, max_edge=max_edge, Image=Image)
            return payload, out_w, out_h, 1
    except VisualEvidenceUnavailable:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError) as exc:
        raise VisualEvidenceUnavailable(422, f"Source image could not be decoded safely: {exc}") from exc


def render_document_page(
    bench,
    matter,
    store,
    document,
    *,
    page: int = 1,
    max_edge: int = 1800,
    excerpt: str = "",
) -> RenderedPage:
    """Render one 1-indexed page or frame of a digest-verified visual source to bounded PNG bytes."""
    if type(page) is not int or page < 1 or page > _MAX_PAGES:
        raise VisualEvidenceUnavailable(400, f"Requested page must be an integer between 1 and {_MAX_PAGES}.")
    clamped_edge = min(max(int(max_edge), 400), 2400)
    media_type = str(getattr(document, "media_type", "") or "").strip().casefold()
    if media_type not in VISUAL_MEDIA_TYPES:
        raise VisualEvidenceUnavailable(415, f"Visual page rendering is not supported for '{media_type or 'unknown'}'.")

    matter_id = str(matter.matter_id)
    document_id = str(document.document_id)
    version_id = str(getattr(document, "version_id", "") or "")

    if media_type == "application/pdf":
        max_read = MAX_PDF_SOURCE_BYTES
    elif media_type == "image/tiff":
        max_read = MAX_TIFF_BYTES
    else:
        max_read = MAX_PHOTO_READ_BYTES

    raw_bytes, error_reason = _load_verified_original_bytes(bench, store, document, max_bytes=max_read)
    if raw_bytes is None:
        _cache_evict_document(matter_id, document_id)
        lower = error_reason.casefold()
        status = 409 if ("digest" in lower or "changed" in lower or "missing" in lower) else 422
        raise VisualEvidenceUnavailable(status, error_reason or "Original source bytes are unavailable.")

    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest != document.digest:
        _cache_evict_document(matter_id, document_id)
        raise VisualEvidenceUnavailable(409, "The admitted original digest is unavailable or changed.")

    def locate(rendered: RenderedPage) -> RenderedPage:
        if not excerpt.strip():
            return rendered
        pdf = raw_bytes if media_type == "application/pdf" else None
        box, basis = measure_excerpt_bbox(pdf, rendered, excerpt)
        return replace(rendered, bbox=box, bbox_basis=basis)

    cache_key = (
        matter_id,
        document_id,
        version_id,
        digest,
        page,
        clamped_edge,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return locate(cached)

    if media_type == "application/pdf":
        out_bytes, width, height, inferred_pages = _render_pdf_page(raw_bytes, page=page, max_edge=clamped_edge)
        page_count = max(int(getattr(document, "page_count", 0) or 0), inferred_pages)
    elif media_type == "image/tiff":
        out_bytes, width, height, page_count = _render_tiff_page(raw_bytes, page=page, max_edge=clamped_edge)
    else:
        out_bytes, width, height, page_count = _render_standard_image(
            raw_bytes, page=page, max_edge=clamped_edge, media_type=media_type,
        )

    rendered = RenderedPage(
        content=out_bytes,
        media_type="image/png",
        page_number=page,
        page_count=page_count,
        width=width,
        height=height,
        source_digest=digest,
    )
    _cache_put(cache_key, rendered)
    return locate(rendered)


def _word_metadata(tool: str, args: list[str], content: bytes) -> str:
    executable = resolve_binary(tool)
    if not executable:
        return ""
    try:
        # Keep malformed files from causing an unbounded stdout allocation.
        with tempfile.TemporaryFile() as out:
            process = subprocess.run(
                [executable, *args], input=content, stdout=out, stderr=subprocess.DEVNULL,
                check=False, timeout=_RENDER_TIMEOUT_SECONDS, env=safe_subprocess_env(),
            )
            if process.returncode != 0 or out.tell() > _MAX_COORDINATE_BYTES:
                return ""
            out.seek(0)
            return out.read(_MAX_COORDINATE_BYTES).decode("utf-8")
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return ""


def _unique_box(metadata: str, rendered: RenderedPage, excerpt: str) -> BBox | None:
    """Poppler and Tesseract TSV both describe words in top-left page coordinates."""
    width = height = 0.0
    words: list[str] = []
    rectangles: list[BBox] = []
    for row in metadata.splitlines()[1:]:
        parts = row.split("\t")
        if len(parts) != 12:
            return None
        if parts[0] not in ("1", "5"):
            continue
        try:
            x, y, w, h = map(float, parts[6:10])
        except ValueError:
            return None
        if not all(math.isfinite(v) for v in (x, y, w, h)) or min(x, y) < 0 or min(w, h) <= 0:
            return None
        if parts[0] == "1":
            if width or x or y:
                return None
            width, height = w, h
            # Reject rotated or cropped layouts whose coordinate space differs from the raster.
            if abs(width * rendered.height - height * rendered.width) > max(width, height):
                return None
            continue
        if x + w > width or y + h > height or not parts[11].strip():
            return None
        words.append(parts[11].casefold())
        rectangles.append((x / width, y / height, (x + w) / width, (y + h) / height))
    sought = excerpt.casefold().split()
    if not sought or not words:
        return None
    # Whole token boundaries retain punctuation, signs and accounting parentheses.
    text = "\n" + "\n".join(words) + "\n"
    phrase = "\n" + "\n".join(sought) + "\n"
    start = text.find(phrase)
    if start < 0:
        return None
    if text.find(phrase, start + 1) != -1:
        raise ValueError("The same words occur in more than one position.")
    first = text.count("\n", 0, start)
    selected = rectangles[first:first + len(sought)]
    return (
        min(r[0] for r in selected), min(r[1] for r in selected),
        max(r[2] for r in selected), max(r[3] for r in selected),
    )


def _native_box(pdf: bytes, rendered: RenderedPage, excerpt: str) -> BBox | None:
    page = str(rendered.page_number)
    words = _word_metadata("pdftotext", ["-f", page, "-l", page, "-tsv", "-", "-"], pdf)
    return _unique_box(words, rendered, excerpt)


def measure_native_pdf_bbox(pdf: bytes, page: int, excerpt: str) -> BBox | None:
    """Replay a native-text measurement against supplied original bytes, without OCR."""
    if (type(page) is not int or not 1 <= page <= _MAX_PAGES or not excerpt.strip()
            or not pdf or len(pdf) > MAX_PDF_SOURCE_BYTES):
        return None
    try:
        png, width, height, count = _render_pdf_page(pdf, page=page, max_edge=1600)
        rendered = RenderedPage(png, "image/png", page, count, width, height, hashlib.sha256(pdf).hexdigest())
        return _native_box(pdf, rendered, excerpt)
    except (VisualEvidenceUnavailable, ValueError, OSError, RuntimeError):
        return None


def measure_excerpt_bbox(
    raw_pdf: bytes | None, rendered: RenderedPage, excerpt: str,
) -> tuple[BBox | None, str]:
    """Locate one unique word sequence. Never infer a rectangle from character counts."""
    try:
        if raw_pdf is not None:
            box = _native_box(raw_pdf, rendered, excerpt)
            if box is not None:
                return box, "pdf"
        words = _word_metadata("tesseract", ["stdin", "stdout", "tsv"], rendered.content)
        box = _unique_box(words, rendered, excerpt)
        if box is not None:
            return box, "ocr"
    except ValueError:
        # Another extractor missing one occurrence cannot disambiguate two matches.
        return None, "page"
    return None, "page"


def render_cited_page(
    bench, matter, store, document, *, page: int, excerpt: str, max_edge: int = 1600,
) -> RenderedPage:
    return render_document_page(
        bench, matter, store, document, page=page, max_edge=max_edge, excerpt=excerpt,
    )


def highlighted_png(rendered: RenderedPage) -> bytes | None:
    """Outline the measured region in a derivative, keeping the cached render untouched."""
    if not rendered.bbox:
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    with Image.open(io.BytesIO(rendered.content)) as original:
        image = original.convert("RGB")
        edges = tuple(round(n * size) for n, size in zip(rendered.bbox, image.size * 2, strict=True))
        ImageDraw.Draw(image, "RGBA").rectangle(
            edges, fill=(255, 202, 64, 60), outline=(168, 85, 0, 255), width=2,
        )
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue() if output.tell() <= MAX_VISUAL_IMAGE_BYTES else None
