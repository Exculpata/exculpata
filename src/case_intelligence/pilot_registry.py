"""Atomic occurrence registry, version deltas and recovery of derived files."""
from __future__ import annotations

from .pilot_source_changes import registry_documents
from .pilot_source_access import _SOURCE_REGISTRY_MARKER
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from pathlib import Path
from typing import Sequence
from .upload_contracts import CHUNK_BYTES, is_media_type
from .pilot_records import PilotUnit, PilotDocument, PilotStoreChange, _PILOT_DOCUMENT_FIELDS


class SourceRegistryMixin:
    @staticmethod
    def _fsync_directory(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _document_payload(document: PilotDocument) -> dict[str, object]:
        return {name: getattr(document, name) for name in _PILOT_DOCUMENT_FIELDS}

    @staticmethod
    def _decode_document(payload: object) -> PilotDocument:
        if not isinstance(payload, dict):
            raise ValueError
        prepared = dict(payload)
        prepared.setdefault("units", [])
        prepared.setdefault("duration_ms", 0)
        prepared.setdefault("has_video", False)
        prepared.setdefault("playback_name", "")
        prepared.setdefault("playback_media_type", "")
        prepared.setdefault("playback_size", 0)
        prepared.setdefault("playback_state", "")
        prepared.setdefault("playback_message", "")
        document = PilotDocument(**prepared)
        if not re.fullmatch(r"[0-9a-f]{32}", document.document_id):
            raise ValueError
        return document

    @staticmethod
    def _configure_registry(
        connection: sqlite3.Connection, *, initialize: bool
    ) -> None:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA trusted_schema=OFF")
        if initialize:
            with connection:
                connection.execute(
                    "CREATE TABLE source_registry_metadata("
                    "key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID"
                )
                connection.execute(
                    "CREATE TABLE source_document("
                    "document_id TEXT PRIMARY KEY,ordinal INTEGER NOT NULL UNIQUE,"
                    "payload TEXT NOT NULL) WITHOUT ROWID"
                )
                connection.execute(
                    "INSERT INTO source_registry_metadata(key,value) VALUES ('schema_version','1')"
                )
        row = connection.execute(
            "SELECT value FROM source_registry_metadata WHERE key='schema_version'"
        ).fetchone()
        if row is None or row[0] != "1":
            raise RuntimeError("pilot source registry schema is unsupported")
        if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("pilot source registry integrity check failed")

    def _open_registry(
        self, path: Path, *, initialize: bool = False
    ) -> sqlite3.Connection:
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("pilot source registry is not a regular file")
        try:
            connection = sqlite3.connect(
                path,
                timeout=30,
                check_same_thread=False,
            )
            self._configure_registry(connection, initialize=initialize)
            return connection
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            try:
                connection.close()
            except (UnboundLocalError, sqlite3.Error):
                pass
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError("pilot source registry could not be opened") from exc

    def _create_registry_atomic(self, documents: Sequence[PilotDocument]) -> None:
        if self.registry_path.exists() or self.registry_path.is_symlink():
            raise RuntimeError("pilot source registry already exists")
        temporary = self.root / f".source-registry-{uuid.uuid4().hex}.tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        os.close(descriptor)
        connection: sqlite3.Connection | None = None
        try:
            connection = self._open_registry(temporary, initialize=True)
            prepared = [
                (
                    document.document_id,
                    ordinal,
                    json.dumps(
                        self._document_payload(document),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
                for ordinal, document in enumerate(documents, 1)
            ]
            if prepared:
                with connection:
                    connection.executemany(
                        "INSERT INTO source_document(document_id,ordinal,payload) "
                        "VALUES (?,?,?)",
                        prepared,
                    )
            if connection.execute("SELECT COUNT(*) FROM source_document").fetchone()[0] != len(
                prepared
            ):
                raise RuntimeError("pilot source registry migration did not verify")
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("pilot source registry migration did not verify")
            connection.close()
            connection = None
            descriptor = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, self.registry_path)
            self._fsync_directory(self.root)
            self._registry = self._open_registry(self.registry_path)
        finally:
            if connection is not None:
                connection.close()
            temporary.unlink(missing_ok=True)

    def _write_manifest_marker(self) -> None:
        if self.manifest_path.is_symlink():
            raise RuntimeError("pilot manifest is not a regular file")
        encoded = json.dumps(
            _SOURCE_REGISTRY_MARKER, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if self.manifest_path.exists():
            if not self.manifest_path.is_file():
                raise RuntimeError("pilot manifest is not a regular file")
            try:
                if self.manifest_path.read_bytes() == encoded:
                    return
            except OSError as exc:
                raise RuntimeError("pilot manifest could not be loaded") from exc
        temporary = self.root / f".manifest-{uuid.uuid4().hex}.tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.manifest_path)
            self._fsync_directory(self.root)
        finally:
            temporary.unlink(missing_ok=True)

    def _registry_documents(self) -> list[PilotDocument]:
        return registry_documents(self)

    def _persist_registry_delta(
        self,
        documents: Sequence[PilotDocument],
        removed_document_ids: Sequence[str] = (),
    ) -> None:
        if self._registry is None:
            raise RuntimeError("pilot source registry is unavailable")
        for document_id in removed_document_ids:
            if not re.fullmatch(r"[0-9a-f]{32}", document_id):
                raise RuntimeError("pilot source registry removal is invalid")
        try:
            with self._registry:
                ordinal = int(
                    self._registry.execute(
                        "SELECT COALESCE(MAX(ordinal),0) FROM source_document"
                    ).fetchone()[0]
                )
                for document in documents:
                    ordinal += 1
                    self._registry.execute(
                        "INSERT INTO source_document(document_id,ordinal,payload) VALUES (?,?,?) "
                        "ON CONFLICT(document_id) DO UPDATE SET payload=excluded.payload",
                        (
                            document.document_id,
                            ordinal,
                            json.dumps(
                                self._document_payload(document),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        ),
                    )
                if removed_document_ids:
                    self._registry.executemany(
                        "DELETE FROM source_document WHERE document_id=?",
                        [(document_id,) for document_id in removed_document_ids],
                    )
        except sqlite3.Error as exc:
            raise RuntimeError("pilot source registry could not be saved") from exc

    def _load(self) -> None:
        from .pilot_source_access import load_source_registry
        load_source_registry(self)

    @staticmethod
    def _stored_file_matches(path: Path, document: PilotDocument) -> bool:
        if is_media_type(document.media_type) and document.stable_mtime_ns:
            try:
                metadata = path.stat(follow_symlinks=False)
            except OSError:
                return False
            return (
                stat.S_ISREG(metadata.st_mode)
                and metadata.st_size == document.size
                and metadata.st_mtime_ns == document.stable_mtime_ns
            )
        digest = hashlib.sha256()
        size = 0
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return False
                while chunk := stream.read(CHUNK_BYTES):
                    size += len(chunk)
                    digest.update(chunk)
        except OSError:
            return False
        return size == document.size and digest.hexdigest() == document.digest

    def _reconcile_files(self) -> None:
        referenced = {item.stored_name for item in self.documents.values() if item.stored_name}
        directory_fd = os.open(self.files, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(self.files) as entries:
                for entry in entries:
                    if re.fullmatch(r"[0-9a-f]{32}", entry.name) and entry.name not in referenced:
                        os.unlink(entry.name, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)
        self._fsync_directory(self.files)

    def _units_file_is_safe(self, name: str) -> bool:
        if not re.fullmatch(r"[0-9a-f]{32}\.json", name):
            return False
        path = self.derived / name
        return path.parent == self.derived and path.is_file() and not path.is_symlink()

    def _playback_file_is_safe(self, document: PilotDocument) -> bool:
        expected = f"{document.document_id}.playback.mp4"
        if document.playback_name != expected or document.playback_media_type != "video/mp4":
            return False
        path = self.derived / document.playback_name
        if path.parent != self.derived or path.is_symlink():
            return False
        try:
            metadata = path.stat(follow_symlinks=False)
        except OSError:
            return False
        return (
            stat.S_ISREG(metadata.st_mode)
            and metadata.st_size > 0
            and metadata.st_size == document.playback_size
        )

    def _iter_units(self, name: str, **kwargs):
        from .unit_stream import iter_unit_records, UnitRecordLimit
        if not self._units_file_is_safe(name):
            raise RuntimeError("derived searchable text is unavailable")
        try:
            fd = os.open(self.derived / name, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as stream:
                for item in iter_unit_records(stream, **kwargs):
                    yield PilotUnit(**item)
        except UnitRecordLimit:
            raise
        except (OSError, TypeError, ValueError) as exc:
            if kwargs:
                # Budgeted callers own their failure taxonomy; preserve the
                # exact callback exception instead of calling it a read error.
                raise
            raise RuntimeError("derived searchable text could not be loaded") from exc

    def _load_units(self, name: str) -> tuple[PilotUnit, ...]:
        if not self._units_file_is_safe(name):
            raise RuntimeError("derived searchable text is unavailable")
        try:
            payload = json.loads((self.derived / name).read_text(encoding="utf-8"))
            if payload.get("version") != 1 or not isinstance(payload.get("units"), list):
                raise ValueError
            return tuple(PilotUnit(**item) for item in payload["units"])
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("derived searchable text could not be loaded") from exc

    def _write_units(self, document: PilotDocument) -> None:
        if not document.units:
            return
        name = f"{document.document_id}.json"
        temporary = self.derived / f".{document.document_id}-{uuid.uuid4().hex}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(
                    {"version": 1, "units": document.units},
                    stream,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.derived / name)
            self._fsync_directory(self.derived)
            document.units_file = name
            document.units = []
        finally:
            temporary.unlink(missing_ok=True)

    def _drop_units(self, document: PilotDocument) -> None:
        document.units = []
        if document.units_file and re.fullmatch(r"[0-9a-f]{32}\.json", document.units_file):
            (self.derived / document.units_file).unlink(missing_ok=True)
            self._fsync_directory(self.derived)
        document.units_file = ""

    def _reconcile_derived(self) -> None:
        referenced = {
            name
            for item in self.documents.values()
            for name in (item.units_file, item.playback_name)
            if name
        }
        directory_fd = os.open(self.derived, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(self.derived) as entries:
                for entry in entries:
                    if re.fullmatch(r"[0-9a-f]{32}\.json", entry.name) and entry.name not in referenced:
                        os.unlink(entry.name, dir_fd=directory_fd)
                    elif (
                        re.fullmatch(r"[0-9a-f]{32}\.playback\.mp4", entry.name)
                        and entry.name not in referenced
                    ):
                        os.unlink(entry.name, dir_fd=directory_fd)
                    elif re.fullmatch(r"\.[0-9a-f]{32}-[0-9a-f]{32}\.tmp", entry.name):
                        os.unlink(entry.name, dir_fd=directory_fd)
                    elif re.fullmatch(
                        r"\.[0-9a-f]{32}-playback-[0-9a-f]{32}\.tmp\.mp4",
                        entry.name,
                    ):
                        os.unlink(entry.name, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)
        self._fsync_directory(self.derived)

    def _commit_registry(
        self,
        document_ids: Sequence[str] | None = None,
        *,
        removed_document_ids: Sequence[str] = (),
    ) -> PilotStoreChange:
        """Commit the registry before any listener can observe the new identities."""
        self._ensure_writable()
        selected_ids = (
            tuple(self.documents)
            if document_ids is None
            else tuple(dict.fromkeys(document_ids))
        )
        selected: list[PilotDocument] = []
        for document_id in selected_ids:
            document = self.documents.get(document_id)
            if document is None:
                raise RuntimeError("pilot source registry update is invalid")
            self._write_units(document)
            selected.append(document)
        removed = tuple(dict.fromkeys(removed_document_ids))
        if set(selected_ids) & set(removed):
            raise RuntimeError("pilot source registry delta is invalid")
        change = PilotStoreChange(tuple(selected), removed)
        self._persist_registry_delta(change.upserted, change.removed_document_ids)
        self.revision += 1
        return change

    def has_pending_catalog(self) -> bool:
        return self._pending_catalog is not None

    def retry_catalog(self) -> None:
        """Retry a missed projection before another mutation. Reopening reconciles all rows."""
        with self._lock:
            if self._pending_catalog is None or self._publishing_catalog:
                return
            self._ensure_active()
            self._publishing_catalog = True
            self._retrying_catalog = self._pending_catalog_failed
            try:
                self._on_change(self._pending_catalog)
                self._pending_catalog = None
                self._pending_catalog_failed = False
            except BaseException:
                self._pending_catalog_failed = True
                raise
            finally:
                self._publishing_catalog = False
                self._retrying_catalog = False

    def _publish_registry(self, change: PilotStoreChange) -> None:
        # This boundary is outside every admission rollback region. A downstream
        # failure may require a catalog retry, never deletion of a committed file.
        try:
            if self._on_change is not None:
                self._pending_catalog = change
                self._pending_catalog_failed = False
                self.retry_catalog()
        finally:
            self.source_changes.publish(change.upserted, change.removed_document_ids)

    def _save(
        self,
        document_ids: Sequence[str] | None = None,
        *,
        removed_document_ids: Sequence[str] = (),
    ) -> None:
        self._publish_registry(self._commit_registry(document_ids, removed_document_ids=removed_document_ids))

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
