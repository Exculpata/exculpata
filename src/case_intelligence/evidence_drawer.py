"""Read one admitted source unit in the matter, including its original locator."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import threading

from fastapi import Depends, HTTPException, Query, Request

from .citation_highlight import has_readable_highlight, highlight_segments, low_content
from .pilot_uploads import UploadProblem, is_media_type
from .review_navigation import query_url


@dataclass(frozen=True)
class SupportView:
    source_name: str
    kind: str
    location: str
    position_label: str
    lines: tuple[str, ...]
    previous_href: str
    next_href: str
    support_token: str
    evidence_kind: str
    source_review_href: str
    playback_href: str
    playback_media_type: str
    player_kind: str
    start_ms: int
    end_ms: int
    autoplay: bool
    excerpt_digest: str
    source_digest: str
    version: str
    extraction: str
    document_id: str

    @property
    def highlighted_lines(self) -> tuple[tuple[tuple[str, bool], ...], ...]:
        # Mark readable cited text only; OCR symbol noise stays visible unmarked.
        return highlight_segments(self.lines)

    @property
    def has_readable_highlight(self) -> bool:
        return has_readable_highlight(self.highlighted_lines)


def support_view(bench, matter, token, document, units, index, *, conversation_id="", autoplay=False, digest=None):
    """Full-page links and asynchronous previews resolve the same support."""
    unit = units[index]
    if digest is not None and (digest != unit.excerpt_digest or hashlib.sha256(unit.text.encode()).hexdigest() != digest):
        raise HTTPException(409, "The cited text has changed. Open the current source to review it.",
                            headers={"Cache-Control": "no-store"})
    media = is_media_type(document.media_type)
    kind = bench._kind(document)
    source = f"/matters/{matter.slug}/sources/{bench.source_store(matter).action_token(document)}"
    # Saved evidence uses the retriever's canonical locator. The reader can
    # also describe the extracted section (e.g. an email body or a sheet).
    location = bench._candidate(matter, document, unit, index + 1).citation
    position = unit.location
    start = end = 0
    href = query_url(source, unit=str(index + 1))
    if media:
        position = f"Transcript passage {index + 1} of {len(units)}"
        segments = bench.workspace.transcript_segments(
            matter.matter_id, document.document_id, document.version_id)
        if index < len(segments) and (segments[index].current_revision
                                     or segments[index].speaker_identity_state == "confirmed"):
            position += " · current reviewed text"
        start = max(int(unit.start_ms or unit.line_start or 0), 0)
        end = max(int(unit.end_ms or unit.line_end or start), start)
        href = query_url(source, start_ms=str(start)) + f"#segment-{index + 1}"
        if bench.playback is not None and document.has_video:
            document = bench.playback.ensure(matter, document)
    elif kind in {"DOCX", "PDF"}:
        position = f"{location} of {document.page_count or len(units)}"

    def adjacent(target):
        if not 0 <= target < len(units):
            return ""
        candidate = bench._candidate(matter, document, units[target], target + 1)
        return query_url(f"/matters/{matter.slug}", support=bench._support_token(candidate),
                         conversation=conversation_id, play="1" if media else "") + "#support-pane"

    return SupportView(
        document.display_name, kind, location, position, tuple(unit.text.splitlines()) or (unit.text,),
        adjacent(index - 1), adjacent(index + 1), token, "transcript" if media else "document", href,
        source + "/content" if media else "",
        (document.playback_media_type if document.playback_state in {"original", "ready"} else "")
        or document.media_type, "video" if document.has_video else "audio", start, end, autoplay,
        unit.excerpt_digest, document.digest, document.version_id, document.message, document.document_id,
    )

def _measured_boxes(tsv, png, text, start, end):
    """Accept a placement only when page shape and the full word stream agree."""
    width, height = struct.unpack(">II", png[16:24])
    page = None
    words, boxes = [], []
    def nonspace(value):
        return "".join(value.split())
    first = len(nonspace(text[:start]))
    last = len(nonspace(text[:end]))
    cursor = 0
    for row in tsv.splitlines()[1:]:
        fields = row.split("\t", 11)
        if len(fields) != 12 or fields[0] not in {"1", "5"}:
            continue
        x, y, w, h = map(float, fields[6:10])
        if fields[0] == "1":
            if page or not (w > 0 and h > 0 and abs(w * height - h * width) <= w + h):
                return []
            page = w, h
            continue
        if not page or not (0 <= x < x + w <= page[0] and 0 <= y < y + h <= page[1]):
            return []
        word = nonspace(fields[11])
        words.append(word)
        if cursor < last and cursor + len(word) > first:
            if boxes and boxes[-1][1] == y and boxes[-1][3] == h and 0 <= x - boxes[-1][2] < h:
                boxes[-1][2] = x + w
            else:
                boxes.append([x, y, x + w, h])
        cursor += len(word)
    if "".join(words) != nonspace(text) or len(boxes) > 2000:
        return []
    return [tuple(round(100 * value / scale, 4)
                  for value, scale in zip((x, y, right - x, h), page * 2))
            for x, y, right, h in boxes]


def _page_image(data, unit, start, end):
    """Raster and text geometry come from the same verified bytes and crop box."""
    image = ""
    try:
        with tempfile.TemporaryDirectory() as directory:
            def render(command, *args):
                subprocess.run(
                    ["/usr/bin/prlimit", "--as=536870912", "--fsize=12582912", "--core=0",
                     "--", "/usr/bin/" + command, "-cropbox", "-f", str(unit.number),
                     "-l", str(unit.number), *args],
                    input=data, cwd=directory, timeout=6, check=True,
                    env={"LANG": "C.UTF-8", "HOME": directory, "TMPDIR": directory},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            raster = Path(directory, "page")
            render("pdftoppm", "-scale-to", "1500", "-singlefile", "-png", "-", raster)
            png = raster.with_suffix(".png").read_bytes()
            if png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 24:
                image = base64.b64encode(png).decode("ascii")
                if start or end < len(unit.text) or not low_content(unit.text):
                    table_path = raster.with_suffix(".tsv")
                    render("pdftotext", "-tsv", "-", table_path)
                    table = table_path.read_text(encoding="utf-8")
                    return image, _measured_boxes(table, png, unit.text, start, end)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return image, []


def install_evidence_drawer(app, context, refresh_authority, audit_support):
    from .pilot_uploads import MAX_FILE_BYTES

    rendering = threading.BoundedSemaphore(2)

    @app.get("/matters/{slug}/evidence/{token}", dependencies=[Depends(context.require_matter_response_lease)])
    def evidence(request: Request, slug: str, token: str, unit: int = Query(1, ge=1),
                 digest: str = Query("", max_length=64), start: int = Query(0, ge=0),
                 end: int = Query(0, ge=0), play: bool = False):
        matter = context.response_lease_matter(request, slug)
        actor = context.auth_context(request)
        bench = context.bench
        store = bench.source_store(matter)
        image, boxes = "", []
        try:
            with store.mutation_guard():
                if len(token) == 32:
                    document = store.get_by_action_token(token)
                    units, index = document.parsed_units(), unit - 1
                    if document.state != "ready" or index >= len(units):
                        raise KeyError(token)
                    token = bench._support_token(bench._candidate(matter, document, units[index], unit))
                else:
                    document, units, index = bench._find_support(matter, token, store=store)
                selected = units[index]
                view = support_view(bench, matter, token, document, units, index, autoplay=play,
                                    digest=digest or selected.excerpt_digest)
                render = view.kind == "PDF" and document.origin == "upload" and document.size <= MAX_FILE_BYTES
                if document.origin == "upload":
                    path = store.source_path(document.document_id, verify_digest=not render)
                else:
                    bench.source_registry.verify(document)
            end = end or len(selected.text)
            if not 0 <= start < end <= len(selected.text):
                raise HTTPException(409, "This text range is unavailable.")
            if render:
                with rendering:
                    data = store._read_regular_file(path, MAX_FILE_BYTES)
                    if hashlib.sha256(data).hexdigest() != view.source_digest:
                        raise HTTPException(409, "Source changed after intake.")
                    image, boxes = _page_image(data, selected, start, end)
        except KeyError as exc:
            raise HTTPException(404, "Source support is unavailable.") from exc
        except (UploadProblem, OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "The original could not be checked.") from exc
        administrator = getattr(request.state, "administrator_matter_override", None) == matter.matter_id
        refresh_authority(request, slug, actor, administrator)
        audit_support(request, matter)
        response = context.templates.TemplateResponse(
            request=request, name="evidence_drawer.html", headers={"Cache-Control": "no-store"},
            context={"matter": matter, "support": view, "fragment": True, "image": image, "boxes": boxes,
                     "focus": (selected.text[:start], selected.text[start:end], selected.text[end:])
                     if start or end < len(selected.text) else None,
                     "csrf_token": actor.csrf_token,
                     "administrator_view": administrator})
        return context.transfer_matter_response_lease(request, response, through_send=True)
