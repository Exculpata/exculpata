"""Validated transport, staging, malware scanning and final linked and uploaded source admission."""
from __future__ import annotations

from .container_evidence import ARCHIVE_MEDIA_TYPES, MAX_MEMBER, validate_archive
import hashlib
import os
import stat
import unicodedata
import uuid
from errno import ENOSYS, EOPNOTSUPP, EPERM, EXDEV
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import BinaryIO, Callable, Iterable
from .managed_storage import format_bytes
from .malware_scan import scanner_status
from .source_admission import (
    LOAD_FILE_SUFFIXES, LoadFileAdmissionError, StagedUploadChanged, scan_verified_upload,
    validate_load_file,
)
from .upload_contracts import (
    MAX_REQUEST_BYTES, MAX_UPLOAD_CHUNK_BYTES, CHUNK_BYTES, MAX_DISPLAY_NAME_BYTES, DOCUMENT_MEDIA_TYPES,
    EXTENDED_SOURCE_SUFFIXES, MEDIA_TYPES, _ALLOWED, _MEDIA_TYPE_ALIASES, _BIDI, _RESERVED, _STAGE_NAME,
    _UPLOAD_ITEM_ID, UploadProblem, LoadFileUploadProblem,
)
from .pilot_records import _LinkedSourceRegistration, PilotDocument
from .source_playback import _MediaProbe, _queued_playback_message, _probe_media


class UploadAdmissionMixin:
    def malware_scan_status(self) -> dict[str, object]:
        try:
            quarantined = sum(
                1
                for item in self.quarantine_root.iterdir()
                if item.is_file() and not item.is_symlink()
            )
        except OSError:
            quarantined = 0
        status = scanner_status(self.malware_scanner)
        return {
            "mode": self.malware_scan_mode,
            "available": status.ready,
            "state": status.state,
            "engine": status.engine,
            "engine_version": status.engine_version,
            "signature_version": status.signature_version,
            "signature_updated_at": status.signature_updated_at,
            "message": status.message,
            "quarantined": quarantined,
        }

    def _scan_required(self, suffix: str) -> bool:
        return self.malware_scan_mode == "all" or (
            self.malware_scan_mode == "extended" and suffix in EXTENDED_SOURCE_SUFFIXES
        )

    def _scan_staged(self, path: Path, suffix: str, expected_digest: str, *, ephemeral=False) -> None:
        if not self._scan_required(suffix):
            return
        if self.malware_scanner is None:
            raise UploadProblem(
                "Security scanning is temporarily unavailable. This file was not added.",
                503,
            )
        try:
            result = scan_verified_upload(
                path, expected_digest=expected_digest,
                maximum_bytes=self.maximum_file_bytes(suffix), scan=self.malware_scanner.scan,
            )
        except StagedUploadChanged as exc:
            raise UploadProblem("The uploaded file changed during security verification. Choose it again.", 409) from exc
        if result.state == "clean":
            return
        if result.state == "infected":
            if ephemeral:
                raise UploadProblem("Security scanning detected malware. Inspection stopped.", 422)
            destination = self.quarantine_root / f"{uuid.uuid4().hex}.blocked"
            try:
                os.replace(path, destination)
                os.chmod(destination, 0o600, follow_symlinks=False)
                self._fsync_directory(self.quarantine_root)
                self._fsync_directory(path.parent)
            except OSError as exc:
                raise UploadProblem(
                    "Unsafe content was detected, but isolation did not finish. "
                    "Ask an administrator to inspect managed storage.",
                    503,
                ) from exc
            raise UploadProblem(
                "This file was isolated because security scanning detected malware.",
                422,
            )
        raise UploadProblem(
            "Security scanning could not verify this file. This file was not added.",
            503,
        )

    @classmethod
    def _validate_load_file(cls, path: Path, suffix: str) -> None:
        if suffix in ARCHIVE_MEDIA_TYPES:
            try:
                validate_archive(cls._read_regular_file(path, MAX_MEMBER), suffix)
            except (OSError, ValueError) as exc:
                raise UploadProblem("The archive directory is unsupported, damaged or too large.", 422) from exc
        if suffix in LOAD_FILE_SUFFIXES:
            try:
                validate_load_file(path, suffix=suffix)
            except LoadFileAdmissionError as exc:
                raise LoadFileUploadProblem(exc) from None

    def inspect_staged_load_file(self, path: Path, suffix: str, digest: str, read_validated):
        """Apply current admission policy to an ephemeral index without saving a source."""
        def inspect_selected(bound, validated_suffix):
            with bound.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                    raise UploadProblem("The selected file changed. Choose the file again.", 409)
            return read_validated(bound, validated_suffix)

        with self.mutation_guard():
            self._ensure_writable()
            self._scan_staged(path, suffix, digest, ephemeral=True)
            try:
                return validate_load_file(path, suffix=suffix, read_validated=inspect_selected)
            except LoadFileAdmissionError as exc:
                raise LoadFileUploadProblem(exc) from None

    def _reconcile_staging(self) -> None:
        directory_fd = os.open(self.staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(self.staging) as entries:
                for entry in entries:
                    if not _STAGE_NAME.fullmatch(entry.name):
                        continue
                    # unlink removes a link/FIFO itself and never follows it.
                    try:
                        os.unlink(entry.name, dir_fd=directory_fd)
                    except IsADirectoryError:
                        raise RuntimeError("pilot staging contains an unexpected directory")
        finally:
            os.close(directory_fd)
        self._fsync_directory(self.staging)

    @staticmethod
    def validate_name(name: str) -> tuple[str, str, str]:
        normalized = unicodedata.normalize("NFC", name or "")
        bad = "Each file must have a normal filename without folders or special path characters."
        if not normalized or not normalized.strip() or len(normalized.encode("utf-8")) > MAX_DISPLAY_NAME_BYTES:
            raise UploadProblem(bad)
        if normalized != normalized.rstrip(" .") or normalized in {".", ".."}:
            raise UploadProblem(bad)
        windows = PureWindowsPath(normalized)
        if windows.is_absolute() or windows.drive or normalized.startswith(("/", "\\")):
            raise UploadProblem(bad)
        if any(character in normalized for character in "/\\:"):
            raise UploadProblem(bad)
        if any(unicodedata.category(character) in {"Cc", "Cf"} or character in _BIDI for character in normalized):
            raise UploadProblem(bad)
        stem = normalized.split(".", 1)[0].rstrip(" .").upper()
        if stem in _RESERVED:
            raise UploadProblem(bad)
        suffix = Path(normalized).suffix.casefold()
        if suffix not in _ALLOWED:
            raise UploadProblem(
                "Supported sources are PDF, DOCX, UTF-8 TXT, JPEG, PNG, TIFF, "
                "EML, ZIP, TAR, CSV, TSV, XLSX, DAT, OPT, LFP, DII, WAV, MP3, M4A, OGG, Opus, MP4, MOV, and WebM."
            )
        key = normalized.rstrip(" .").casefold()
        return normalized, suffix, key

    @classmethod
    def validate_relative_upload_path(cls, value: str) -> tuple[str, str, str, str]:
        normalized = unicodedata.normalize("NFC", value or "")
        bad = "Each selected file must have a safe relative folder and filename."
        if (
            not normalized
            or len(normalized.encode("utf-8")) > 2_048
            or normalized.startswith(("/", "\\"))
            or "\\" in normalized
            or ":" in normalized
        ):
            raise UploadProblem(bad)
        path = PurePosixPath(normalized)
        if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
            raise UploadProblem(bad)
        for part in path.parts[:-1]:
            if (
                not part.strip()
                or len(part.encode("utf-8")) > MAX_DISPLAY_NAME_BYTES
                or part != part.rstrip(" .")
                or any(
                    unicodedata.category(character) in {"Cc", "Cf"} or character in _BIDI
                    for character in part
                )
                or part.rstrip(" .").upper() in _RESERVED
            ):
                raise UploadProblem(bad)
        filename, suffix, _ = cls.validate_name(path.name)
        canonical = "/".join((*path.parts[:-1], filename))
        return canonical, filename, suffix, f"upload:{canonical.casefold()}"

    @staticmethod
    def _validate_file_signature(suffix: str, first: bytes) -> None:
        if suffix == ".pdf" and not first.startswith(b"%PDF-"):
            raise UploadProblem("That file is not a valid PDF.")
        if suffix in {".docx", ".xlsx"} and not first.startswith(b"PK\x03\x04"):
            raise UploadProblem(f"That file is not a valid {suffix[1:].upper()}.")
        if suffix in {".jpg", ".jpeg"} and not first.startswith(b"\xff\xd8\xff"):
            raise UploadProblem("That file is not a valid JPEG image.")
        if suffix == ".png" and not first.startswith(b"\x89PNG\r\n\x1a\n"):
            raise UploadProblem("That file is not a valid PNG image.")
        if suffix in {".tif", ".tiff"} and not first.startswith(
            (b"II*\x00", b"MM\x00*")
        ):
            raise UploadProblem("That file is not a valid TIFF image.")
        if suffix in {".txt", ".csv", ".tsv"} and first.startswith(
            (b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
        ):
            raise UploadProblem("Text and delimited files must be valid UTF-8.")

    def store_stream(
        self,
        display_name: str,
        content_type: str | None,
        stream: BinaryIO,
        *,
        relative_path: str | None = None,
        request_used: int = 0,
        retain_extraction_failure: bool = False,
        defer_processing: bool = False,
        request_limit: int = MAX_REQUEST_BYTES,
    ) -> tuple[PilotDocument, int]:
        with self._lock:
            self._ensure_writable()
            return self._store_stream_locked(
                display_name,
                content_type,
                stream,
                relative_path=relative_path,
                request_used=request_used,
                retain_extraction_failure=retain_extraction_failure,
                defer_processing=defer_processing,
                request_limit=request_limit,
            )

    def _store_stream_locked(
        self,
        display_name: str,
        content_type: str | None,
        stream: BinaryIO,
        *,
        relative_path: str | None = None,
        request_used: int = 0,
        retain_extraction_failure: bool = False,
        defer_processing: bool = False,
        request_limit: int = MAX_REQUEST_BYTES,
    ) -> tuple[PilotDocument, int]:
        display_name, suffix, _ = self.validate_name(display_name)
        upload_path, filename, path_suffix, name_key = self.validate_relative_upload_path(
            relative_path or display_name
        )
        if filename != display_name or path_suffix != suffix:
            raise UploadProblem("The selected filename does not match its relative path.")
        expected_type = _ALLOWED[suffix]
        normalized_type = (content_type or "").split(";", 1)[0].strip().casefold()
        accepted_types = _MEDIA_TYPE_ALIASES.get(suffix, {expected_type})
        if normalized_type not in accepted_types and not (
            suffix in MEDIA_TYPES and normalized_type in {"", "application/octet-stream"}
        ):
            raise UploadProblem("The selected file type does not match its filename.")
        stage_name = f".upload-{uuid.uuid4().hex}.part"
        stage = self.staging / stage_name
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        size = 0
        first = b""
        digest = hashlib.sha256()
        final: Path | None = None
        document_id = ""
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UploadProblem("The upload could not be staged safely.")
            with os.fdopen(fd, "wb") as output:
                while True:
                    chunk = stream.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    if not isinstance(chunk, bytes):
                        raise UploadProblem("The upload could not be read safely.")
                    if not first:
                        first = chunk[:8]
                    size += len(chunk)
                    maximum = self.maximum_file_bytes(suffix)
                    if size > maximum:
                        label = format_bytes(maximum)
                        raise UploadProblem(
                            f"Each {('recording' if suffix in MEDIA_TYPES else 'file')} "
                            f"must be {label} or smaller.",
                            413,
                        )
                    if request_used + size > request_limit:
                        raise UploadProblem(
                            f"The selected files must total {format_bytes(request_limit)} or less.",
                            413,
                        )
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if size == 0:
                raise UploadProblem("Empty files cannot be uploaded.")
            hexdigest = digest.hexdigest()
            collision = next(
                (
                    item
                    for item in self.documents.values()
                    if item.origin == "upload"
                    and (item.relative_path or item.display_name).casefold()
                    == upload_path.casefold()
                ),
                None,
            )
            if collision is not None:
                if collision.digest == hexdigest:
                    return collision, request_used + size
                raise UploadProblem("A different file already uses that name. Rename this file and upload it again.", 409)
            self._scan_staged(stage, suffix, hexdigest)
            self._validate_file_signature(suffix, first)
            self._validate_load_file(stage, suffix)
            duration_ms = 0
            has_video = False
            browser_compatible = True
            media_probe: _MediaProbe | None = None
            if suffix in MEDIA_TYPES:
                media_probe = _probe_media(stage, expected_type)
                duration_ms = media_probe.duration_ms
                has_video = media_probe.has_video
                browser_compatible = media_probe.browser_compatible
            document_id = uuid.uuid4().hex
            version_id = uuid.uuid4().hex
            stored_name = uuid.uuid4().hex
            document = PilotDocument(
                document_id=document_id,
                display_name=upload_path,
                stored_name=stored_name,
                media_type=expected_type,
                size=size,
                state="queued" if defer_processing else "processing",
                message="Queued for processing" if defer_processing else "Processing…",
                units=[],
                digest=hexdigest,
                version_id=version_id,
                name_key=name_key,
                relative_path=upload_path,
                processing_stage=(
                    "Queued to check recording"
                    if suffix in MEDIA_TYPES
                    else ("Queued" if defer_processing else "Extracting text")
                ),
                duration_ms=duration_ms,
                has_video=has_video,
                playback_media_type=expected_type if not has_video or browser_compatible else "",
                playback_size=size if not has_video or browser_compatible else 0,
                playback_state=("original" if not has_video or browser_compatible else "queued"),
                playback_message=(
                    _queued_playback_message(media_probe)
                    if media_probe is not None
                    else "Queued to prepare browser-compatible playback."
                ),
                _units_loader=self._load_units,
                _units_iterator=self._iter_units,
            )
            if suffix in MEDIA_TYPES:
                document.state = "queued"
                document.message = "Queued to check recording"
            elif not defer_processing:
                try:
                    self._extract(document, stage)
                except UploadProblem as exc:
                    if not retain_extraction_failure:
                        raise
                    document.state = "failed"
                    document.message = str(exc)
                    document.units = []
                    document.page_count = 0
            final = self.files / stored_name
            final_fd = os.open(final, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(final_fd).st_mode):
                    raise UploadProblem("The upload could not be finalized safely.")
            finally:
                os.close(final_fd)
            os.replace(stage, final)
            self._fsync_directory(self.files)
            metadata = final.stat(follow_symlinks=False)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != size:
                raise UploadProblem("The upload could not be finalized safely.")
            document.stable_device = int(metadata.st_dev)
            document.stable_inode = int(metadata.st_ino)
            document.stable_mtime_ns = int(metadata.st_mtime_ns)
            self.documents[document_id] = document
            self._save((document_id,))
            return document, request_used + size
        except Exception:
            if document_id:
                self.documents.pop(document_id, None)
            if final is not None:
                final.unlink(missing_ok=True)
            raise
        finally:
            stage.unlink(missing_ok=True)
            self._fsync_directory(self.staging)

    @staticmethod
    def _resumable_name(item_id: str) -> str:
        match = _UPLOAD_ITEM_ID.fullmatch(item_id or "")
        if match is None:
            raise UploadProblem("The upload item is invalid.")
        return f".session-{match.group(1)}.part"

    def resumable_size(self, item_id: str, *, expected_size: int) -> int:
        if expected_size <= 0 or expected_size > self.upload_session_limit:
            raise UploadProblem(
                f"Each upload item must be {format_bytes(self.upload_session_limit)} or smaller.",
                413,
            )
        name = self._resumable_name(item_id)
        path = self.incoming / name
        with self._lock:
            self._ensure_active()
            try:
                descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            except FileNotFoundError:
                return 0
            except OSError as exc:
                raise UploadProblem("The saved upload could not be resumed safely.", 409) from exc
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > expected_size:
                    raise UploadProblem("The saved upload could not be resumed safely.", 409)
                return int(metadata.st_size)
            finally:
                os.close(descriptor)

    def append_resumable_chunk(
        self,
        item_id: str,
        *,
        offset: int,
        expected_size: int,
        chunk: bytes,
    ) -> int:
        if not isinstance(chunk, bytes) or not chunk:
            raise UploadProblem("The upload chunk is empty.")
        if len(chunk) > MAX_UPLOAD_CHUNK_BYTES:
            raise UploadProblem("Each upload chunk must be 2 MiB or smaller.", 413)
        if expected_size <= 0 or expected_size > self.upload_session_limit:
            raise UploadProblem(
                f"Each upload item must be {format_bytes(self.upload_session_limit)} or smaller.",
                413,
            )
        if offset < 0 or offset + len(chunk) > expected_size:
            raise UploadProblem("The upload chunk does not match the expected file size.", 409)
        name = self._resumable_name(item_id)
        path = self.incoming / name
        with self._lock:
            self._ensure_writable()
            flags = os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
            try:
                descriptor = os.open(path, flags, 0o600)
            except OSError as exc:
                raise UploadProblem("The upload could not be staged safely.") from exc
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != offset:
                    raise UploadProblem(
                        "The upload offset changed. Refresh its saved status and resume.",
                        409,
                    )
                os.lseek(descriptor, 0, os.SEEK_END)
                written = 0
                while written < len(chunk):
                    count = os.write(descriptor, chunk[written:])
                    if count <= 0:
                        raise UploadProblem("The upload chunk could not be saved safely.")
                    written += count
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self._fsync_directory(self.incoming)
            return offset + len(chunk)

    def finalize_resumable_upload(
        self,
        item_id: str,
        *,
        display_name: str,
        relative_path: str,
        content_type: str,
        expected_size: int,
        check_authority: Callable[[], None] = lambda: None,
    ) -> PilotDocument:
        name = self._resumable_name(item_id)
        path = self.incoming / name
        with self._lock:
            self._ensure_writable()
            if self.resumable_size(item_id, expected_size=expected_size) != expected_size:
                raise UploadProblem("Finish uploading this source before it is queued.", 409)
            display_name, suffix, _ = self.validate_name(display_name)
            upload_path, filename, path_suffix, name_key = self.validate_relative_upload_path(
                relative_path
            )
            if filename != display_name or path_suffix != suffix:
                raise UploadProblem("The selected filename does not match its relative path.")
            maximum = self.maximum_file_bytes(suffix)
            if expected_size > maximum:
                label = format_bytes(maximum)
                raise UploadProblem(
                    f"Each {('recording' if suffix in MEDIA_TYPES else 'file')} must be "
                    f"{label} or smaller.",
                    413,
                )
            expected_type = _ALLOWED[suffix]
            normalized_type = (content_type or "").split(";", 1)[0].strip().casefold()
            accepted_types = _MEDIA_TYPE_ALIASES.get(suffix, {expected_type})
            if normalized_type not in accepted_types and not (
                suffix in MEDIA_TYPES and normalized_type in {"", "application/octet-stream"}
            ):
                raise UploadProblem("The selected file type does not match its filename.")
            try:
                descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            except OSError as exc:
                raise UploadProblem("The completed upload could not be opened safely.") from exc
            try:
                before = os.fstat(descriptor)
                if not stat.S_ISREG(before.st_mode) or before.st_size != expected_size:
                    raise UploadProblem("The completed upload changed before finalization.", 409)
                digest = hashlib.sha256()
                first = b""
                used = 0
                while chunk := os.read(descriptor, CHUNK_BYTES):
                    if not first:
                        first = chunk[:8]
                    digest.update(chunk)
                    used += len(chunk)
                after = os.fstat(descriptor)
                if (
                    (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                    or used != expected_size
                ):
                    raise UploadProblem("The completed upload changed during finalization.", 409)
            finally:
                os.close(descriptor)
            hexdigest = digest.hexdigest()
            occurrence_key = f"resumable:{item_id}"
            collision = next(
                (
                    item
                    for item in self.documents.values()
                    if item.origin == "upload"
                    and item.name_key == occurrence_key
                ),
                None,
            )
            if collision is not None:
                if (collision.digest == hexdigest and collision.relative_path == upload_path
                    and collision.size == expected_size and collision.media_type == expected_type):
                    return collision
                raise UploadProblem(
                    "The saved upload does not match this item. Review the selected files and try again.",
                    409,
                )
            # An older reader may have persisted the source hard link just
            # before interruption, without committing its control-store item.
            # The same inode and bytes prove that exact pending occurrence;
            # path/content equality alone cannot identify an earlier import.
            legacy = next((item for item in self.documents.values()
                if item.origin == "upload" and item.name_key == name_key
                and item.relative_path == upload_path and item.digest == hexdigest
                and (item.stable_device, item.stable_inode) == (before.st_dev, before.st_ino)), None)
            if legacy is not None:
                try:
                    linked = (self.files / legacy.stored_name).stat(follow_symlinks=False)
                except OSError:
                    legacy = None
                else:
                    if not stat.S_ISREG(linked.st_mode) or (linked.st_dev, linked.st_ino) != (before.st_dev, before.st_ino):
                        legacy = None
            if legacy is not None:
                check_authority()
                legacy.name_key = occurrence_key
                try:
                    self._save((legacy.document_id,))
                except Exception:
                    legacy.name_key = name_key
                    raise
                return legacy
            self._scan_staged(path, suffix, hexdigest)
            self._validate_file_signature(suffix, first)
            self._validate_load_file(path, suffix)
            duration_ms = 0
            has_video = False
            browser_compatible = True
            media_probe: _MediaProbe | None = None
            if suffix in MEDIA_TYPES:
                media_probe = _probe_media(path, expected_type)
                duration_ms = media_probe.duration_ms
                has_video = media_probe.has_video
                browser_compatible = media_probe.browser_compatible
            document_id = uuid.uuid4().hex
            stored_name = uuid.uuid4().hex
            document = PilotDocument(
                document_id=document_id,
                display_name=upload_path,
                stored_name=stored_name,
                media_type=expected_type,
                size=expected_size,
                state="queued",
                message="Queued to check recording" if suffix in MEDIA_TYPES else "Queued for processing",
                units=[],
                digest=hexdigest,
                version_id=uuid.uuid4().hex,
                name_key=occurrence_key,
                relative_path=upload_path,
                processing_stage=("Queued to check recording" if suffix in MEDIA_TYPES else "Queued"),
                duration_ms=duration_ms,
                has_video=has_video,
                playback_media_type=expected_type if not has_video or browser_compatible else "",
                playback_size=expected_size if not has_video or browser_compatible else 0,
                playback_state=("original" if not has_video or browser_compatible else "queued"),
                playback_message=(
                    _queued_playback_message(media_probe)
                    if media_probe is not None
                    else "Queued to prepare browser-compatible playback."
                ),
                _units_loader=self._load_units,
                _units_iterator=self._iter_units,
            )
            final = self.files / stored_name
            try:
                try:
                    os.link(path, final, follow_symlinks=False)
                except OSError as exc:
                    if exc.errno not in {EXDEV, EPERM, EOPNOTSUPP, ENOSYS}:
                        raise
                    self._copy_resumable_source(path, final, expected_size, hexdigest)
                self._fsync_directory(self.files)
                metadata = final.stat(follow_symlinks=False)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != expected_size:
                    raise UploadProblem("The upload could not be finalized safely.")
                document.stable_device = int(metadata.st_dev)
                document.stable_inode = int(metadata.st_ino)
                document.stable_mtime_ns = int(metadata.st_mtime_ns)
                check_authority()
                self.documents[document_id] = document
                self._save((document_id,))
                # The caller unlinks the incoming name only after the control
                # store commits. A hard link retains retry safety without a
                # second copy of large source bytes.
                return document
            except Exception:
                self.documents.pop(document_id, None)
                final.unlink(missing_ok=True)
                self._fsync_directory(self.files)
                raise

    @staticmethod
    def _copy_resumable_source(source: Path, destination: Path, expected_size: int, expected_digest: str) -> None:
        """Copy an already checked item without applying legacy path deduplication."""
        digest = hashlib.sha256()
        copied = 0
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as incoming:
            before = os.fstat(incoming.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != expected_size:
                raise UploadProblem('The completed upload changed before it could be saved.', 409)
            with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600), 'wb') as output:
                while chunk := incoming.read(CHUNK_BYTES):
                    copied += len(chunk)
                    if copied > expected_size:
                        raise UploadProblem('The completed upload changed while it was saved.', 409)
                    digest.update(chunk)
                    output.write(chunk)
                after = os.fstat(incoming.fileno())
                if (copied != expected_size or digest.hexdigest() != expected_digest
                    or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size)
                    != (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size)):
                    raise UploadProblem('The completed upload changed while it was saved.', 409)
                output.flush()
                os.fsync(output.fileno())

    def discard_resumable_upload(self, item_id: str) -> None:
        name = self._resumable_name(item_id)
        path = self.incoming / name
        with self._lock:
            self._ensure_writable()
            if path.is_symlink():
                raise RuntimeError("resumable upload staging is unsafe")
            path.unlink(missing_ok=True)
            self._fsync_directory(self.incoming)

    @staticmethod
    def _read_regular_file(path: Path, maximum: int) -> bytes:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError as exc:
            raise UploadProblem("The source could not be read safely.") from exc
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
                raise UploadProblem("That text file contains too many characters.")
            chunks: list[bytes] = []
            used = 0
            while chunk := os.read(descriptor, min(CHUNK_BYTES, maximum + 1 - used)):
                chunks.append(chunk)
                used += len(chunk)
                if used > maximum:
                    raise UploadProblem("That text file contains too many characters.")
            after = os.fstat(descriptor)
            if (
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                or used != before.st_size
            ):
                raise UploadProblem("The source changed while it was being read. Try again.")
            return b"".join(chunks)
        finally:
            os.close(descriptor)

    def register_linked_source(
        self,
        *,
        source_location_id: str,
        relative_path: str,
        display_name: str,
        media_type: str,
        byte_size: int,
        stable_device: int,
        stable_inode: int,
        stable_mtime_ns: int,
    ) -> PilotDocument:
        source = _LinkedSourceRegistration(
            relative_path,
            display_name,
            media_type,
            byte_size,
            stable_device,
            stable_inode,
            stable_mtime_ns,
        )
        return self.register_linked_sources(
            source_location_id=source_location_id, sources=(source,)
        )[0]

    def register_linked_sources(
        self,
        *,
        source_location_id: str,
        sources: Iterable[object],
    ) -> tuple[PilotDocument, ...]:
        """Register a reviewed collection with one atomic manifest replacement."""

        with self._lock:
            self._ensure_writable()
            reviewed = tuple(sources)
            existing_keys = {item.name_key for item in self.documents.values()}
            created: list[PilotDocument] = []
            new_keys: set[str] = set()
            for source in reviewed:
                relative_path = str(getattr(source, "relative_path"))
                media_type = str(getattr(source, "media_type"))
                byte_size = int(getattr(source, "byte_size"))
                name_key = f"registered:{source_location_id}:{relative_path.casefold()}"
                if name_key in existing_keys or name_key in new_keys:
                    raise UploadProblem("That source is already part of this matter.", 409)
                if media_type not in DOCUMENT_MEDIA_TYPES.values() or byte_size <= 0:
                    raise UploadProblem("That source type cannot be added.")
                new_keys.add(name_key)
                created.append(
                    PilotDocument(
                        document_id=uuid.uuid4().hex,
                        display_name=relative_path,
                        stored_name="",
                        media_type=media_type,
                        size=byte_size,
                        state="queued",
                        message="Queued for processing",
                        units=[],
                        version_id=uuid.uuid4().hex,
                        name_key=name_key,
                        origin="registered",
                        source_location_id=source_location_id,
                        relative_path=relative_path,
                        stable_device=int(getattr(source, "stable_device")),
                        stable_inode=int(getattr(source, "stable_inode")),
                        stable_mtime_ns=int(getattr(source, "stable_mtime_ns")),
                        processing_stage="Queued",
                        _units_loader=self._load_units,
                        _units_iterator=self._iter_units,
                    )
                )
            for document in created:
                self.documents[document.document_id] = document
            try:
                self._save(tuple(document.document_id for document in created))
            except Exception:
                for document in created:
                    self.documents.pop(document.document_id, None)
                raise
            return tuple(created)

    def source_path(self, document_id: str, *, verify_digest: bool = False) -> Path:
        """Resolve one owned upload to a regular, size-matched source path."""

        with self._lock:
            document = self.get(document_id)
            if document.origin != "upload" or not document.stored_name:
                raise UploadProblem("The original is not stored in this workbench.", 404)
            path = self.files / document.stored_name
            if path.parent != self.files or path.is_symlink():
                raise UploadProblem("The stored source is unavailable.", 409)
            try:
                metadata = path.stat(follow_symlinks=False)
            except OSError as exc:
                raise UploadProblem("The stored source is unavailable.", 409) from exc
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_size != document.size
                or (
                    document.stable_mtime_ns
                    and metadata.st_mtime_ns != document.stable_mtime_ns
                )
            ):
                raise UploadProblem("The stored source is unavailable.", 409)
            if verify_digest:
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, "rb") as stream:
                        opened = os.fstat(stream.fileno())
                        if not stat.S_ISREG(opened.st_mode) or opened.st_size != document.size:
                            raise UploadProblem("The stored source changed. Upload a fresh copy.", 409)
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                        after = os.fstat(stream.fileno())
                    if (digest != document.digest or opened.st_size != after.st_size
                            or opened.st_mtime_ns != after.st_mtime_ns
                            or opened.st_ctime_ns != after.st_ctime_ns):
                        raise UploadProblem("The stored source changed. Upload a fresh copy.", 409)
                except OSError as exc:
                    raise UploadProblem("The stored source is unavailable.", 409) from exc
            return path
