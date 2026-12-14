"""Lease-aware playback generation and read-only transcript installation."""
from __future__ import annotations

import os
import stat
import subprocess
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Sequence
from .media_formats import local_options
from .playback_process_helper import PlaybackChild, PlaybackProtectionUnavailable, PROTECTION_MESSAGE
from .upload_contracts import UploadProblem, PlaybackChildStuck, is_media_type
from .pilot_records import PilotUnit, PilotDocument
from .source_playback import (
    _processing_playback_message, _ready_playback_message, _probe_media,
)


class PlaybackMixin:
    def queue_browser_playback(
        self, document_id: str, *, retry: bool = False
    ) -> PilotDocument:
        """Persist a video compatibility check without changing transcript state."""

        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if not is_media_type(document.media_type) or not document.has_video:
                return document
            if (
                document.playback_state == "ready"
                and self._playback_file_is_safe(document)
                and not retry
            ):
                return document
            if document.playback_state == "original" and not retry:
                return document
            if document.playback_state == "failed" and not retry:
                return document
            document.playback_state = "queued"
            document.playback_message = "Queued to check browser playback."
            self._save((document_id,))
            return document

    def playback_reservation_bytes(self, document_id: str) -> int:
        """Bound temporary rendition growth before the worker starts writing."""

        with self._lock:
            document = self.get(document_id)
            # Source size alone is a weak ceiling for a long, highly compressed
            # upload. Reserve for the configured 6 Mbps video + 128 kbps audio
            # lane, with container/headroom, so ``-fs`` does not truncate an
            # otherwise valid browser rendition near the end of the recording.
            duration_seconds = max(document.duration_ms / 1_000, 1)
            bitrate_ceiling = round(
                duration_seconds * (6_128_000 / 8) * 1.10
            ) + 16 * 1024 * 1024
            requested = max(
                (document.size * 5) // 4,
                bitrate_ceiling,
                16 * 1024 * 1024,
            )
            return max(1, min(requested, self.media_file_limit))

    def browser_playback_source(
        self, document_id: str
    ) -> tuple[Path, str, int, bool]:
        """Resolve the compatible rendition when ready, otherwise the original."""

        with self._lock:
            document = self.get(document_id)
            if document.playback_state == "ready" and self._playback_file_is_safe(document):
                return (
                    self.derived / document.playback_name,
                    document.playback_media_type,
                    document.playback_size,
                    True,
                )
            return self.source_path(document_id), document.media_type, document.size, False

    def fail_browser_playback(self, document_id: str, message: str) -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if not document.has_video:
                return document
            document.playback_state = "failed"
            document.playback_message = message[:240]
            self._save((document_id,))
            return document

    def _prepare_browser_playback(
        self,
        document_id: str,
        source_version_id: str,
        *,
        maximum_output_bytes: int,
        cancelled: Callable[[], bool],
        force_full: bool,
        build_command: Callable,
    ) -> PilotDocument:
        """Prepare atomic browser playback while retaining the uploaded original."""

        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if document.version_id != source_version_id or not document.has_video:
                return document
            if (
                document.playback_state == "ready"
                and self._playback_file_is_safe(document)
                and not force_full
            ):
                return document
            if document.playback_state == "original" and not force_full:
                return document
            document.playback_state = "processing"
            document.playback_message = "Checking whether this video plays in the browser."
            self._save((document_id,))
            source = self.source_path(document_id)
            source_media_type = document.media_type
            source_duration_ms = document.duration_ms

        temporary = self.derived / (
            f".{document_id}-playback-{uuid.uuid4().hex}.tmp.mp4"
        )
        final_name = f"{document_id}.playback.mp4"
        final = self.derived / final_name
        child = PlaybackChild(
            temporary, PlaybackChildStuck,
            lambda message: self.fail_browser_playback(document_id, message),
        )
        try:
            probe = _probe_media(source, source_media_type)
            if not probe.has_video:
                raise UploadProblem("The stored video track is unavailable.")
            if probe.browser_compatible and not force_full:
                with self._lock:
                    self._ensure_writable()
                    document = self.get(document_id)
                    if document.version_id != source_version_id:
                        return document
                    document.playback_name = ""
                    document.playback_media_type = source_media_type
                    document.playback_size = document.size
                    document.playback_state = "original"
                    document.playback_message = (
                        "The original video is ready without conversion."
                    )
                    self._save((document_id,))
                    return document
            if cancelled():
                raise InterruptedError
            selected_method = (
                "full_transcode" if force_full else probe.playback_method
            )
            methods = [selected_method]
            if selected_method in {"remux", "audio_only"}:
                # Containers occasionally carry details ffprobe cannot expose in
                # a compact probe. If the cheap path fails validation, retain
                # service usefulness by falling back to the bounded full lane.
                methods.append("full_transcode")
            metadata: os.stat_result | None = None
            completed_method = ""
            last_problem: Exception | None = None
            for method in methods:
                if cancelled():
                    raise InterruptedError
                temporary.unlink(missing_ok=True)
                with self._lock:
                    self._ensure_writable()
                    document = self.get(document_id)
                    if document.version_id != source_version_id:
                        return document
                    document.playback_message = _processing_playback_message(method)
                    self._save((document_id,))
                try:
                    command = build_command(method, source, temporary, maximum_output_bytes)
                    if "-i" in command:
                        position = command.index("-i")
                        command[position:position] = local_options(source_media_type)
                    process = child.start(command)
                    while process.poll() is None:
                        if cancelled():
                            child.stop()
                            raise InterruptedError
                        time.sleep(0.2)
                    if process.returncode == 125:
                        raise PlaybackProtectionUnavailable
                    if process.returncode != 0:
                        raise UploadProblem(
                            "A browser-compatible video copy could not be prepared."
                        )
                    metadata = temporary.stat(follow_symlinks=False)
                    if (
                        not stat.S_ISREG(metadata.st_mode)
                        or metadata.st_size <= 0
                        or metadata.st_size > maximum_output_bytes
                    ):
                        raise UploadProblem(
                            "A browser-compatible video copy could not be prepared."
                        )
                    rendition = _probe_media(temporary, "video/mp4")
                    duration_tolerance = max(2_000, source_duration_ms // 100)
                    if (
                        not rendition.has_video
                        or not rendition.browser_compatible
                        or rendition.duration_ms
                        < max(source_duration_ms - duration_tolerance, 1)
                    ):
                        raise UploadProblem(
                            "A complete browser-compatible video copy could not be prepared."
                        )
                    completed_method = method
                    break
                except PlaybackChildStuck:
                    raise
                except (OSError, UploadProblem, subprocess.SubprocessError) as exc:
                    child.stop()
                    last_problem = exc
                    if method == methods[-1]:
                        raise
            if metadata is None or not completed_method:
                if last_problem is not None:
                    raise last_problem
                raise UploadProblem(
                    "A browser-compatible video copy could not be prepared."
                )
            os.chmod(temporary, 0o600, follow_symlinks=False)
            descriptor = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            with self._lock:
                self._ensure_writable()
                document = self.get(document_id)
                if document.version_id != source_version_id:
                    return document
                os.replace(temporary, final)
                self._fsync_directory(self.derived)
                document.playback_name = final_name
                document.playback_media_type = "video/mp4"
                document.playback_size = int(metadata.st_size)
                document.playback_state = "ready"
                document.playback_message = _ready_playback_message(completed_method)
                self._save((document_id,))
                return document
        except PlaybackChildStuck:
            raise
        except PlaybackProtectionUnavailable:
            return self.fail_browser_playback(document_id, PROTECTION_MESSAGE)
        except InterruptedError:
            with self._lock:
                self._ensure_writable()
                try:
                    document = self.get(document_id)
                except (KeyError, UploadProblem):
                    raise
                document.playback_state = "queued"
                document.playback_message = "Browser playback preparation will resume."
                self._save((document_id,))
                return document
        except (OSError, UploadProblem, subprocess.SubprocessError):
            return self.fail_browser_playback(
                document_id,
                "The original video is retained, but a browser-compatible copy could not be prepared. Try again.",
            )
        finally:
            child.close()

    def mark_media_processing(
        self, document_id: str, *, stage: str, progress: float = 0
    ) -> PilotDocument:
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if not is_media_type(document.media_type):
                raise UploadProblem("That source is not media.")
            document.state = "processing"
            document.processing_stage = (stage or "Transcribing")[:100]
            document.message = document.processing_stage
            document.completed_units = max(0, min(round(float(progress) * 100), 100))
            document.total_units = 100
            self._save((document_id,))
            return document

    def install_media_transcript(
        self, document_id: str, units: Sequence[PilotUnit], *, degraded: bool = False
    ) -> PilotDocument:
        """Atomically project current transcript text into the source manifest."""

        prepared = tuple(units)
        if not prepared or len(prepared) > 100_000:
            raise UploadProblem("The transcript contains no searchable passages.")
        with self._lock:
            self._ensure_writable()
            document = self.get(document_id)
            if not is_media_type(document.media_type):
                raise UploadProblem("That source is not media.")
            previous_start = -1
            for ordinal, unit in enumerate(prepared, 1):
                if (
                    unit.number != ordinal
                    or unit.start_ms is None
                    or unit.end_ms is None
                    or unit.start_ms < previous_start
                    or unit.end_ms <= unit.start_ms
                    or unit.end_ms > document.duration_ms + 2_000
                    or not unit.text.strip()
                    or unit.excerpt_digest != self._digest_text(unit.text)
                ):
                    raise UploadProblem("The transcript projection is invalid.")
                previous_start = unit.start_ms
            self._drop_units(document)
            document.units = [asdict(unit) for unit in prepared]
            document.page_count = len(prepared)
            document.state = "ready"
            document.processing_stage = "Transcript ready"
            document.completed_units = 100
            document.total_units = 100
            qualifier = " with quality warnings" if degraded else ""
            document.message = (
                f"{len(prepared)} transcript passage"
                f"{'s' if len(prepared) != 1 else ''} ready and searchable{qualifier}"
            )
            self._save((document_id,))
            return document
