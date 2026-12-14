"""Live workspace scope and original checks shared by Search and Case Assistant."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile

from .exact_search import parse_indexed_query
from .exact_search_results import ExactSearchChanged
from .indexed_search import IndexedExactSearchBackend
from .modules import ModuleDatabase
from .modules.discovery_review.production import ProductionRepository
from .production_links import family_links
from .source_locations import SourceScanItem


def verify_original(store, locations, key):
    doc = store.get(key)
    if doc.origin == "registered":
        if locations is None:
            raise ValueError("Registered source location registry is unavailable.")
        item = SourceScanItem(
            doc.relative_path, Path(doc.relative_path).name, doc.media_type,
            doc.size, doc.stable_device, doc.stable_inode, doc.stable_mtime_ns,
        )
        with tempfile.TemporaryDirectory(prefix="ci-verify-") as tmp_dir:
            staged = locations.stage(doc.source_location_id, item, Path(tmp_dir))
            if doc.digest and staged.sha256 != doc.digest:
                raise ValueError("Registered original changed on disk.")
    else:
        store.source_path(key, verify_digest=True)


def scope_ids(workspace, scope):
    matter, source_set_id, collection_id = scope
    with workspace._lock:
        allowed = None
        if source_set_id:
            allowed = workspace.source_set_document_ids(matter, source_set_id)
        if collection_id:
            workspace.source_collection(matter, collection_id)
            members = frozenset(item.document_id for item in workspace.source_organizations(matter)
                                if item.collection_id == collection_id)
            allowed = members if allowed is None else allowed & members
    return allowed


def _family_fields(workspace, matter, store, all_records, labels, *, allowed=None):
    collections = {item.document_id: item.collection_id for item in all_records
                   if item.source_role == "discovery_production"}
    docs = (store.get(key) for key in collections if key in store.documents)
    groups, raw_gaps = family_links(store, docs, collections=collections)
    parents = {}
    statuses = {}
    load_ids = set()
    repo = ProductionRepository(ModuleDatabase(workspace.connection, workspace._lock))
    for group in groups:
        load_ids.update((group["dat_document_id"], group["index_document_id"]))
        for member in group["members"]:
            key = member["document_id"]
            if allowed is not None and key not in allowed:
                continue
            begin, end = member["begin_bates"], member["end_bates"]
            label = begin if begin == end else f"{begin}–{end}"
            status = repo.document_status(matter, key)
            statuses[key] = status
            if labels.get(key, label) != label or status != "complete":
                labels.pop(key, None)
                continue
            labels[key] = label
            parents[key] = group["parent"]
    if allowed is None:
        gaps = raw_gaps
    else:
        scoped_collections = {collections[key] for key in allowed if key in collections}
        gaps = [gap for gap in raw_gaps
                if gap["document_id"] in allowed or collections.get(gap["document_id"]) in scoped_collections]
    for gap in gaps:
        load_ids.add(gap["document_id"])
    return parents, gaps, frozenset(load_ids), statuses


def _live_metadata(workspace, matter, store, names, allowed):
    fields = {}
    with workspace._lock:
        all_records = workspace.source_organizations(matter)
        records = (tuple(item for item in all_records if item.document_id in allowed)
                   if allowed is not None else all_records)
        if "role" in names:
            fields["role"] = {item.document_id: item.source_role for item in records}
        if "collection" in names:
            labels = {row.collection_id: row.name for row in workspace.source_collections(matter)}
            fields["collection"] = {item.document_id: (item.collection_id, labels[item.collection_id])
                                    for item in records if item.collection_id in labels}
        if "bates" in names:
            # Only uniquely associated, current produced identifiers qualify.
            # An internal Team ID is not a produced Bates reference.
            repo = ProductionRepository(ModuleDatabase(workspace.connection, workspace._lock))
            fields["bates"] = repo.document_bates_ranges(matter, allowed, store=store)
    return fields, all_records


def _live_fields_snapshot(workspace, matter, store, names, allowed):
    if not names.intersection({"role", "collection", "bates"}):
        return {}, {}, [], None
    revision = getattr(store, "revision", None)
    fields, all_records = _live_metadata(workspace, matter, store, names, allowed)
    parents, gaps, load_ids, statuses = {}, [], frozenset(), {}
    base_bates = dict(fields.get("bates", ()))
    if "bates" in names:
        parents, gaps, load_ids, statuses = _family_fields(
            workspace, matter, store, all_records, fields["bates"], allowed=allowed,
        )
    snapshot = (revision, all_records, base_bates, load_ids, statuses)
    return fields, parents, gaps, snapshot


def live_fields(workspace, matter, store, names, allowed):
    fields, parents, gaps, _ = _live_fields_snapshot(workspace, matter, store, names, allowed)
    return fields, parents, gaps


def _fields_unchanged(workspace, matter, store, names, allowed, before_fields, snapshot):
    if snapshot is None:
        return True
    before_revision, before_records, before_bates, load_ids, before_statuses = snapshot
    if getattr(store, "revision", None) != before_revision:
        return False
    after_fields, after_records = _live_metadata(workspace, matter, store, names, allowed)
    if after_records != before_records:
        return False
    if "role" in names and after_fields.get("role") != before_fields.get("role"):
        return False
    if "collection" in names and after_fields.get("collection") != before_fields.get("collection"):
        return False
    if "bates" in names:
        if after_fields.get("bates") != before_bates:
            return False
        if before_statuses:
            repo = ProductionRepository(ModuleDatabase(workspace.connection, workspace._lock))
            for key, expected in before_statuses.items():
                if repo.document_status(matter, key) != expected:
                    return False
        if load_ids:
            with store.mutation_guard():
                for key in load_ids:
                    try:
                        store.source_path(key, verify_digest=True)
                    except (KeyError, OSError, RuntimeError, ValueError):
                        return False
    return True


def exact_page(backend, workspace, store, locations, query, *, scope, allowed, authorize, page, page_size,
               expected_fingerprint="", case_sensitive=False, connection=None, lock=None, ephemeral=False, window=None):
    if not authorize():
        raise PermissionError("Exact-search access is unavailable")
    if not isinstance(backend, IndexedExactSearchBackend):
        documents = (doc for key, doc in store.documents.items() if allowed is None or key in allowed)
        result = backend.search(documents, query, scope=scope, page=page, page_size=page_size,
                                expected_fingerprint=expected_fingerprint)
        if window is not None:
            for item in result.items:
                document = store.get(item.document_id)
                window.add(document, document.iter_parsed_units(), item.explanation,
                           item.explanation.positionals())
    else:
        names = parse_indexed_query(query, case_sensitive=case_sensitive).field_names()
        attributes, parents, gaps, snapshot = _live_fields_snapshot(workspace, scope[0], store, names, allowed)
        result = backend.page(
            store, query, scope=scope, allowed=allowed, page=page, page_size=page_size,
            expected_fingerprint=expected_fingerprint, case_sensitive=case_sensitive,
            attributes=attributes, verify_original=lambda key: verify_original(store, locations, key),
            authorize=authorize, connection=connection, lock=lock, ephemeral=ephemeral, window=window,
        )
        if not _fields_unchanged(workspace, scope[0], store, names, allowed, attributes, snapshot):
            if (attributes, parents, gaps) != live_fields(workspace, scope[0], store, names, allowed):
                raise ExactSearchChanged("Source fields changed during search.")
        if parents or gaps:
            notices = tuple(f"{item['document_id']} · row {item['row']} · {item['reason']}" for item in gaps)
            result = replace(result, family_gaps=notices, items=tuple(
                replace(item, family_parent=parents.get(item.document_id, "")) for item in result.items
            ))
    if not authorize():
        raise PermissionError("Exact-search access is unavailable")
    return result
