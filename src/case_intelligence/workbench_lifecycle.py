"""Authorized matter lookup, admission capacity, response leases and ordered purge."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import logging
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence
from .managed_storage import format_bytes
from .intake_receipts import IntakeReceipts
from .upload_contracts import UploadProblem
from .pilot_uploads import PilotStore, securely_delete_owned_tree
from .postgres_retrieval import delete_postgres_matter
from .store_records import MatterLifecycleRecord, MatterRecord, WorkspaceProblem


_MATTER_PURGE_ID = re.compile(r"^matter-purge-[0-9a-f]{32}$")

class MatterMaintenanceCoordinator:
    """Run bounded lifecycle maintenance without tying it to an HTTP request."""

    def __init__(
        self,
        run_once: Callable[[], Mapping[str, int]],
        *,
        interval_seconds: float = 900.0,
    ) -> None:
        self._run_once = run_once
        self._interval = max(float(interval_seconds), 30.0)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._last_run_at = ""
        self._last_result: dict[str, int] = {
            "uploads_cleaned": 0,
            "matters_purged": 0,
            "matters_deferred": 0,
        }
        self._last_error = ""
        self._thread = threading.Thread(
            target=self._loop,
            name=f"{LEGACY_STEM}-maintenance",
            daemon=True,
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                result = dict(self._run_once())
                with self._lock:
                    self._last_result = {
                        "uploads_cleaned": int(result.get("uploads_cleaned", 0)),
                        "matters_purged": int(result.get("matters_purged", 0)),
                        "matters_deferred": int(result.get("matters_deferred", 0)),
                    }
                    self._last_run_at = datetime.now(timezone.utc).isoformat().replace(
                        "+00:00", "Z"
                    )
                    self._last_error = ""
            except Exception:
                with self._lock:
                    self._last_run_at = datetime.now(timezone.utc).isoformat().replace(
                        "+00:00", "Z"
                    )
                    self._last_error = "Maintenance needs administrator attention."
            if self._stop.wait(self._interval):
                return

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "enabled": True,
                "last_run_at": self._last_run_at,
                "last_error": self._last_error,
                **self._last_result,
            }

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


class MatterLifecycle:
    def matters(
        self, actor_id: str, *, administrator: bool = False
    ) -> tuple[MatterRecord, ...]:
        if administrator:
            self.workspace.get_principal(actor_id)
            return self.workspace.all_matters()
        return self.workspace.list_matters(actor_id)

    def matter(
        self, slug: str, actor_id: str, *, administrator: bool = False
    ) -> MatterRecord:
        if administrator:
            self.workspace.get_principal(actor_id)
            return self.workspace.get_active_matter(slug)
        return self.workspace.get_matter(slug, actor_id)

    def _matter_by_id(self, matter_id: str) -> MatterRecord:
        return self.workspace.get_matter_by_id(matter_id)

    def create_matter(
        self,
        name: str,
        descriptor: str,
        actor_id: str,
        *,
        retention_days: int | None = None,
    ) -> MatterRecord:
        matter = self.workspace.create_matter(
            name,
            descriptor,
            actor_id,
            retention_days=retention_days,
        )
        self.source_store(matter)
        return matter

    @staticmethod
    def _parse_utc(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            timezone.utc
        )

    def retention_projection(self, matter: MatterRecord) -> dict[str, object]:
        from .case_lifecycle_support import retention_projection
        return retention_projection(self, matter)

    def retention_for_date(self, *args, **kwargs):
        raise WorkspaceProblem("Review dates no longer authorize deletion. Use the check-in controls.")

    def _install_lifecycle_catalog_hooks(self) -> None:
        from .case_lifecycle_support import flush_pending_catalog, has_pending_catalog
        self.workspace._flush_pending_catalog = lambda matter_id: flush_pending_catalog(self, matter_id)
        self.workspace._has_pending_catalog = lambda matter_id: has_pending_catalog(self, matter_id)

    def source_store(self, matter: MatterRecord) -> PilotStore:
        from .case_lifecycle_support import source_store
        return source_store(self, matter)

    def archive_source_store(self, matter: MatterRecord) -> PilotStore:
        from .case_lifecycle_support import source_store
        return source_store(self, matter, archive=True)

    def matter_storage_projection(self, matter: MatterRecord) -> dict[str, object]:
        used = self.storage.matter_payload_usage_bytes(matter.matter_id)
        reserved = self.workspace.pending_upload_bytes(
            matter.matter_id
        ) + self._playback_reserved_bytes(matter.matter_id)
        projected = used + reserved
        quota = self.storage_policy.matter_quota_bytes
        remaining = max(quota - projected, 0)
        return {
            "ready": projected <= quota,
            "used_bytes": used,
            "reserved_bytes": reserved,
            "projected_bytes": projected,
            "quota_bytes": quota,
            "remaining_bytes": remaining,
            "used_label": format_bytes(used),
            "reserved_label": format_bytes(reserved),
            "quota_label": format_bytes(quota),
            "remaining_label": format_bytes(remaining),
            "percent": min(round((projected / quota) * 100, 1), 100.0),
        }

    def upload_preflight_capacity_projection(
        self,
        matter: MatterRecord,
        actor_id: str,
        *,
        checkpoint_session_id: str = "",
        checkpoint_collection_id: str = "",
    ) -> dict[str, int]:
        """Return a matter-scoped capacity snapshot without reserving bytes."""

        with self._storage_reservation_lock:
            used = self.storage.matter_payload_usage_bytes(matter.matter_id)
            total_reserved = self.workspace.pending_upload_bytes(
                matter.matter_id
            ) + self._playback_reserved_bytes(matter.matter_id)
            checkpoint_validated = False
            checkpoint_remaining = 0
            if checkpoint_session_id and checkpoint_collection_id:
                try:
                    session, items = self.workspace.upload_session(
                        matter.matter_id, actor_id, checkpoint_session_id
                    )
                except KeyError:
                    session = None
                    items = ()
                if (
                    session is not None
                    and session.state in {"open", "complete", "partial"}
                    and session.collection_id == checkpoint_collection_id
                ):
                    checkpoint_validated = True
                    if session.state == "open":
                        checkpoint_remaining = sum(
                            max(item.expected_size - item.received_size, 0)
                            for item in items
                            if item.state in {"pending", "uploading", "uploaded"}
                        )
            checkpoint_remaining = min(checkpoint_remaining, total_reserved)
            other_reserved = total_reserved - checkpoint_remaining
            quota = self.storage_policy.matter_quota_bytes
            fresh_available = max(quota - used - total_reserved, 0)
            available = max(quota - used - other_reserved, 0)
        return {
            "version": 2,
            "quota_bytes": quota,
            "used_bytes": used,
            "total_reserved_bytes": total_reserved,
            "fresh_available_bytes": fresh_available,
            "checkpoint_validated": checkpoint_validated,
            "checkpoint_remaining_bytes": checkpoint_remaining,
            "other_reserved_bytes": other_reserved,
            "available_bytes": available,
        }

    def storage_capacity_projection(self, *, include_managed_usage: bool) -> dict[str, object]:
        try:
            capacity = self.storage.capacity(
                include_managed_usage=include_managed_usage
            )
        except (OSError, RuntimeError):
            return {
                "ready": False,
                "free_bytes": 0,
                "reserve_bytes": self.storage_policy.reserve_bytes,
                "available_bytes": 0,
                "managed_bytes": -1,
                "optimized_finalize": False,
                "free_label": "Unavailable",
                "reserve_label": format_bytes(self.storage_policy.reserve_bytes),
                "available_label": "Unavailable",
                "managed_label": "Unavailable",
            }
        return {
            "ready": capacity.ready,
            "free_bytes": capacity.free_bytes,
            "reserve_bytes": capacity.reserve_bytes,
            "available_bytes": capacity.available_bytes,
            "managed_bytes": capacity.managed_bytes,
            "optimized_finalize": capacity.optimized_finalize,
            "free_label": format_bytes(capacity.free_bytes),
            "reserve_label": format_bytes(capacity.reserve_bytes),
            "available_label": format_bytes(capacity.available_bytes),
            "managed_label": (
                format_bytes(capacity.managed_bytes)
                if capacity.managed_bytes >= 0
                else "Not calculated"
            ),
        }

    def create_upload_session(
        self,
        matter: MatterRecord,
        actor_id: str,
        collection_name: str,
        files: Sequence[Mapping[str, object]],
        *,
        collection_id: str = "",
        intake_receipt_id: str = "",
        intake_ordinals: Sequence[int] = (),
    ):
        requested = sum(int(item.get("expected_size") or 0) for item in files)
        with self._storage_reservation_lock:
            if intake_receipt_id:
                with self.workspace._lock:
                    existing = IntakeReceipts(self.workspace).validate_upload_locked(
                        matter.matter_id, actor_id, intake_receipt_id, intake_ordinals, files
                    )
                    if existing:
                        return self.workspace.upload_session(matter.matter_id, actor_id, existing)
            used = self.storage.matter_payload_usage_bytes(matter.matter_id)
            matter_reserved = self.workspace.pending_upload_bytes(
                matter.matter_id
            ) + self._playback_reserved_bytes(matter.matter_id)
            if used + matter_reserved + requested > self.storage_policy.matter_quota_bytes:
                remaining = max(
                    self.storage_policy.matter_quota_bytes - used - matter_reserved,
                    0,
                )
                raise UploadProblem(
                    "This matter has "
                    f"{format_bytes(remaining)} of upload capacity remaining. "
                    "Remove unneeded sources or split the review into another matter.",
                    413,
                )
            global_reserved = (
                self.workspace.pending_upload_bytes()
                + self._playback_reserved_bytes()
            )
            try:
                self.storage.ensure_capacity(global_reserved + requested)
            except RuntimeError as exc:
                raise UploadProblem(
                    "Managed matter storage does not have enough protected free space for "
                    "this upload collection. Ask an administrator to review capacity.",
                    507,
                ) from exc
            return self.workspace.create_upload_session(
                matter.matter_id,
                actor_id,
                collection_name,
                files,
                collection_id=collection_id,
                intake_receipt_id=intake_receipt_id,
                intake_ordinals=intake_ordinals,
            )

    def ensure_upload_write_capacity(self) -> None:
        with self._storage_reservation_lock:
            try:
                self.storage.ensure_capacity(
                    self.workspace.pending_upload_bytes()
                    + self._playback_reserved_bytes()
                )
            except RuntimeError as exc:
                raise UploadProblem(
                    "The upload paused because managed storage reached its protected reserve. "
                    "Its saved progress can be resumed after an administrator restores capacity.",
                    507,
                ) from exc

    def ensure_direct_upload_capacity(self, matter: MatterRecord, requested: int) -> None:
        """Protect the bounded non-JavaScript compatibility upload route."""

        with self._storage_reservation_lock:
            used = self.storage.matter_payload_usage_bytes(matter.matter_id)
            matter_reserved = self.workspace.pending_upload_bytes(
                matter.matter_id
            ) + self._playback_reserved_bytes(matter.matter_id)
            if used + matter_reserved + requested > self.storage_policy.matter_quota_bytes:
                raise UploadProblem("This matter does not have enough upload capacity remaining.", 413)
            try:
                self.storage.ensure_capacity(
                    self.workspace.pending_upload_bytes()
                    + self._playback_reserved_bytes()
                    + requested
                )
            except RuntimeError as exc:
                raise UploadProblem(
                    "Managed matter storage does not have enough protected free space.", 507
                ) from exc

    def reserve_temporary_space(
        self, matter_id: str, operation_id: str, requested: int, *, purpose: str = "a browser-compatible video copy"
    ) -> None:
        """Share temporary reservations with uploads, playback and production inspection."""

        amount = max(int(requested), 1)
        key = (matter_id, operation_id)
        with self._storage_reservation_lock:
            if key in self._playback_reservations:
                return
            matter_reserved = sum(
                value
                for (reserved_matter, _), value in self._playback_reservations.items()
                if reserved_matter == matter_id
            )
            used = self.storage.matter_payload_usage_bytes(matter_id)
            pending_uploads = self.workspace.pending_upload_bytes(matter_id)
            if (
                used + pending_uploads + matter_reserved + amount
                > self.storage_policy.matter_quota_bytes
            ):
                raise UploadProblem(
                    f"This matter does not have enough temporary capacity for {purpose}.",
                    507,
                )
            all_reserved = self._playback_reserved_bytes()
            try:
                self.storage.ensure_capacity(
                    self.workspace.pending_upload_bytes() + all_reserved + amount
                )
            except RuntimeError as exc:
                raise UploadProblem(
                    f"Managed matter storage does not have enough protected capacity for {purpose}.",
                    507,
                ) from exc
            self._playback_reservations[key] = amount

    def _playback_reserved_bytes(self, matter_id: str | None = None) -> int:
        with self._storage_reservation_lock:
            return (sum(self._preservation_reservations.values()) if matter_id is None else 0) + sum(
                value
                for (reserved_matter, _), value in self._playback_reservations.items()
                if matter_id is None or reserved_matter == matter_id
            )

    def release_temporary_space(self, matter_id: str, operation_id: str) -> None:
        with self._storage_reservation_lock:
            self._playback_reservations.pop((matter_id, operation_id), None)

    @staticmethod
    def _validate_clip_export_matter_id(matter_id: str) -> str:
        if not re.fullmatch(r"ci-matter-[0-9a-f]{32}", matter_id or ""):
            raise RuntimeError("clip export matter identity is invalid")
        return matter_id

    def _reconcile_clip_exports(self) -> None:
        """Remove abandoned matter-owned clip files before serving requests."""

        legacy_root = self.runtime_dir / "clip-exports"
        if legacy_root.exists() or legacy_root.is_symlink():
            securely_delete_owned_tree(
                legacy_root, allowed_parent=self.runtime_dir
            )
        with os.scandir(self.storage.matters) as entries:
            matter_roots = tuple(
                Path(entry.path)
                for entry in entries
                if entry.is_dir(follow_symlinks=False)
                and re.fullmatch(r"ci-matter-[0-9a-f]{32}", entry.name)
            )
        for matter_root in matter_roots:
            clip_root = matter_root / "clip-exports"
            if clip_root.exists() or clip_root.is_symlink():
                securely_delete_owned_tree(clip_root, allowed_parent=matter_root)

    def begin_media_clip_export(self, matter: MatterRecord) -> Path:
        """Admit one matter-owned clip render before a purge can be claimed."""

        matter_id = self._validate_clip_export_matter_id(matter.matter_id)
        lock = self._matter_source_locks.setdefault(matter_id, threading.RLock())
        with lock:
            if self.workspace.matter_lifecycle(matter_id).state != "active":
                raise WorkspaceProblem(
                    "This matter is closing and cannot start another clip download."
                )
            matter_root = self.storage.matters / matter_id
            if matter_root.is_symlink() or not matter_root.is_dir():
                raise WorkspaceProblem("Clip export storage is unavailable.")
            clip_root = matter_root / "clip-exports"
            clip_root.mkdir(mode=0o700, exist_ok=True)
            if clip_root.is_symlink() or not clip_root.is_dir():
                raise WorkspaceProblem("Clip export storage is unavailable.")
            directory = Path(tempfile.mkdtemp(prefix="clip-", dir=clip_root))
            with self._clip_export_lock:
                self._clip_exports.setdefault(matter_id, set()).add(directory)
            return directory

    def finish_media_clip_export(self, matter_id: str, directory: Path) -> bool:
        """Remove one rendered response tree and release its purge admission."""

        matter_id = self._validate_clip_export_matter_id(matter_id)
        matter_root = self.storage.matters / matter_id
        clip_root = matter_root / "clip-exports"
        complete = True
        with self._clip_export_lock:
            try:
                securely_delete_owned_tree(Path(directory), allowed_parent=clip_root)
                try:
                    clip_root.rmdir()
                    PilotStore._fsync_directory(matter_root)
                except FileNotFoundError:
                    pass
                except OSError:
                    # Another admitted export still owns a sibling directory.
                    pass
            except Exception:
                complete = False
            finally:
                active = self._clip_exports.get(matter_id)
                if active is not None:
                    active.discard(Path(directory))
                    if not active:
                        self._clip_exports.pop(matter_id, None)
        return complete

    def _active_clip_export_count(self, matter_id: str) -> int:
        with self._clip_export_lock:
            return len(self._clip_exports.get(matter_id, ()))

    def begin_matter_response(
        self,
        matter: MatterRecord,
        *,
        allowed_states: frozenset[str] = frozenset({"active"}),
    ) -> str:
        """Lease a matter-bearing response before deletion can be claimed."""

        matter_id = self._validate_clip_export_matter_id(matter.matter_id)
        if not allowed_states or not allowed_states.issubset({"active", "closing", "purge_failed"}):
            raise ValueError("matter response states are invalid")
        lock = self._matter_source_locks.setdefault(matter_id, threading.RLock())
        with lock:
            if self.workspace.matter_lifecycle(matter_id).state not in allowed_states:
                raise WorkspaceProblem(
                    "This matter is closing and cannot start another download."
                )
            lease_id = f"response-{uuid.uuid4().hex}"
            with self._response_lease_lock:
                self._response_leases.setdefault(matter_id, set()).add(lease_id)
            return lease_id

    def finish_matter_response(self, matter_id: str, lease_id: str) -> None:
        """Release a response lease after its body has finished sending."""

        matter_id = self._validate_clip_export_matter_id(matter_id)
        if not re.fullmatch(r"response-[0-9a-f]{32}", lease_id or ""):
            raise RuntimeError("matter response lease identity is invalid")
        with self._response_lease_lock:
            active = self._response_leases.get(matter_id)
            if active is None or lease_id not in active:
                return
            active.remove(lease_id)
            if not active:
                self._response_leases.pop(matter_id, None)

    def _active_matter_response_count(self, matter_id: str) -> int:
        with self._response_lease_lock:
            return len(self._response_leases.get(matter_id, ()))

    def _cleanup_matter_clip_exports(self, matter_id: str) -> None:
        matter_id = self._validate_clip_export_matter_id(matter_id)
        if self._active_clip_export_count(matter_id):
            raise RuntimeError("a clip export is still active")
        matter_root = self.storage.matters / matter_id
        clip_root = matter_root / "clip-exports"
        if clip_root.exists() or clip_root.is_symlink():
            securely_delete_owned_tree(clip_root, allowed_parent=matter_root)

    def matter_for_closure(
        self,
        slug: str,
        actor_id: str,
        *,
        administrator_override: bool = False,
    ) -> tuple[MatterRecord, MatterLifecycleRecord]:
        return self.workspace.matter_for_closure(
            slug,
            actor_id,
            administrator_override=administrator_override,
        )

    def matter_active_work_counts(self, matter_id: str) -> dict[str, int]:
        """Combine durable queues with process-local playback preparation."""

        active = self.workspace.active_matter_work_counts(matter_id)
        playback_active = bool(
            (self.playback is not None and self.playback.has_matter_work(matter_id))
            or self._playback_reserved_bytes(matter_id)
        )
        return {
            **active,
            "playback": int(playback_active),
            "exports": (
                self._active_clip_export_count(matter_id)
                + self._active_matter_response_count(matter_id)
            ),
        }

    def _matter_source_count_for_purge(self, matter, lifecycle) -> int:
        from .case_lifecycle_support import source_count
        return source_count(self, matter, lifecycle)

    def begin_matter_purge(self, slug, actor_id, confirmed_name, *,
                          administrator_override=False, **confirmation):
        from .case_lifecycle_support import begin_purge
        return begin_purge(self, slug, actor_id, confirmed_name,
                           administrator_override=administrator_override, **confirmation)

    def execute_matter_purge(
        self, matter: MatterRecord, lifecycle: MatterLifecycleRecord, *, refresh_authority=None
    ) -> MatterLifecycleRecord:
        purge_id = lifecycle.purge_id or ""
        if not _MATTER_PURGE_ID.fullmatch(purge_id):
            raise RuntimeError("matter purge identity is invalid")
        def current_authority():
            if refresh_authority is not None:
                refresh_authority()
            self.workspace.case_lifecycle.validate_purge(matter.matter_id, purge_id)
        try:
            current_authority()
        except Exception:
            self.workspace.fail_matter_purge(matter.matter_id, purge_id, 'authority')
            raise
        matters_root = self.storage.matters
        matter_root = matters_root / matter.matter_id
        source_root = matter_root / "sources"
        quarantine_root = self.storage.purging
        quarantine = quarantine_root / purge_id

        if not self.artifact_inspection.cancel_matter(matter.matter_id):
            self.workspace.fail_matter_purge(matter.matter_id, purge_id, "storage")
            raise WorkspaceProblem("Matter deletion is waiting for inspection to stop. Try again shortly.")
        if self.playback is not None and not self.playback.cancel_matter(
            matter.matter_id
        ):
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "media_playback"
            )
            raise WorkspaceProblem(
                "Matter deletion is waiting for browser playback preparation to stop. Try the deletion again shortly."
            )

        if self.media is not None and not self.media.cancel_matter(matter.matter_id):
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "media_processing"
            )
            raise WorkspaceProblem(
                "Matter deletion is waiting for an active media transfer to stop. Try the deletion again shortly."
            )

        try:
            current_authority()
            self._cleanup_matter_clip_exports(matter.matter_id)
        except Exception as exc:
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "clip_exports"
            )
            raise WorkspaceProblem(
                "Matter deletion stopped while removing temporary work-product files. Try the deletion again."
            ) from exc

        try:
            from .modules.registry import REGISTERED
            for module in REGISTERED:
                if module.purge_hook is not None:
                    current_authority()
                    module.purge_hook(matter_root, matter.matter_id)
        except Exception as exc:
            self.workspace.fail_matter_purge(matter.matter_id, purge_id, "storage")
            raise WorkspaceProblem("Matter deletion stopped while removing review files. Try the deletion again.") from exc

        try:
            current_authority()
            if source_root.is_symlink() or matter_root.is_symlink():
                raise RuntimeError("matter storage is unsafe")
            if source_root.exists() and quarantine.exists():
                raise RuntimeError("matter purge storage has conflicting copies")
            if source_root.exists():
                from .case_lifecycle_support import quarantine_sources
                quarantine_sources(self, matter, purge_id, quarantine)
        except Exception as exc:
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "storage"
            )
            raise WorkspaceProblem(
                "Matter deletion stopped before completion. No ordinary access was restored; try the deletion again."
            ) from exc

        try:
            current_authority()
            if self._postgres_projection_configured:
                if self.postgres_connection is None or not self.postgres_ready:
                    raise RuntimeError("derived search projection is unavailable")
                with self._postgres_lock:
                    delete_postgres_matter(
                        self.postgres_connection, matter_id=matter.matter_id
                    )
        except Exception as exc:
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "projection"
            )
            raise WorkspaceProblem(
                "Matter deletion stopped because derived search data could not be verified. Try again when search is available."
            ) from exc

        try:
            current_authority()
            securely_delete_owned_tree(quarantine, allowed_parent=quarantine_root)
            if matter_root.exists():
                if matter_root.is_symlink() or matter_root.parent != matters_root:
                    raise RuntimeError("matter storage boundary is unsafe")
                with os.scandir(matter_root) as entries:
                    if any(True for _ in entries):
                        raise RuntimeError("matter storage contains an unhandled component")
                matter_root.rmdir()
                PilotStore._fsync_directory(matters_root)
        except Exception as exc:
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "storage"
            )
            raise WorkspaceProblem(
                "Matter deletion stopped while removing processing files. Try the deletion again."
            ) from exc

        try:
            from .case_lifecycle_support import cleanup_archives
            current_authority()
            cleanup_archives(self, matter.matter_id)
            current_authority()
            return self.workspace.complete_matter_purge(matter.matter_id, purge_id)
        except Exception as exc:
            self.workspace.fail_matter_purge(
                matter.matter_id, purge_id, "control_store"
            )
            raise WorkspaceProblem(
                "Matter files were removed, but the closure record still needs attention. Try the deletion again."
            ) from exc

    def cleanup_abandoned_uploads(self, *, maximum_age_hours: int = 24) -> int:
        """Cancel old open sessions through the normal store and staging APIs."""

        cleaned = 0
        for session in self.workspace.abandoned_upload_sessions(
            maximum_age_hours=maximum_age_hours
        ):
            try:
                matter = self.workspace.get_matter_by_id(session.matter_id)
                cancelled = self.workspace.cancel_upload_session(
                    session.matter_id,
                    session.actor_id,
                    session.upload_session_id,
                )
                store = self.source_store(matter)
                for item in cancelled:
                    store.discard_resumable_upload(item.upload_item_id)
                self.workspace.append_audit_event(
                    actor_principal_id=None,
                    session_id=None,
                    matter_id=session.matter_id,
                    request_id=f"maintenance-{uuid.uuid4().hex}",
                    action="upload.cleanup",
                    outcome="success",
                    object_type="upload_session",
                    object_id=session.upload_session_id,
                    details={"count": len(cancelled), "state": "cancelled"},
                )
                cleaned += 1
            except Exception:
                try:
                    self.workspace.append_audit_event(
                        actor_principal_id=None,
                        session_id=None,
                        matter_id=session.matter_id,
                        request_id=f"maintenance-{uuid.uuid4().hex}",
                        action="upload.cleanup",
                        outcome="failure",
                        object_type="upload_session",
                        object_id=session.upload_session_id,
                        details={"state": "failed"},
                    )
                except Exception as audit_exc:
                    logging.getLogger(__name__).debug("Abandoned upload cleanup audit skipped (%s)", type(audit_exc).__name__)
        return cleaned

    def purge_due_matters(self) -> dict[str, int]:
        """Dates are reminders. Maintenance never claims or retries deletion."""
        return {"matters_purged": 0, "matters_deferred": 0}

    def run_maintenance_once(self) -> dict[str, int]:
        uploads_cleaned = self.cleanup_abandoned_uploads(maximum_age_hours=24)
        purge = self.purge_due_matters()
        return {"uploads_cleaned": uploads_cleaned, **purge}
