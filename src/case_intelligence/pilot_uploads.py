"""Bounded, persistent localhost upload storage for the supervised pilot."""

from __future__ import annotations

from .container_evidence import ARCHIVE_MEDIA_TYPES, ARCHIVE_NOTICE
from .pilot_source_changes import SourceChanges


import hashlib
import os
import re
import sqlite3
import stat
import threading
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Iterable

from . import docx_extract
from .malware_scan import MalwareScanner
from .mobile_extract import mobile_sections
from .source_admission import LOAD_FILE_COMPLETION_MESSAGE, is_stored_load_file
from .upload_contracts import (
    MAX_FILES as MAX_FILES, MAX_FILE_BYTES, MAX_MEDIA_FILE_BYTES, MAX_UPLOAD_SESSION_ITEMS as MAX_UPLOAD_SESSION_ITEMS,
    MAX_UPLOAD_INTAKE_ITEMS as MAX_UPLOAD_INTAKE_ITEMS, MAX_UPLOAD_SESSION_BYTES, MAX_RAW_REQUEST_BYTES, MAX_TEXT_CHARS, MAX_TEXT_UTF8_BYTES,
    MAX_TEXT_LINES, MAX_TEXT_LINE_CHARS, MAX_TEXT_CHUNKS, TEXT_LINES_PER_CHUNK,
    PDF_TIMEOUT_SECONDS as PDF_TIMEOUT_SECONDS, MAX_PDF_PAGES as MAX_PDF_PAGES, MAX_PDF_PAGE_CHARS,
    MAX_PDF_TOTAL_CHARS, MAX_PDF_CHUNKS, MAX_OCR_PAGES, MAX_EXPANDED_OCR_PAGES, DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE, IMAGE_MEDIA_TYPES,
    EMAIL_MEDIA_TYPES, MOBILE_MEDIA_TYPES, SPREADSHEET_MEDIA_TYPES,
    AUDIO_MEDIA_TYPES as AUDIO_MEDIA_TYPES, VIDEO_MEDIA_TYPES as VIDEO_MEDIA_TYPES, UploadProblem,
    is_media_type, media_kind as media_kind,
    maximum_file_bytes, canonical_media_type as canonical_media_type,
)
from .pilot_records import PilotUnit, PilotDocument, PilotStoreChange
from .source_ocr import PdfOcrResult as PdfOcrResult, pdf_ocr_mode, _ocr_pdf_page, _combine_pdf_text
from .pilot_registry import SourceRegistryMixin
from .upload_admission import UploadAdmissionMixin
from .playback_jobs import PlaybackMixin
from .upload_contracts import (
    DOCUMENT_MEDIA_TYPES as DOCUMENT_MEDIA_TYPES, MEDIA_TYPES as MEDIA_TYPES,
    LoadFileUploadProblem as LoadFileUploadProblem, PlaybackChildStuck as PlaybackChildStuck,
    _ALLOWED as _ALLOWED, MAX_UPLOAD_CHUNK_BYTES as MAX_UPLOAD_CHUNK_BYTES,
    MAX_REQUEST_BYTES as MAX_REQUEST_BYTES, CHUNK_BYTES as CHUNK_BYTES,
)
from .source_playback import (
    _MediaProbe as _MediaProbe, _probe_media as _probe_media,
    _browser_playback_command,
)
from .pilot_records import (
    _PILOT_DOCUMENT_FIELDS as _PILOT_DOCUMENT_FIELDS,
    _LinkedSourceRegistration as _LinkedSourceRegistration,
)


class RawUploadLimitMiddleware:
    """Bound raw bytes before multipart parsing. Stream handoffs to the file spool."""

    def __init__(self, app, limit: int = MAX_RAW_REQUEST_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        limit = self.limit
        handoff = path == "/matters/restore-package"
        if handoff:
            from .portable_matter import MAX_PACKAGE_BYTES
            limit = MAX_PACKAGE_BYTES + 1024**2
        bounded_upload = handoff or path == "/matters/pilot/uploads" or bool(
            re.fullmatch(r"/matters/m-[0-9a-f]{12}/uploads", path)
        )
        if scope.get("type") != "http" or scope.get("method") != "POST" or not bounded_upload:
            await self.app(scope, receive, send)
            return
        lengths = [v for k, v in scope.get("headers", ()) if k.lower() == b"content-length"]
        try:
            if any(not v.isdigit() or int(v) > limit for v in lengths) or len(set(map(int, lengths))) > 1:
                raise ValueError
        except ValueError:
            await self._reject(send)
            return
        used = 0
        if handoff:
            from starlette.exceptions import HTTPException

            async def bounded_receive():
                nonlocal used
                message = await receive()
                used += len(message.get("body", b""))
                if used > limit:
                    raise HTTPException(413, "Package upload exceeds the handoff size limit.")
                return message

            return await self.app(scope, bounded_receive, send)
        messages: list[dict] = []
        while True:
            message = await receive()
            kind = message.get("type")
            if kind == "http.disconnect":
                await self._respond(send, 400, b"Upload interrupted. Choose the files and try again.")
                return
            if kind != "http.request":
                messages.append(message)
                continue
            used += len(message.get("body", b""))
            if used > limit:
                await self._reject(send)
                return
            messages.append(message)
            if not message.get("more_body", False):
                break
        buffered = iter(messages)

        async def replay():
            return next(buffered, {"type": "http.request", "body": b"", "more_body": False})

        await self.app(scope, replay, send)

    @staticmethod
    async def _respond(send, status: int, body: bytes) -> None:
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def _reject(self, send) -> None:
        await self._respond(send, 413, b"Upload request is too large. Choose fewer or smaller files.")


class PilotStore(
    SourceRegistryMixin, UploadAdmissionMixin, PlaybackMixin,
):
    """Transactional per-matter source registry with atomic legacy migration."""

    def __init__(
        self, root: Path, *,
        document_file_limit: int = MAX_FILE_BYTES, media_file_limit: int = MAX_MEDIA_FILE_BYTES,
        upload_session_limit: int = MAX_UPLOAD_SESSION_BYTES,
        on_change: Callable[[PilotStoreChange], None] | None = None,
        mutation_lock: threading.RLock | None = None, malware_scanner: MalwareScanner | None = None,
        malware_scan_mode: str = "extended", read_only: bool = False,
        write_check: Callable[[], None] | None = None,
    ) -> None:
        self._lock = mutation_lock or threading.RLock()
        self._retired = False
        self._read_only = read_only
        self._write_check = write_check
        self._registry: sqlite3.Connection | None = None
        self.document_file_limit = int(document_file_limit)
        self.media_file_limit = int(media_file_limit)
        self.upload_session_limit = int(upload_session_limit)
        self._on_change = on_change
        # Counts committed registry changes so derived views can tell when to rebuild.
        self.revision = 0
        self.malware_scanner = malware_scanner
        self.malware_scan_mode = malware_scan_mode.strip().casefold()
        if self.malware_scan_mode not in {"disabled", "extended", "all"}:
            raise ValueError("invalid malware scan mode")
        if (
            min(self.document_file_limit, self.media_file_limit, self.upload_session_limit) <= 0
            or max(self.document_file_limit, self.media_file_limit) > self.upload_session_limit
        ):
            raise ValueError("pilot upload limits are invalid")
        self.root = Path(root)
        if self.root.exists() and self.root.is_symlink():
            raise RuntimeError("pilot storage cannot be a symbolic link")
        self.files = self.root / "files"
        self.staging = self.root / "staging"
        self.incoming = self.root / "incoming"
        self.derived = self.root / "derived"
        self.quarantine_root = self.root / "quarantine"
        self.manifest_path = self.root / "manifest.json"
        self.registry_path = self.root / "source-registry.sqlite3"
        self.documents: dict[str, PilotDocument] = {}
        if read_only:
            from .pilot_source_access import load_readonly_registry
            load_readonly_registry(self)
            self.source_changes = SourceChanges(self)
            return
        self._ensure_writable()
        self.root.mkdir(parents=True, exist_ok=True)
        self.files.mkdir(exist_ok=True)
        self.staging.mkdir(exist_ok=True)
        self.incoming.mkdir(exist_ok=True)
        self.derived.mkdir(exist_ok=True)
        self.quarantine_root.mkdir(exist_ok=True)
        for directory in (self.files, self.staging, self.incoming, self.derived, self.quarantine_root):
            if directory.is_symlink() or not directory.is_dir():
                raise RuntimeError("pilot storage directory is unsafe")
        self._reconcile_staging()
        self._load()
        self.source_changes = SourceChanges(self)

    @contextmanager
    def mutation_guard(self):
        """Share the source mutation boundary with durable result writers."""

        with self._lock:
            yield

    def _ensure_active(self) -> None:
        if self._retired:
            raise UploadProblem("This matter is being deleted and no longer accepts source changes.", 409)

    def _ensure_writable(self) -> None:
        self._ensure_active()
        if self._read_only:
            raise UploadProblem("This source snapshot is read-only.", 409)
        if self._write_check is not None:
            self._write_check()

    def maximum_file_bytes(self, suffix: str) -> int:
        return maximum_file_bytes(
            suffix, document_limit=self.document_file_limit, media_limit=self.media_file_limit,
        )

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _digest_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _expanded_ocr_limit() -> int:
        try:
            configured = int(os.getenv("CASE_INTELLIGENCE_MAX_OCR_PAGES", str(MAX_EXPANDED_OCR_PAGES)))
        except ValueError:
            configured = MAX_EXPANDED_OCR_PAGES
        return min(max(configured, 1), MAX_EXPANDED_OCR_PAGES)

    @staticmethod
    def _text_strength(value: str) -> int:
        return sum(character.isalnum() for character in value)

    def _extract(
        self, document: PilotDocument, path: Path | None = None,
        progress: Callable[[str, int, int], None] | None = None,
        *, ocr_mode_override: str | None = None,
    ) -> None:
        source = path or (self.files / document.stored_name)
        archive = document.media_type in ARCHIVE_MEDIA_TYPES.values()
        if archive or is_stored_load_file(document.origin, document.media_type, document.display_name):
            self._drop_units(document)
            document.page_count = document.completed_units = document.total_units = 0
            document.state = "ready"
            document.message = ARCHIVE_NOTICE if archive else LOAD_FILE_COMPLETION_MESSAGE
            document.processing_stage = "Stored without searchable text"
            return
        if is_media_type(document.media_type):
            raise UploadProblem("Media sources must use the transcription queue.")
        if document.media_type in IMAGE_MEDIA_TYPES:
            from .extended_extract import extract_image

            try:
                sections, frame_count = extract_image(source, document.media_type)
            except ValueError as exc:
                raise UploadProblem(str(exc)) from exc
            document.units = [
                asdict(
                    PilotUnit(
                        section.number, section.text, excerpt_digest=self._digest_text(section.text),
                        location_label=section.label,
                    )
                )
                for section in sections
            ]
            document.page_count = frame_count
            document.state = "ready"
            document.message = (
                f"{frame_count} image frame{'s' if frame_count != 1 else ''} ready; "
                f"{len(sections)} searchable text section"
                f"{'s' if len(sections) != 1 else ''} recognized"
                if sections
                else f"{frame_count} image frame{'s' if frame_count != 1 else ''} ready; no searchable text was recognized"
            )
            if document.media_type == "image/tiff" and len(sections) < frame_count:
                seen = {section.number for section in sections}
                missing = ", ".join(str(n) for n in range(1, frame_count + 1) if n not in seen)
                document.message += f". No OCR available for frames {missing}."
            if progress is not None:
                progress("Recognizing image text", frame_count, frame_count)
            return
        if document.media_type in EMAIL_MEDIA_TYPES:
            from .extended_extract import extract_email

            try:
                sections = extract_email(source)
            except ValueError as exc:
                raise UploadProblem(str(exc)) from exc
            document.units = [
                asdict(
                    PilotUnit(
                        section.number, section.text, excerpt_digest=self._digest_text(section.text),
                        location_label=section.label,
                    )
                )
                for section in sections
            ]
            document.page_count = len(sections)
            document.state = "ready"
            document.message = (
                f"Email ready with {len(sections)} review section"
                f"{'s' if len(sections) != 1 else ''}"
            )
            if progress is not None:
                progress("Reading email", len(sections), len(sections))
            return
        mobile = document.media_type in MOBILE_MEDIA_TYPES.values()
        if mobile or document.media_type in SPREADSHEET_MEDIA_TYPES:
            from .extended_extract import extract_delimited, extract_xlsx

            try:
                if mobile:
                    sections, gaps = mobile_sections(source, Path(document.display_name).suffix.casefold())
                elif document.media_type == "text/csv":
                    sections = extract_delimited(source, ",")
                elif document.media_type == "text/tab-separated-values":
                    sections = extract_delimited(source, "\t")
                else:
                    sections = extract_xlsx(source)
            except ValueError as exc:
                raise UploadProblem(str(exc)) from exc
            document.units = [
                asdict(
                    PilotUnit(
                        section.number, section.text, excerpt_digest=self._digest_text(section.text),
                        location_label=section.label,
                    )
                )
                for section in sections
            ]
            document.page_count = len(sections)
            document.state = "ready"
            document.message = (
                f"Mobile export. {len(sections)} events, {gaps} review gaps. Inspect the original report."
                if mobile else
                f"Spreadsheet ready with {len(sections)} review section"
                f"{'s' if len(sections) != 1 else ''}; formulas were not executed"
            )
            if progress is not None:
                progress("Reading mobile export" if mobile else "Reading spreadsheet", len(sections), len(sections))
            return
        if document.media_type == "application/pdf":
            from .native_pdf import extract_pdf_pages

            try:
                pages = extract_pdf_pages(source)
            except ValueError as exc:
                message = str(exc)
                if "Encrypted PDFs" in message:
                    raise UploadProblem(message) from exc
                if "exceeds" in message or "timed out" in message or "could not start" in message:
                    raise UploadProblem(message) from exc
                raise UploadProblem("That PDF is damaged or malformed. Check the file and try again.") from exc
            ocr_mode = ocr_mode_override if ocr_mode_override in {"expanded", "selective", "off"} else pdf_ocr_mode()
            ocr_limit = MAX_OCR_PAGES if ocr_mode == "selective" else self._expanded_ocr_limit()
            attempted = 0
            native_pages = 0
            outcomes: dict[str, int] = {}
            # Native extraction has already passed these bounds. OCR additions
            # must share them rather than multiplying the document text budget.
            total_chars = sum(len(page.text.strip()) for page in pages)
            units: list[PilotUnit] = []
            for page in pages:
                text = page.text.strip()
                native_pages += bool(text)
                candidate = (
                    self._text_strength(text) < 20
                    or getattr(page, "image_coverage", 0.0) >= 0.10
                    or not getattr(page, "image_evidence_known", False)
                )
                if candidate:
                    if ocr_mode == "off":
                        outcome = "disabled"
                    elif ocr_mode == "selective" and text:
                        outcome = "selection"
                    elif attempted >= ocr_limit:
                        outcome = "page_limit"
                    else:
                        attempted += 1
                        # Native words let orientation retries ignore an
                        # upright stamp; pages without them keep the plain call.
                        result = (
                            _ocr_pdf_page(source, page.page_number, native_text=text)
                            if text else _ocr_pdf_page(source, page.page_number)
                        )
                        outcome = result.status
                        if result.status == "recognized":
                            combined = _combine_pdf_text(text, result.text)
                            addition = len(combined) - len(text)
                            if (
                                len(combined) > MAX_PDF_PAGE_CHARS
                                or total_chars + addition > MAX_PDF_TOTAL_CHARS
                            ):
                                outcome = "output_limit"
                            else:
                                total_chars += addition
                                text = combined
                    outcomes[outcome] = outcomes.get(outcome, 0) + 1
                if text:
                    units.append(PilotUnit(page.page_number, text, excerpt_digest=self._digest_text(text)))
                if progress is not None:
                    progress("Recognizing pages" if attempted else "Extracting pages", page.page_number, len(pages))
            if len(units) > MAX_PDF_CHUNKS:
                raise UploadProblem("That PDF contains too many searchable sections.")
            document.units = [asdict(unit) for unit in units]
            document.page_count = len(pages)
            document.state = "ready" if units else "needs_ocr"
            notes = [
                f"{len(units)} of {len(pages)} pages with searchable text",
                f"native text on {native_pages}",
                f"OCR attempted on {attempted}",
            ]
            labels = {
                "recognized": "OCR returned text",
                "disabled": "OCR skipped (disabled)",
                "selection": "OCR skipped (selective mode)",
                "page_limit": "OCR skipped (page limit)",
                "timed_out": "OCR timed out",
                "failed": "OCR failed",
                "no_text": "OCR returned no text",
                "output_limit": "OCR text/raster limit reached",
            }
            notes.extend(f"{label}: {outcomes[key]}" for key, label in labels.items() if outcomes.get(key))
            notes.append("Complete page reading is not established.")
            document.message = ("Needs OCR. " if not units else "") + "; ".join(notes)
            return
        if document.media_type in (DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE):
            word = document.media_type == DOCX_MEDIA_TYPE
            label = "DOCX" if word else "PPTX"
            try:
                extractor = docx_extract.extract_docx_sections if word else docx_extract.extract_pptx_sections
                sections = extractor(source)
            except ValueError as exc:
                message = str(exc)
                if "exceeds" in message or "timed out" in message:
                    raise UploadProblem(message) from exc
                raise UploadProblem(f"That {label} is damaged or malformed. Check the file and try again.") from exc
            if not sections:
                raise UploadProblem(f"The {label} contains no searchable text.")
            units = [
                PilotUnit(
                    section.section_number, section.text, excerpt_digest=self._digest_text(section.text),
                    location_label="" if word else f"Slide {section.slide}",
                )
                for section in sections
            ]
            document.units = [asdict(unit) for unit in units]
            document.page_count = len(units)
            document.state = "ready"
            document.message = (
                f"{len(units)} section{'s' if len(units) != 1 else ''} ready and searchable"
            )
            if progress is not None:
                progress("Extracting sections", len(units), len(units))
            return
        units, document.page_count = self.text_units(source)
        document.units = [asdict(unit) for unit in units]
        document.state = "ready"
        document.message = f"{document.page_count} lines ready and searchable"
        # TXT progress uses chunks. Physical line counts include blank blocks.
        document.completed_units = document.total_units = len(units)
        if progress is not None:
            progress("Extracting text", len(units), len(units))

    @classmethod
    def text_units(cls, source: Path) -> tuple[list[PilotUnit], int]:
        """Read bounded TXT units and the original physical line count without opening a registry."""
        raw = cls._read_regular_file(source, MAX_TEXT_UTF8_BYTES)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
            raise UploadProblem("TXT files must be valid UTF-8, not UTF-16 or UTF-32.")
        if b"\x00" in raw:
            raise UploadProblem("TXT files cannot contain NUL or binary content.")
        try:
            text = raw.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise UploadProblem("TXT files must be valid UTF-8 text.") from exc
        if len(text) > MAX_TEXT_CHARS:
            raise UploadProblem("That text file contains too many characters.")
        lines = text.splitlines()
        if len(lines) > MAX_TEXT_LINES:
            raise UploadProblem("That text file contains too many lines.")
        if any(len(line) > MAX_TEXT_LINE_CHARS for line in lines):
            raise UploadProblem("That text file contains a line that is too long.")
        units: list[PilotUnit] = []
        for start in range(0, len(lines), TEXT_LINES_PER_CHUNK):
            block = lines[start:start + TEXT_LINES_PER_CHUNK]
            if any(line.strip() for line in block):
                excerpt = "\n".join(block)
                units.append(PilotUnit(len(units) + 1, excerpt, start + 1, start + len(block), cls._digest_text(excerpt)))
                if len(units) > MAX_TEXT_CHUNKS:
                    raise UploadProblem("That text file contains too many searchable sections.")
        if not units:
            raise UploadProblem("The text file contains no searchable text.")
        return units, len(lines)

    def prepare_browser_playback(
        self, document_id: str, source_version_id: str, *, maximum_output_bytes: int,
        cancelled: Callable[[], bool], force_full: bool = False,
    ) -> PilotDocument:
        """Select the bounded command builder for this playback attempt."""
        return self._prepare_browser_playback(
            document_id, source_version_id, maximum_output_bytes=maximum_output_bytes,
            cancelled=cancelled, force_full=force_full, build_command=_browser_playback_command,
        )

    def process(
        self, document_id: str, *,
        staged_source: Path | None = None, staged_digest: str = "",
        progress: Callable[[str, int, int], None] | None = None,
        ocr_mode_override: str | None = None,
    ) -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            source = staged_source or (self.files / document.stored_name)
            if document.origin == "upload" and not self._stored_file_matches(source, document):
                document.state = "changed"
                document.message = "Stored file changed after processing. Remove it and upload the intended file again."
                self._drop_units(document)
                self._save((document_id,))
                raise UploadProblem(document.message, 409)
            if document.origin == "registered":
                if staged_source is None or not staged_digest:
                    raise UploadProblem("The registered source could not be staged safely.")
                document.digest = staged_digest
            self._drop_units(document)
            document.state = "processing"
            document.message = "Processing…"
            document.processing_stage = "Extracting text"
            document.completed_units = 0
            document.total_units = 0
            self._save((document_id,))

        def report(stage: str, completed: int, total: int) -> None:
            with self._lock:
                self._ensure_writable()
                document.processing_stage = stage
                document.completed_units = completed
                document.total_units = total
                # SQLite is the granular progress ledger. Persisting the complete
                # per-matter manifest for every page creates quadratic write
                # amplification on large matters; the final state boundary below
                # remains fsync-backed and startup safely requeues interrupted work.
            if progress is not None:
                progress(stage, completed, total)

        try:
            self._extract(document, source, report, ocr_mode_override=ocr_mode_override)
        except UploadProblem as exc:
            with self._lock:
                self._ensure_writable()
                document.state = "failed"
                document.message = str(exc)
                document.processing_stage = "Needs attention"
                document.page_count = 0
                self._drop_units(document)
                self._save((document_id,))
            raise
        with self._lock:
            self._ensure_writable()
            document.processing_stage = ("Stored without searchable text" if document.media_type in ARCHIVE_MEDIA_TYPES.values() or is_stored_load_file(
                document.origin, document.media_type, document.display_name) else "Ready")
            self._save((document_id,))
        return document

    def reprocess_pdf_with_ocr(self, document_id: str) -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if document.media_type != "application/pdf" or document.origin != "upload":
                raise UploadProblem("Re-OCR is available only for uploaded PDF documents.", 409)
        return self.process(document_id, ocr_mode_override="expanded")

    def retry(self, document_id: str) -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if document.state not in {"failed", "needs_ocr"}:
                raise UploadProblem(
                    "This source cannot be retried. Remove it and upload the intended file again.",
                    409,
                )
            source = self.files / document.stored_name
            if not self._stored_file_matches(source, document):
                document.state = "changed"
                document.message = "Stored file changed after processing. Remove it and upload the intended file again."
                document.units = []
                self._save((document_id,))
                raise UploadProblem(document.message, 409)
        try:
            return self.process(document_id)
        except UploadProblem:
            return self.get(document_id)

    def get(self, document_id: str) -> PilotDocument:
        self._ensure_active()
        document = self.documents.get(document_id)
        if document is None:
            raise KeyError(document_id)
        return document

    def mark_failed(self, document_id: str, message: str, *, stage: str = "Needs attention") -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            document.state = "failed"
            document.message = message[:240]
            document.processing_stage = stage
            self._drop_units(document)
            self._save((document_id,))
            return document

    @staticmethod
    def action_token(document: PilotDocument) -> str:
        return hashlib.sha256(
            ("pilot-action\x00" + document.document_id + "\x00" + document.version_id).encode("utf-8")
        ).hexdigest()[:32]

    def get_by_action_token(self, token: str) -> PilotDocument:
        self._ensure_active()
        matches = [item for item in self.documents.values() if self.action_token(item) == token]
        if len(matches) != 1:
            raise KeyError(token)
        return matches[0]

    def ready_documents(self) -> Iterable[PilotDocument]:
        with self._lock:
            self._ensure_active()
            return tuple(item for item in self.documents.values() if item.state == "ready")

    def document_count(self) -> int:
        with self._lock:
            self._ensure_active()
            return len(self.documents)

    def remove(self, document_id: str) -> None:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if document.stored_name:
                target = self.files / document.stored_name
                if target.parent != self.files or target.is_symlink():
                    raise RuntimeError("pilot removal refused")
                if target.exists():
                    mode = target.stat(follow_symlinks=False).st_mode
                    if not stat.S_ISREG(mode):
                        raise RuntimeError("pilot removal refused")
                    target.unlink()
                    self._fsync_directory(self.files)
            self._drop_units(document)
            if document.playback_name and re.fullmatch(
                r"[0-9a-f]{32}\.playback\.mp4", document.playback_name
            ):
                (self.derived / document.playback_name).unlink(missing_ok=True)
                self._fsync_directory(self.derived)
            del self.documents[document_id]
            self._save((), removed_document_ids=(document_id,))

    def _close_registry_locked(self) -> None:
        if self._registry is not None:
            self._registry.close()
            self._registry = None

    def close(self) -> None:
        """Close the per-matter registry after background users have stopped."""

        with self._lock:
            self._close_registry_locked()
            self._retired = True

    def quarantine(self, destination: Path) -> Path:
        """Atomically retire this owned source root onto the same storage boundary."""

        target = Path(destination)
        with self._lock:
            self._ensure_writable()
            if self.root.is_symlink() or not self.root.is_dir():
                raise RuntimeError("matter source storage is unsafe")
            if target.exists() or target.is_symlink():
                raise RuntimeError("matter purge quarantine already exists")
            if target.parent.is_symlink() or not target.parent.is_dir():
                raise RuntimeError("matter purge quarantine is unsafe")
            self._close_registry_locked()
            os.replace(self.root, target)
            self._fsync_directory(target.parent)
            self._fsync_directory(self.root.parent)
            self._retired = True
        return target


def securely_delete_owned_tree(path: Path, *, allowed_parent: Path) -> None:
    """Delete one exact owned quarantine tree without following symbolic links."""

    target = Path(path)
    boundary = Path(allowed_parent)
    if target.parent != boundary or target == boundary:
        raise RuntimeError("matter purge path escaped its storage boundary")
    if boundary.is_symlink() or not boundary.is_dir():
        raise RuntimeError("matter purge boundary is unsafe")
    if target.is_symlink():
        raise RuntimeError("matter purge tree is unsafe")
    if not target.exists():
        return
    if not target.is_dir():
        raise RuntimeError("matter purge tree is unsafe")

    def delete_directory(directory: Path) -> None:
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError("matter purge tree contains an unsafe directory")
        with os.scandir(directory) as entries:
            children = tuple(entries)
        for entry in children:
            child = directory / entry.name
            if entry.is_symlink():
                raise RuntimeError("matter purge tree contains a symbolic link")
            mode = entry.stat(follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                delete_directory(child)
            elif stat.S_ISREG(mode):
                child.unlink()
            else:
                raise RuntimeError("matter purge tree contains an unexpected file type")
        directory.rmdir()

    delete_directory(target)
    PilotStore._fsync_directory(boundary)
