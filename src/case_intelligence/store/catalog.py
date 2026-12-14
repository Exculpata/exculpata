"""Catalog operations using the caller’s workspace connection and lock."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from typing import Mapping, Sequence
from ..discovery_formats import ARCHIVE_MEDIA_TYPES, CATALOG_KINDS
from ..contracts import validate_relative_path
from ..source_admission import LOAD_FILE_MEDIA_TYPE, LOAD_FILE_SUFFIXES
from . import _IDENTIFIER
from ..store_records import (
    MatterReadinessRecord,
    SourceCatalogPageRecord,
    SourceCatalogRecord,
    SourceCollectionRecord,
    SourceFolderPageRecord,
    SourceFolderRecord,
    SourceOrganizationRecord,
    SourceSetRecord,
    WorkspaceProblem,
)
from .constraints import (
    _SOURCE_COLLECTION,
    _SOURCE_SET,
)


_ARCHIVE_TYPES = json.dumps(list(ARCHIVE_MEDIA_TYPES.values()))
_CATALOG_KINDS = json.dumps(dict(CATALOG_KINDS))
_DISPLAY_KIND = "COALESCE((SELECT j.value FROM json_each(?) AS j WHERE j.key=c.media_type),c.kind)"


class CatalogStoreMixin:
    @staticmethod
    def _source_document_id(document_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", document_id or ""):
            raise ValueError("invalid source identifier")
        return document_id

    def _active_matter_locked(self, matter_id: str) -> sqlite3.Row:
        row = self.connection.execute(
            "SELECT m.matter_id,m.owner_id FROM workbench_matter m "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE m.matter_id=? AND ml.state='active'",
            (matter_id,),
        ).fetchone()
        if row is None:
            raise KeyError(matter_id)
        return row

    def _unique_library_name_locked(self, table: str, matter_id: str, requested: str) -> tuple[str, str]:
        if table not in {"workbench_source_collection", "workbench_source_set"}:
            raise RuntimeError("invalid source-library table")
        base = self._safe_text(requested, label="Name", maximum=160)
        for number in range(1, 1_001):
            candidate = base if number == 1 else f"{base} ({number})"
            key = candidate.casefold()
            row = self.connection.execute(
                f"SELECT 1 FROM {table} WHERE matter_id=? AND name_key=?",
                (matter_id, key),
            ).fetchone()
            if row is None:
                return candidate, key
        raise WorkspaceProblem("A unique name could not be created.")

    def _create_source_collection_locked(
        self,
        matter_id: str,
        requested_name: str,
        kind: str,
        actor_id: str | None,
        now: str,
    ) -> SourceCollectionRecord:
        if kind not in {"upload", "registered", "migrated"}:
            raise ValueError("invalid source collection kind")
        name, name_key = self._unique_library_name_locked(
            "workbench_source_collection", matter_id, requested_name
        )
        collection_id = f"source-collection-{uuid.uuid4().hex}"
        self.connection.execute(
            "INSERT INTO workbench_source_collection("
            "collection_id,matter_id,name,name_key,kind,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (collection_id, matter_id, name, name_key, kind, actor_id, now, now),
        )
        return SourceCollectionRecord(
            collection_id, matter_id, name, kind, actor_id, now, now, 0
        )

    def create_source_collection(
        self, matter_id: str, name: str, kind: str, actor_id: str
    ) -> SourceCollectionRecord:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        with self._member_write(matter_id, actor):
            self._active_matter_locked(matter_id)
            return self._create_source_collection_locked(
                matter_id, name, kind, actor, now
            )

    def _prepare_source_catalog_rows(
        self, matter_id: str, sources: Sequence[Mapping[str, object]]
    ) -> list[tuple[object, ...]]:
        allowed_kinds = {
            "PDF",
            "DOCX",
            "TXT",
            "AUDIO",
            "VIDEO",
            "IMAGE",
            "EMAIL",
            "SPREADSHEET",
        }
        prepared: list[tuple[object, ...]] = []
        seen: set[str] = set()
        now = self._now()
        for source in sources:
            document_id = self._source_document_id(str(source.get("document_id", "")))
            if document_id in seen:
                raise ValueError("duplicate source catalog identity")
            seen.add(document_id)
            version_id = str(source.get("version_id", ""))
            action_token = str(source.get("action_token", ""))
            if not re.fullmatch(r"[0-9a-f]{32}", version_id) or not re.fullmatch(
                r"[0-9a-f]{32}", action_token
            ):
                raise ValueError("invalid source catalog version")
            display_name = self._safe_text(
                str(source.get("display_name", "")),
                label="Source display name",
                maximum=2_048,
            )
            relative_path = self._safe_text(
                str(source.get("relative_path", "")),
                label="Source relative path",
                maximum=2_048,
            )
            media_type = self._safe_text(
                str(source.get("media_type", "")),
                label="Source media type",
                maximum=120,
            )
            kind = str(source.get("kind", ""))
            tone = str(source.get("tone", ""))
            origin = str(source.get("origin", ""))
            if kind not in allowed_kinds or tone not in {
                "ready",
                "processing",
                "attention",
            } or origin not in {"upload", "registered"}:
                raise ValueError("invalid source catalog classification")
            source_state = self._safe_text(
                str(source.get("source_state", "")),
                label="Source state",
                maximum=80,
            )
            state_label = self._safe_text(
                str(source.get("state_label", "")),
                label="Source state label",
                maximum=500,
            )
            count_label = self._safe_text(
                str(source.get("count_label", "")),
                label="Source count label",
                maximum=100,
            )
            processing_stage = self._safe_text(
                str(source.get("processing_stage", "")),
                label="Source processing stage",
                maximum=160,
                required=False,
            )
            integers: list[int] = []
            for key in (
                "completed_units",
                "total_units",
                "page_count",
                "duration_ms",
                "byte_size",
            ):
                value = source.get(key, 0)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError("invalid source catalog count")
                integers.append(value)
            booleans: list[int] = []
            for key in ("retryable", "removable", "has_video"):
                value = source.get(key, False)
                if not isinstance(value, bool):
                    raise ValueError("invalid source catalog flag")
                booleans.append(int(value))
            content_basis_digest = str(source.get("content_basis_digest", ""))
            if content_basis_digest and not re.fullmatch(
                r"[0-9a-f]{64}", content_basis_digest
            ):
                raise ValueError("invalid source content basis")
            search_key = f"{display_name}\n{relative_path}".casefold()
            prepared.append(
                (
                    matter_id,
                    document_id,
                    version_id,
                    action_token,
                    display_name,
                    display_name.casefold(),
                    relative_path,
                    search_key,
                    media_type,
                    kind,
                    source_state,
                    tone,
                    state_label,
                    count_label,
                    processing_stage,
                    *integers,
                    origin,
                    *booleans,
                    content_basis_digest,
                    now,
                    now,
                )
            )
        return prepared

    def _upsert_source_catalog_rows_locked(
        self, prepared: Sequence[tuple[object, ...]]
    ) -> None:
        if not prepared:
            return
        self.connection.executemany(
            "INSERT INTO workbench_source_catalog("
            "matter_id,document_id,version_id,action_token,display_name,display_name_key,"
            "relative_path,search_key,media_type,kind,source_state,tone,state_label,"
            "count_label,processing_stage,completed_units,total_units,page_count,"
            "duration_ms,byte_size,origin,retryable,removable,has_video,content_basis_digest,"
            "cataloged_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(matter_id,document_id) DO UPDATE SET "
            "version_id=excluded.version_id,action_token=excluded.action_token,"
            "display_name=excluded.display_name,display_name_key=excluded.display_name_key,"
            "relative_path=excluded.relative_path,search_key=excluded.search_key,"
            "media_type=excluded.media_type,kind=excluded.kind,"
            "source_state=excluded.source_state,tone=excluded.tone,"
            "state_label=excluded.state_label,count_label=excluded.count_label,"
            "processing_stage=excluded.processing_stage,"
            "completed_units=excluded.completed_units,total_units=excluded.total_units,"
            "page_count=excluded.page_count,duration_ms=excluded.duration_ms,"
            "byte_size=excluded.byte_size,origin=excluded.origin,"
            "retryable=excluded.retryable,removable=excluded.removable,"
            "has_video=excluded.has_video,content_basis_digest=excluded.content_basis_digest,"
            "updated_at=excluded.updated_at",
            prepared,
        )

    def _sync_source_byte_matches_locked(
        self, matter_id: str, sources: Sequence[Mapping[str, object]]
    ) -> None:
        # Only the committed registry projection supplies this digest, never an
        # intake descriptor. Remove a previous lookup when admission is unknown.
        self.connection.executemany(
            "DELETE FROM workbench_source_byte_match WHERE matter_id=? AND document_id=?",
            [(matter_id, source["document_id"]) for source in sources],
        )
        rows = []
        for source in sources:
            digest = source.get("source_sha256", "")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                continue
            if source["source_state"] not in {
                "queued", "processing", "ready", "needs_ocr", "failed", "playback_only"
            }:
                continue
            rows.append((matter_id, source["document_id"], source["version_id"],
                digest, source["byte_size"]))
        self.connection.executemany(
            "INSERT INTO workbench_source_byte_match VALUES (?,?,?,?,?)", rows
        )

    def source_byte_comparison_available(self, matter_id: str, token: str) -> bool:
        with self._lock:
            self._active_matter_locked(matter_id)
            return self.connection.execute(
                "SELECT 1 FROM workbench_current_source_bytes "
                "WHERE matter_id=? AND action_token=? LIMIT 1", (matter_id, token)
            ).fetchone() is not None

    def upsert_source_catalog(
        self, matter_id: str, sources: Sequence[Mapping[str, object]]
    ) -> int:
        """Project only committed source deltas without rebuilding a matter."""

        prepared = self._prepare_source_catalog_rows(matter_id, sources)
        with self._lock, self.connection:
            self._active_matter_locked(matter_id)
            self._upsert_source_catalog_rows_locked(prepared)
            self._sync_source_byte_matches_locked(matter_id, sources)
        return len(prepared)

    def delete_source_catalog(
        self, matter_id: str, document_ids: Sequence[str]
    ) -> int:
        """Remove exact committed source identities from the query projection."""

        prepared = tuple(
            dict.fromkeys(self._source_document_id(document_id) for document_id in document_ids)
        )
        with self._lock, self.connection:
            self._active_matter_locked(matter_id)
            removed = self.connection.executemany(
                "DELETE FROM workbench_source_catalog WHERE matter_id=? AND document_id=?",
                [(matter_id, document_id) for document_id in prepared],
            )
            return removed.rowcount

    def replace_source_catalog(
        self, matter_id: str, sources: Sequence[Mapping[str, object]]
    ) -> int:
        """Repair the queryable projection from the transactional source registry.

        The per-matter registry and managed files remain the recovery boundary.
        This full reconciliation runs when a matter store opens; ordinary state
        transitions use the bounded upsert/delete methods above.
        """

        prepared = self._prepare_source_catalog_rows(matter_id, sources)
        with self._lock, self.connection:
            self._active_matter_locked(matter_id)
            self.connection.execute(
                "CREATE TEMP TABLE IF NOT EXISTS workbench_source_catalog_sync ("
                "document_id TEXT PRIMARY KEY) WITHOUT ROWID"
            )
            self.connection.execute("DELETE FROM workbench_source_catalog_sync")
            if prepared:
                self.connection.executemany(
                    "INSERT INTO workbench_source_catalog_sync(document_id) VALUES (?)",
                    [(row[1],) for row in prepared],
                )
                self._upsert_source_catalog_rows_locked(prepared)
                self._sync_source_byte_matches_locked(matter_id, sources)
                self.connection.execute(
                    "DELETE FROM workbench_source_catalog WHERE matter_id=? AND NOT EXISTS ("
                    "SELECT 1 FROM workbench_source_catalog_sync s "
                    "WHERE s.document_id=workbench_source_catalog.document_id)",
                    (matter_id,),
                )
            else:
                self.connection.execute(
                    "DELETE FROM workbench_source_catalog WHERE matter_id=?", (matter_id,)
                )
            self.connection.execute("DELETE FROM workbench_source_catalog_sync")
        return len(prepared)

    @staticmethod
    def source_folder_path(value: str) -> str:
        if not isinstance(value, str):
            raise WorkspaceProblem("Choose a listed source folder.")
        if not value:
            return ""
        try:
            path = unicodedata.normalize("NFC", value)
            if len(path.encode("utf-8")) > 2048 or any(unicodedata.category(c) in {"Cc", "Cf"} for c in path):
                raise ValueError("invalid folder")
            return validate_relative_path(path)
        except (ValueError, UnicodeError) as exc:
            raise WorkspaceProblem("Choose a listed source folder.") from exc

    def _source_catalog_filter(
        self, matter_id: str, *, query_key: str = "", tone: str = "",
        actionable_only: bool = False, kind: str = "", review_state: str = "",
        collection_id: str = "", source_set_id: str = "", folder: str = "",
        same_content: str = "", matching_only: bool = False,
    ) -> tuple[str, tuple[object, ...]]:
        where = ["c.matter_id=?"]
        parameters: list[object] = [matter_id]
        if query_key:
            where.append("instr(c.search_key, ?) > 0")
            parameters.append(query_key.casefold())
        if tone:
            where.append("c.tone=?")
            parameters.append(tone)
        if actionable_only:
            where.append("c.source_state!='playback_only'")
        if kind:
            where.append(_DISPLAY_KIND + "=?")
            parameters.extend((_CATALOG_KINDS, kind))
        if review_state:
            where.append("COALESCE(o.review_state,'unreviewed')=?")
            parameters.append(review_state)
        if collection_id:
            where.append("o.collection_id=?")
            parameters.append(collection_id)
        if source_set_id:
            where.append(
                "EXISTS (SELECT 1 FROM workbench_source_set_item si "
                "WHERE si.matter_id=c.matter_id AND si.document_id=c.document_id "
                "AND si.source_set_id=?)"
            )
            parameters.append(source_set_id)
        if same_content:
            if not re.fullmatch(r"[0-9a-f]{32}", same_content):
                raise WorkspaceProblem("Choose a listed source comparison.")
            where.append(
                "EXISTS (SELECT 1 FROM workbench_current_source_bytes own "
                "JOIN workbench_current_source_bytes ref ON ref.matter_id=own.matter_id "
                "AND ref.source_sha256=own.source_sha256 AND ref.byte_size=own.byte_size "
                "WHERE own.matter_id=c.matter_id AND own.document_id=c.document_id "
                "AND ref.action_token=?)"
            )
            parameters.append(same_content)
        if matching_only:
            where.append(
                "EXISTS (SELECT 1 FROM workbench_current_source_bytes own "
                "JOIN workbench_current_source_bytes peer ON peer.matter_id=own.matter_id "
                "AND peer.source_sha256=own.source_sha256 AND peer.byte_size=own.byte_size "
                "AND peer.document_id!=own.document_id "
                "WHERE own.matter_id=c.matter_id AND own.document_id=c.document_id)"
            )
        folder = self.source_folder_path(folder)
        if folder:
            # Literal separator-bound prefix: percent/underscore are not SQL
            # wildcards, and a similarly named sibling cannot enter this view.
            prefix = folder + "/"
            where.append("substr(c.relative_path,1,?)=? COLLATE BINARY")
            parameters.extend((len(prefix), prefix))
        return " WHERE " + " AND ".join(where), tuple(parameters)

    def source_catalog_folders(
        self, matter_id: str, *, folder: str = "", query_key: str = "", tone: str = "",
        kind: str = "", review_state: str = "", collection_id: str = "",
        source_set_id: str = "", limit: int = 50, offset: int = 0,
        same_content: str = "", matching_only: bool = False,
    ) -> SourceFolderPageRecord:
        """Page immediate directories; counts include descendants under current filters."""
        folder = self.source_folder_path(folder)
        predicate, parameters = self._source_catalog_filter(
            matter_id, folder=folder, query_key=query_key, tone=tone, kind=kind,
            review_state=review_state, collection_id=collection_id, source_set_id=source_set_id,
            same_content=same_content, matching_only=matching_only,
        )
        remaining_start = len(folder) + 2 if folder else 1
        cte = (
            "WITH scoped AS (SELECT substr(c.relative_path,?) AS remaining "
            "FROM workbench_source_catalog c LEFT JOIN workbench_source_organization o "
            "ON o.matter_id=c.matter_id AND o.document_id=c.document_id" + predicate + "), "
            "folders AS (SELECT substr(remaining,1,instr(remaining,'/')-1) AS name,"
            "count(*) AS source_count FROM scoped WHERE instr(remaining,'/')>0 GROUP BY name) "
        )
        with self._lock:
            self._active_matter_locked(matter_id)
            count = self.connection.execute(cte + "SELECT count(*) FROM folders",
                (remaining_start, *parameters)).fetchone()[0]
            rows = self._rows(cte + "SELECT name,source_count FROM folders "
                "ORDER BY name COLLATE NOCASE,name LIMIT ? OFFSET ?",
                (remaining_start, *parameters, min(max(int(limit), 1), 50), max(int(offset), 0)))
        return SourceFolderPageRecord(tuple(SourceFolderRecord(row['name'],
            (folder + '/' if folder else '') + row['name'], row['source_count']) for row in rows), count)

    def source_availability_fingerprint(self, matter_id: str, source_set_id: str | None = None) -> str:
        """Stream identity/version/state metadata only for the retrieval scope."""
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        digest = hashlib.sha256((b"source-availability-scoped-v4\0" if source_set_id else b"source-availability-v3\0") + matter_id.encode("ascii"))
        with self._lock:
            if self.connection.execute(
                "SELECT 1 FROM workbench_matter WHERE matter_id=?", (matter_id,),
            ).fetchone() is None:
                raise KeyError(matter_id)
            if source_set_id:
                self.source_set(matter_id, source_set_id)
            scope_catalog = (
                " AND EXISTS (SELECT 1 FROM workbench_source_set_item selected "
                "WHERE selected.matter_id=c.matter_id AND selected.document_id=c.document_id AND selected.source_set_id=?)"
                if source_set_id else ""
            )
            scope_upload = (
                " AND EXISTS (SELECT 1 FROM workbench_source_set_item selected "
                "WHERE selected.matter_id=i.matter_id AND selected.document_id=i.document_id AND selected.source_set_id=?)"
                if source_set_id else ""
            )
            parameters = (matter_id, source_set_id) if source_set_id else (matter_id,)
            rows = self.connection.execute(
                "SELECT c.document_id,c.version_id,c.content_basis_digest,c.source_state,"
                "c.media_type,c.tone,c.kind,ij.state,mj.state FROM workbench_source_catalog c "
                "LEFT JOIN workbench_ingest_job ij ON ij.matter_id=c.matter_id AND ij.document_id=c.document_id "
                "LEFT JOIN workbench_media_job mj ON mj.matter_id=c.matter_id AND mj.document_id=c.document_id "
                "AND mj.source_version_id=c.version_id WHERE c.matter_id=?" + scope_catalog + " ORDER BY c.document_id",
                parameters,
            )
            for row in rows:
                digest.update(json.dumps(tuple(row), ensure_ascii=True, separators=(",", ":")).encode("ascii"))
                digest.update(b"\n")
            digest.update(b"orphan-uploads\0")
            rows = self.connection.execute(
                "SELECT i.upload_item_id,i.upload_session_id,i.document_id,i.state,"
                "i.expected_size,i.received_size,s.state FROM workbench_upload_item i "
                "JOIN workbench_upload_session s ON s.matter_id=i.matter_id "
                "AND s.upload_session_id=i.upload_session_id "
                "LEFT JOIN workbench_source_catalog c ON c.matter_id=i.matter_id AND c.document_id=i.document_id "
                "WHERE i.matter_id=? AND s.state<>'cancelled' AND (i.document_id IS NULL OR c.document_id IS NULL) "
                + scope_upload + " ORDER BY i.upload_item_id", parameters,
            )
            for row in rows:
                digest.update(json.dumps(tuple(row), ensure_ascii=True, separators=(",", ":")).encode("ascii"))
                digest.update(b"\n")
            if source_set_id:
                self.source_set(matter_id, source_set_id)
                digest.update(b"selected-source-set\0" + source_set_id.encode("ascii") + b"\0")
                for row in self.connection.execute(
                    "SELECT document_id FROM workbench_source_set_item "
                    "WHERE matter_id=? AND source_set_id=? ORDER BY document_id",
                    (matter_id, source_set_id),
                ):
                    digest.update(row["document_id"].encode("ascii") + b"\n")
        return digest.hexdigest()

    @staticmethod
    def _source_catalog_order(sort: str) -> str:
        return {
            "newest": "COALESCE(o.added_at,c.cataloged_at) DESC,c.document_id DESC",
            "oldest": "COALESCE(o.added_at,c.cataloged_at),c.document_id",
            "name": "c.display_name_key,c.document_id",
            "name_desc": "c.display_name_key DESC,c.document_id DESC",
            "status": (
                "CASE c.tone WHEN 'attention' THEN 0 WHEN 'processing' THEN 1 ELSE 2 END,"
                "c.display_name_key,c.document_id"
            ),
        }.get(sort, "COALESCE(o.added_at,c.cataloged_at) DESC,c.document_id DESC")

    def source_catalog_position(self, matter_id: str, document_id: str, *,
                                sort: str = "newest", **filters) -> int | None:
        """Find the current source in library order without loading the catalog."""
        predicate, parameters = self._source_catalog_filter(matter_id, **filters)
        with self._lock:
            self._active_matter_locked(matter_id)
            row = self.connection.execute(
                "SELECT position FROM (SELECT c.document_id, ROW_NUMBER() OVER (ORDER BY "
                + self._source_catalog_order(sort)
                + ") AS position FROM workbench_source_catalog c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
                "LEFT JOIN workbench_source_collection sc "
                "ON sc.matter_id=o.matter_id AND sc.collection_id=o.collection_id "
                + predicate + ") ranked WHERE document_id=?",
                (*parameters, self._source_document_id(document_id)),
            ).fetchone()
        return int(row["position"]) if row is not None else None

    def source_catalog_page(
        self,
        matter_id: str,
        *,
        query_key: str = "",
        tone: str = "",
        actionable_only: bool = False,
        kind: str = "",
        review_state: str = "",
        collection_id: str = "",
        source_set_id: str = "",
        folder: str = "",
        same_content: str = "",
        matching_only: bool = False,
        sort: str = "newest",
        limit: int = 50,
        offset: int = 0,
    ) -> SourceCatalogPageRecord:
        """Return one bounded source page and database-native library counts."""

        predicate, parameters = self._source_catalog_filter(
            matter_id, query_key=query_key, tone=tone, actionable_only=actionable_only,
            kind=kind, review_state=review_state, collection_id=collection_id,
            source_set_id=source_set_id, folder=folder,
            same_content=same_content, matching_only=matching_only,
        )
        order = self._source_catalog_order(sort)
        base_join = (
            " FROM workbench_source_catalog c "
            "LEFT JOIN workbench_source_organization o "
            "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
            "LEFT JOIN workbench_source_collection sc "
            "ON sc.matter_id=o.matter_id AND sc.collection_id=o.collection_id "
        )
        limit_value = min(max(int(limit), 1), 100)
        offset_value = max(int(offset), 0)
        with self._lock:
            self._active_matter_locked(matter_id)
            stats_row = self.connection.execute(
                "SELECT COUNT(*) AS total,"
                "SUM(CASE WHEN c.tone='ready' THEN 1 ELSE 0 END) AS ready,"
                "SUM(CASE WHEN c.tone='processing' THEN 1 ELSE 0 END) AS processing,"
                "SUM(CASE WHEN c.tone='attention' THEN 1 ELSE 0 END) AS attention,"
                "SUM(CASE WHEN COALESCE(o.review_state,'unreviewed')='reviewed' THEN 1 ELSE 0 END) AS reviewed,"
                "SUM(CASE WHEN COALESCE(o.review_state,'unreviewed')='flagged' THEN 1 ELSE 0 END) AS flagged"
                + base_join
                + " WHERE c.matter_id=?",
                (matter_id,),
            ).fetchone()
            type_rows = self._rows(
                f"SELECT {_DISPLAY_KIND} AS kind,COUNT(*) AS count FROM workbench_source_catalog AS c "
                "WHERE matter_id=? GROUP BY 1",
                (_CATALOG_KINDS, matter_id),
            )
            review_rows = self._rows(
                "SELECT COALESCE(o.review_state,'unreviewed') AS state,COUNT(*) AS count"
                + base_join
                + " WHERE c.matter_id=? GROUP BY COALESCE(o.review_state,'unreviewed')",
                (matter_id,),
            )
            total_row = self.connection.execute(
                "SELECT COUNT(*) AS count" + base_join + predicate,
                tuple(parameters),
            ).fetchone()
            rows = self._rows(
                "WITH selected_page AS MATERIALIZED (SELECT c.*,COALESCE(o.collection_id,'') AS collection_id,"
                "COALESCE(sc.name,'Unfiled') AS collection_name,"
                "COALESCE(o.review_state,'unreviewed') AS review_state,COALESCE(o.source_role,'unclassified') AS source_role,"
                "COALESCE(o.added_at,c.cataloged_at) AS added_at"
                + base_join
                + predicate
                + " ORDER BY "
                + order
                + " LIMIT ? OFFSET ?),"
                "current_bytes AS MATERIALIZED (SELECT document_id,source_sha256,byte_size "
                "FROM workbench_current_source_bytes WHERE matter_id=?),"
                "byte_counts AS MATERIALIZED (SELECT source_sha256,byte_size,COUNT(*) AS match_count "
                "FROM current_bytes GROUP BY source_sha256,byte_size) "
                "SELECT c.*,COALESCE(g.match_count,0) AS byte_match_count FROM selected_page c "
                "LEFT JOIN workbench_source_byte_match own "
                "ON own.matter_id=c.matter_id AND own.document_id=c.document_id "
                "AND own.document_id IN (SELECT document_id FROM current_bytes) "
                "LEFT JOIN byte_counts g ON g.source_sha256=own.source_sha256 AND g.byte_size=own.byte_size "
                "ORDER BY "
                + order.replace("COALESCE(o.added_at,c.cataloged_at)", "c.added_at"),
                (*parameters, limit_value, offset_value, matter_id),
            )
        stats = {
            key: int((stats_row[key] if stats_row is not None else 0) or 0)
            for key in ("total", "ready", "processing", "attention", "reviewed", "flagged")
        }
        type_counts = {str(row["kind"]): int(row["count"]) for row in type_rows}
        review_counts = {str(row["state"]): int(row["count"]) for row in review_rows}
        return SourceCatalogPageRecord(
            tuple(self._source_catalog(row) for row in rows),
            int(total_row["count"] if total_row is not None else 0),
            stats,
            type_counts,
            review_counts,
        )

    def matter_readiness(self, matter_id: str) -> MatterReadinessRecord:
        """Project bounded, content-free preparation state for one matter.

        Catalog state alone is intentionally insufficient: extraction can mark
        a document ready immediately before its search-index transaction.  The
        durable ingest/media job therefore wins until it reaches terminal
        success. Upload items without a committed catalog identity are folded
        in once, so a 10,000-file selection remains visible without enumerating
        it in Python.
        """

        with self._lock:
            self._active_matter_locked(matter_id)
            data_version = int(
                self.connection.execute("PRAGMA data_version").fetchone()[0]
            )
            cache_token = (self.connection.total_changes, data_version)
            cached = self._matter_readiness_cache.get(matter_id)
            if cached is not None and cached[0] == cache_token:
                return cached[1]
            suffix_parameters = {
                f"load_suffix_{index}": suffix for index, suffix in enumerate(sorted(LOAD_FILE_SUFFIXES))
            }
            suffix_predicate = " OR ".join(
                f"lower(substr(c.display_name,-length(:{key})))=:{key}" for key in suffix_parameters
            )
            row = self.connection.execute(
                "WITH catalog_base AS ("
                "SELECT c.document_id,c.media_type,c.kind,c.tone,c.source_state,c.updated_at AS catalog_updated_at,"
                "(c.origin='upload' AND c.media_type=:load_media_type AND (" + suffix_predicate + ")) AS stored_load_file,"
                "ij.state AS ingest_state,ij.stage AS ingest_stage,"
                "ij.updated_at AS ingest_updated_at,mj.state AS media_state,"
                "mj.updated_at AS media_updated_at "
                "FROM workbench_source_catalog c "
                "LEFT JOIN workbench_ingest_job ij ON ij.matter_id=c.matter_id "
                "AND ij.document_id=c.document_id "
                "LEFT JOIN workbench_media_job mj ON mj.matter_id=c.matter_id "
                "AND mj.document_id=c.document_id AND mj.source_version_id=c.version_id "
                "WHERE c.matter_id=:matter_id),"
                "catalog_effective AS ("
                "SELECT document_id,1 AS saved_count,"
                "CASE WHEN stored_load_file OR media_type IN (SELECT value FROM json_each(:archives)) THEN 0 WHEN tone='ready' OR ingest_state='succeeded' "
                "OR media_state IN ('succeeded','degraded') "
                "OR (ingest_state='running' AND instr(lower(ingest_stage),'index')>0) "
                "THEN 1 ELSE 0 END AS extracted_count,"
                "CASE "
                "WHEN ingest_state IN ('queued','running') "
                "OR media_state IN ('queued','running') THEN 'processing' "
                "WHEN ingest_state IN ('failed','cancelled') "
                "OR media_state IN ('failed','cancelled') THEN 'attention' "
                "WHEN stored_load_file AND source_state IN ('queued','processing') THEN 'processing' "
                "WHEN stored_load_file THEN 'attention' "
                "WHEN tone='attention' THEN 'attention' "
                "WHEN tone='processing' THEN 'processing' "
                "WHEN tone='ready' THEN 'ready' ELSE 'processing' END AS effective_state,"
                "CASE "
                "WHEN ingest_state IN ('queued','running') "
                "AND instr(lower(ingest_stage),'index')>0 THEN 'indexing' "
                "WHEN ingest_state IN ('queued','running') THEN 'extracting' "
                "WHEN media_state IN ('queued','running') THEN 'transcribing' "
                "WHEN stored_load_file AND (COALESCE(ingest_state,'') IN ('failed','cancelled') "
                "OR COALESCE(media_state,'') IN ('failed','cancelled')) THEN '' "
                "WHEN stored_load_file AND source_state IN ('queued','processing') THEN 'extracting' "
                "WHEN stored_load_file THEN '' "
                "WHEN tone='processing' AND kind IN ('AUDIO','VIDEO') THEN 'transcribing' "
                "WHEN tone='processing' THEN 'extracting' ELSE '' END AS activity,"
                "max(catalog_updated_at,COALESCE(ingest_updated_at,catalog_updated_at),"
                "COALESCE(media_updated_at,catalog_updated_at)) AS updated_at,"
                "CASE WHEN stored_load_file AND source_state='ready' "
                "AND COALESCE(ingest_state,'') NOT IN ('queued','running','failed','cancelled') "
                "AND COALESCE(media_state,'') NOT IN ('queued','running','failed','cancelled') "
                "THEN 1 ELSE 0 END AS stored_only_count "
                "FROM catalog_base),"
                "orphan_upload_state AS ("
                "SELECT i.upload_item_id AS document_id,"
                "CASE WHEN i.received_size=i.expected_size "
                "AND i.state IN ('uploaded','queued') THEN 1 ELSE 0 END AS saved_count,"
                "0 AS extracted_count,"
                "CASE WHEN i.state IN ('failed','cancelled') OR (i.document_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM workbench_ingest_job ij "
                "WHERE ij.matter_id=i.matter_id AND ij.document_id=i.document_id "
                "AND ij.state IN ('queued','running')) "
                "AND NOT EXISTS (SELECT 1 FROM workbench_media_job mj "
                "WHERE mj.matter_id=i.matter_id AND mj.document_id=i.document_id "
                "AND mj.state IN ('queued','running'))) "
                "THEN 'attention' ELSE 'processing' END AS effective_state,"
                "i.updated_at "
                "FROM workbench_upload_item i "
                "JOIN workbench_upload_session s ON s.matter_id=i.matter_id "
                "AND s.upload_session_id=i.upload_session_id "
                "LEFT JOIN workbench_source_catalog c ON c.matter_id=i.matter_id "
                "AND c.document_id=i.document_id "
                "WHERE i.matter_id=:matter_id AND s.state<>'cancelled' "
                "AND (i.document_id IS NULL OR c.document_id IS NULL)),"
                "orphan_upload AS (SELECT document_id,saved_count,extracted_count,effective_state,"
                "CASE WHEN effective_state='attention' THEN '' ELSE 'uploading' END AS activity,"
                "updated_at,0 AS stored_only_count FROM orphan_upload_state),"
                "combined AS (SELECT * FROM catalog_effective UNION ALL SELECT * FROM orphan_upload) "
                "SELECT COUNT(*) AS total_count,"
                "COALESCE(SUM(saved_count),0) AS saved_count,"
                "COALESCE(SUM(extracted_count),0) AS extracted_count,"
                "COALESCE(SUM(effective_state='ready'),0) AS searchable_count,"
                "COALESCE(SUM(effective_state='processing'),0) AS processing_count,"
                "COALESCE(SUM(effective_state='attention'),0) AS attention_count,"
                "COALESCE(SUM(activity='uploading'),0) AS uploading_count,"
                "COALESCE(SUM(activity='extracting'),0) AS extracting_count,"
                "COALESCE(SUM(activity='indexing'),0) AS indexing_count,"
                "COALESCE(SUM(activity='transcribing'),0) AS transcribing_count,"
                "COALESCE(SUM(stored_only_count),0) AS stored_only_count,"
                "(SELECT COUNT(*) FROM workbench_media_summary "
                "WHERE matter_id=:matter_id AND state IN ('queued','running','stale')) "
                "AS overview_processing_count,"
                "(SELECT COUNT(*) FROM workbench_media_summary "
                "WHERE matter_id=:matter_id AND state='failed') AS overview_attention_count,"
                "(SELECT COUNT(*) FROM workbench_source_catalog WHERE matter_id=:matter_id "
                "AND source_state='playback_only') AS playback_only_count,"
                "(SELECT COUNT(*) FROM workbench_source_catalog WHERE matter_id=:matter_id "
                "AND source_state='needs_review') AS recording_review_count,"
                "(SELECT COUNT(*) FROM workbench_source_catalog WHERE matter_id=:matter_id "
                "AND media_type='message/rfc822') AS email_count,"
                "(SELECT COUNT(*) FROM workbench_source_catalog WHERE matter_id=:matter_id "
                "AND media_type='application/pdf') AS pdf_count,"
                "COALESCE(MAX(updated_at),(SELECT updated_at FROM workbench_matter "
                "WHERE matter_id=:matter_id)) AS updated_at FROM combined",
                {"matter_id": matter_id, "load_media_type": LOAD_FILE_MEDIA_TYPE, "archives": _ARCHIVE_TYPES, **suffix_parameters},
            ).fetchone()
            if row is None:
                raise KeyError(matter_id)
            total = int(row["total_count"] or 0)
            searchable = int(row["searchable_count"] or 0)
            processing = int(row["processing_count"] or 0)
            attention = int(row["attention_count"] or 0)
            if total == 0:
                state = "empty"
            elif processing:
                state = "preparing"
            elif attention:
                state = "attention"
            elif searchable == total:
                state = "ready"
            else:
                state = "preparing"
            record = MatterReadinessRecord(
                matter_id=matter_id,
                state=state,
                total_count=total,
                saved_count=min(int(row["saved_count"] or 0), total),
                extracted_count=min(int(row["extracted_count"] or 0), total),
                searchable_count=searchable,
                processing_count=processing,
                attention_count=attention,
                uploading_count=int(row["uploading_count"] or 0),
                extracting_count=int(row["extracting_count"] or 0),
                indexing_count=int(row["indexing_count"] or 0),
                transcribing_count=int(row["transcribing_count"] or 0),
                overview_processing_count=int(row["overview_processing_count"] or 0),
                overview_attention_count=int(row["overview_attention_count"] or 0),
                progress_percent=round((searchable / total) * 100) if total else 0,
                updated_at=str(row["updated_at"] or self._now()),
                playback_only_count=int(row["playback_only_count"] or 0),
                recording_review_count=int(row["recording_review_count"] or 0),
                email_count=int(row["email_count"] or 0),
                pdf_count=int(row["pdf_count"] or 0),
                stored_only_count=int(row["stored_only_count"] or 0),
            )
            self._matter_readiness_cache[matter_id] = (cache_token, record)
            return record

    def source_catalog_record(
        self, matter_id: str, document_id: str
    ) -> SourceCatalogRecord:
        """Resolve one current catalog source without rebuilding the manifest."""

        value = self._source_document_id(document_id)
        with self._lock:
            self._active_matter_locked(matter_id)
            row = self.connection.execute(
                "SELECT c.*,COALESCE(o.collection_id,'') AS collection_id,"
                "COALESCE(sc.name,'Unfiled') AS collection_name,"
                "COALESCE(o.review_state,'unreviewed') AS review_state,COALESCE(o.source_role,'unclassified') AS source_role,"
                "COALESCE(o.added_at,c.cataloged_at) AS added_at "
                "FROM workbench_source_catalog c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
                "LEFT JOIN workbench_source_collection sc "
                "ON sc.matter_id=o.matter_id AND sc.collection_id=o.collection_id "
                "WHERE c.matter_id=? AND c.document_id=?",
                (matter_id, value),
            ).fetchone()
        if row is None:
            raise KeyError(document_id)
        return self._source_catalog(row)

    def source_catalog_neighbor(
        self, matter_id: str, document_id: str, direction: str
    ) -> SourceCatalogRecord | None:
        """Return one adjacent source in stable oldest-first review order."""

        value = self._source_document_id(document_id)
        if direction not in {"previous", "next"}:
            raise ValueError("invalid source neighbor direction")
        with self._lock:
            self._active_matter_locked(matter_id)
            current = self.connection.execute(
                "SELECT COALESCE(o.added_at,c.cataloged_at) AS added_at "
                "FROM workbench_source_catalog c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
                "WHERE c.matter_id=? AND c.document_id=?",
                (matter_id, value),
            ).fetchone()
            if current is None:
                raise KeyError(document_id)
            comparison = "<" if direction == "previous" else ">"
            order = "DESC" if direction == "previous" else "ASC"
            row = self.connection.execute(
                "SELECT c.*,COALESCE(o.collection_id,'') AS collection_id,"
                "COALESCE(sc.name,'Unfiled') AS collection_name,"
                "COALESCE(o.review_state,'unreviewed') AS review_state,COALESCE(o.source_role,'unclassified') AS source_role,"
                "COALESCE(o.added_at,c.cataloged_at) AS added_at "
                "FROM workbench_source_catalog c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
                "LEFT JOIN workbench_source_collection sc "
                "ON sc.matter_id=o.matter_id AND sc.collection_id=o.collection_id "
                "WHERE c.matter_id=? AND (COALESCE(o.added_at,c.cataloged_at) "
                + comparison
                + " ? OR (COALESCE(o.added_at,c.cataloged_at)=? AND c.document_id "
                + comparison
                + " ?)) ORDER BY COALESCE(o.added_at,c.cataloged_at) "
                + order
                + ",c.document_id "
                + order
                + " LIMIT 1",
                (matter_id, current["added_at"], current["added_at"], value),
            ).fetchone()
        return self._source_catalog(row) if row is not None else None

    def reconcile_source_organizations(
        self,
        matter_id: str,
        sources: Sequence[tuple[str, str, str]],
    ) -> int:
        """Attach manifest sources missing A8 metadata without changing source bytes."""

        prepared: list[tuple[str, str, str]] = []
        for document_id, origin, relative_path in sources:
            self._source_document_id(document_id)
            if origin not in {"upload", "registered"}:
                raise ValueError("invalid source origin")
            value = self._safe_text(
                relative_path,
                label="Source relative path",
                maximum=2_048,
            )
            prepared.append((document_id, origin, value))
        now = self._now()
        inserted = 0
        with self._lock, self.connection:
            matter = self._active_matter_locked(matter_id)
            collection_by_origin: dict[str, SourceCollectionRecord] = {}
            for document_id, origin, relative_path in prepared:
                exists = self.connection.execute(
                    "SELECT 1 FROM workbench_source_organization "
                    "WHERE matter_id=? AND document_id=?",
                    (matter_id, document_id),
                ).fetchone()
                if exists is not None:
                    continue
                collection = collection_by_origin.get(origin)
                if collection is None:
                    requested = (
                        "Existing uploads" if origin == "upload" else "Existing registered sources"
                    )
                    row = self.connection.execute(
                        "SELECT collection_id,matter_id,name,kind,created_by,created_at,updated_at,"
                        "0 AS source_count FROM workbench_source_collection "
                        "WHERE matter_id=? AND name_key=?",
                        (matter_id, requested.casefold()),
                    ).fetchone()
                    collection = (
                        self._source_collection(row)
                        if row is not None
                        else self._create_source_collection_locked(
                            matter_id,
                            requested,
                            "migrated",
                            matter["owner_id"],
                            now,
                        )
                    )
                    collection_by_origin[origin] = collection
                self.connection.execute(
                    "INSERT INTO workbench_source_organization("
                    "matter_id,document_id,collection_id,relative_path,review_state,"
                    "added_by,added_at,updated_by,updated_at) "
                    "VALUES (?,?,?,?,'unreviewed',?,?,?,?)",
                    (
                        matter_id,
                        document_id,
                        collection.collection_id,
                        relative_path,
                        matter["owner_id"],
                        now,
                        matter["owner_id"],
                        now,
                    ),
                )
                inserted += 1
            if inserted:
                self.connection.execute(
                    "UPDATE workbench_source_collection SET updated_at=? WHERE matter_id=?",
                    (now, matter_id),
                )
        return inserted

    def source_organizations(
        self, matter_id: str
    ) -> tuple[SourceOrganizationRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT matter_id,document_id,collection_id,relative_path,review_state,"
                "added_by,added_at,updated_by,updated_at,source_role "
                "FROM workbench_source_organization WHERE matter_id=?",
                (matter_id,),
            )
        return tuple(self._source_organization(row) for row in rows)

    def source_collections(self, matter_id: str) -> tuple[SourceCollectionRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT c.collection_id,c.matter_id,c.name,c.kind,c.created_by,c.created_at,"
                "c.updated_at,COUNT(o.document_id) AS source_count "
                "FROM workbench_source_collection c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.collection_id=c.collection_id AND o.matter_id=c.matter_id "
                "WHERE c.matter_id=? GROUP BY c.collection_id "
                "ORDER BY c.updated_at DESC,c.collection_id",
                (matter_id,),
            )
        return tuple(self._source_collection(row) for row in rows)

    def source_collection(self, matter_id: str, collection_id: str) -> SourceCollectionRecord:
        if not _SOURCE_COLLECTION.fullmatch(collection_id or ""):
            raise KeyError(collection_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT c.collection_id,c.matter_id,c.name,c.kind,c.created_by,c.created_at,"
                "c.updated_at,COUNT(o.document_id) AS source_count "
                "FROM workbench_source_collection c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.collection_id=c.collection_id AND o.matter_id=c.matter_id "
                "WHERE c.matter_id=? AND c.collection_id=? GROUP BY c.collection_id",
                (matter_id, collection_id),
            ).fetchone()
        if row is None:
            raise KeyError(collection_id)
        return self._source_collection(row)

    def rename_source_collection(
        self, matter_id: str, collection_id: str, name: str, actor_id: str
    ) -> SourceCollectionRecord:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        value = self._safe_text(name, label="Collection name", maximum=160)
        now = self._now()
        with self._member_write(matter_id, actor):
            current = self.source_collection(matter_id, collection_id)
            collision = self.connection.execute(
                "SELECT 1 FROM workbench_source_collection WHERE matter_id=? "
                "AND name_key=? AND collection_id<>?",
                (matter_id, value.casefold(), collection_id),
            ).fetchone()
            if collision is not None:
                raise WorkspaceProblem("Another collection already uses that name.")
            self.connection.execute(
                "UPDATE workbench_source_collection SET name=?,name_key=?,updated_at=? "
                "WHERE matter_id=? AND collection_id=?",
                (value, value.casefold(), now, matter_id, collection_id),
            )
        return SourceCollectionRecord(
            current.collection_id,
            current.matter_id,
            value,
            current.kind,
            current.created_by,
            current.created_at,
            now,
            current.source_count,
        )

    def register_source_organizations(
        self,
        matter_id: str,
        collection_id: str,
        sources: Sequence[tuple[str, str]],
        actor_id: str,
    ) -> int:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        prepared = [
            (
                self._source_document_id(document_id),
                self._safe_text(relative_path, label="Source relative path", maximum=2_048),
            )
            for document_id, relative_path in sources
        ]
        now = self._now()
        with self._member_write(matter_id, actor):
            self.source_collection(matter_id, collection_id)
            for document_id, relative_path in prepared:
                self.connection.execute(
                    "INSERT INTO workbench_source_organization("
                    "matter_id,document_id,collection_id,relative_path,review_state,"
                    "added_by,added_at,updated_by,updated_at) "
                    "VALUES (?,?,?,?,'unreviewed',?,?,?,?) "
                    "ON CONFLICT(matter_id,document_id) DO UPDATE SET "
                    "relative_path=excluded.relative_path,updated_by=excluded.updated_by,"
                    "updated_at=excluded.updated_at",
                    (
                        matter_id,
                        document_id,
                        collection_id,
                        relative_path,
                        actor,
                        now,
                        actor,
                        now,
                    ),
                )
            self.connection.execute(
                "UPDATE workbench_source_collection SET updated_at=? "
                "WHERE matter_id=? AND collection_id=?",
                (now, matter_id, collection_id),
            )
        return len(prepared)

    def _require_sources_locked(
        self, matter_id: str, document_ids: Sequence[str]
    ) -> tuple[str, ...]:
        values = tuple(dict.fromkeys(self._source_document_id(value) for value in document_ids))
        if not values:
            raise WorkspaceProblem("Select at least one source.")
        rows = self._rows(
            "SELECT document_id FROM workbench_source_organization WHERE matter_id=? "
            "AND document_id IN (" + ",".join("?" for _ in values) + ")",
            (matter_id, *values),
        )
        if {row["document_id"] for row in rows} != set(values):
            raise KeyError("source")
        return values

    def update_source_review_state(
        self, matter_id: str, document_ids: Sequence[str], state: str, actor_id: str
    ) -> int:
        if state not in {"unreviewed", "reviewed", "flagged"}:
            raise WorkspaceProblem("Choose a valid review state.")
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        with self._member_write(matter_id, actor):
            values = self._require_sources_locked(matter_id, document_ids)
            changed = self.connection.execute(
                "UPDATE workbench_source_organization SET review_state=?,updated_by=?,updated_at=? "
                "WHERE matter_id=? AND document_id IN ("
                + ",".join("?" for _ in values)
                + ")",
                (state, actor, now, matter_id, *values),
            ).rowcount
        return changed

    def move_sources_to_collection(
        self,
        matter_id: str,
        document_ids: Sequence[str],
        collection_id: str,
        actor_id: str,
    ) -> int:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        with self._member_write(matter_id, actor):
            self.source_collection(matter_id, collection_id)
            values = self._require_sources_locked(matter_id, document_ids)
            changed = self.connection.execute(
                "UPDATE workbench_source_organization SET collection_id=?,updated_by=?,updated_at=? "
                "WHERE matter_id=? AND document_id IN ("
                + ",".join("?" for _ in values)
                + ")",
                (collection_id, actor, now, matter_id, *values),
            ).rowcount
            self.connection.execute(
                "UPDATE workbench_source_collection SET updated_at=? "
                "WHERE matter_id=? AND collection_id=?",
                (now, matter_id, collection_id),
            )
        return changed

    def create_source_set(
        self, matter_id: str, name: str, document_ids: Sequence[str], actor_id: str
    ) -> SourceSetRecord:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        with self._member_write(matter_id, actor):
            values = self._require_sources_locked(matter_id, document_ids)
            return self._insert_source_set_locked(matter_id, name, values, actor)

    def _insert_source_set_locked(
        self, matter_id: str, name: str, values: Sequence[str], actor: str
    ) -> SourceSetRecord:
        now = self._now()
        final_name, name_key = self._unique_library_name_locked(
            "workbench_source_set", matter_id, name
        )
        source_set_id = f"source-set-{uuid.uuid4().hex}"
        self.connection.execute(
            "INSERT INTO workbench_source_set("
            "source_set_id,matter_id,name,name_key,created_by,created_at,updated_by,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (source_set_id, matter_id, final_name, name_key, actor, now, actor, now),
        )
        self.connection.executemany(
            "INSERT INTO workbench_source_set_item("
            "source_set_id,matter_id,document_id,added_by,added_at) VALUES (?,?,?,?,?)",
            [(source_set_id, matter_id, value, actor, now) for value in values],
        )
        return SourceSetRecord(
            source_set_id, matter_id, final_name, actor, now, actor, now, len(values)
        )

    def singleton_source_set(
        self, matter_id: str, document_id: str, name: str, actor_id: str
    ) -> SourceSetRecord:
        """Return a reusable one-source scope, creating it only when needed."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        value = self._source_document_id(document_id)
        with self._member_write(matter_id, actor):
            self._require_sources_locked(matter_id, (value,))
            row = self.connection.execute(
                "SELECT s.source_set_id,s.matter_id,s.name,s.created_by,s.created_at,"
                "s.updated_by,s.updated_at,1 AS source_count "
                "FROM workbench_source_set s "
                "JOIN workbench_source_set_item target "
                "ON target.source_set_id=s.source_set_id AND target.matter_id=s.matter_id "
                "WHERE s.matter_id=? AND target.document_id=? "
                "AND NOT EXISTS (SELECT 1 FROM workbench_source_set_item other "
                "WHERE other.source_set_id=s.source_set_id "
                "AND other.document_id<>target.document_id) "
                "ORDER BY s.updated_at DESC,s.source_set_id LIMIT 1",
                (matter_id, value),
            ).fetchone()
            if row is not None:
                return self._source_set(row)
            return self._insert_source_set_locked(matter_id, name, (value,), actor)

    def add_sources_to_set(
        self,
        matter_id: str,
        source_set_id: str,
        document_ids: Sequence[str],
        actor_id: str,
    ) -> int:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        with self._member_write(matter_id, actor):
            self.source_set(matter_id, source_set_id)
            values = self._require_sources_locked(matter_id, document_ids)
            before = self.connection.total_changes
            self.connection.executemany(
                "INSERT OR IGNORE INTO workbench_source_set_item("
                "source_set_id,matter_id,document_id,added_by,added_at) VALUES (?,?,?,?,?)",
                [(source_set_id, matter_id, value, actor, now) for value in values],
            )
            changed = self.connection.total_changes - before
            self.connection.execute(
                "UPDATE workbench_source_set SET updated_by=?,updated_at=? "
                "WHERE matter_id=? AND source_set_id=?",
                (actor, now, matter_id, source_set_id),
            )
        return changed

    def source_sets(self, matter_id: str) -> tuple[SourceSetRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT s.source_set_id,s.matter_id,s.name,s.created_by,s.created_at,"
                "s.updated_by,s.updated_at,COUNT(i.document_id) AS source_count "
                "FROM workbench_source_set s LEFT JOIN workbench_source_set_item i "
                "ON i.source_set_id=s.source_set_id AND i.matter_id=s.matter_id "
                "WHERE s.matter_id=? GROUP BY s.source_set_id "
                "ORDER BY s.updated_at DESC,s.source_set_id",
                (matter_id,),
            )
        return tuple(self._source_set(row) for row in rows)

    def source_set(self, matter_id: str, source_set_id: str) -> SourceSetRecord:
        if not _SOURCE_SET.fullmatch(source_set_id or ""):
            raise KeyError(source_set_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT s.source_set_id,s.matter_id,s.name,s.created_by,s.created_at,"
                "s.updated_by,s.updated_at,COUNT(i.document_id) AS source_count "
                "FROM workbench_source_set s LEFT JOIN workbench_source_set_item i "
                "ON i.source_set_id=s.source_set_id AND i.matter_id=s.matter_id "
                "WHERE s.matter_id=? AND s.source_set_id=? GROUP BY s.source_set_id",
                (matter_id, source_set_id),
            ).fetchone()
        if row is None:
            raise KeyError(source_set_id)
        return self._source_set(row)

    def source_set_document_ids(self, matter_id: str, source_set_id: str) -> frozenset[str]:
        self.source_set(matter_id, source_set_id)
        with self._lock:
            rows = self._rows(
                "SELECT document_id FROM workbench_source_set_item "
                "WHERE matter_id=? AND source_set_id=? ORDER BY document_id",
                (matter_id, source_set_id),
            )
        return frozenset(row["document_id"] for row in rows)

    def remove_source_organization(self, matter_id: str, document_id: str) -> None:
        value = self._source_document_id(document_id)
        with self._lock, self.connection:
            self.connection.execute(
                "DELETE FROM workbench_source_set_item WHERE matter_id=? AND document_id=?",
                (matter_id, value),
            )
            self.connection.execute(
                "DELETE FROM workbench_source_organization WHERE matter_id=? AND document_id=?",
                (matter_id, value),
            )
            self.connection.execute(
                "DELETE FROM workbench_matter_activity WHERE matter_id=? "
                "AND activity_kind='source' AND object_id=?",
                (matter_id, value),
            )
