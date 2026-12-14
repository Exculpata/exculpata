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


def _family_fields(workspace, matter, store, records, labels):
    collections = {item.document_id: item.collection_id for item in records
                   if item.source_role == "discovery_production"}
    docs = (store.get(key) for key in collections if key in store.documents)
    groups, gaps = family_links(store, docs, collections=collections)
    parents = {}
    repo = ProductionRepository(ModuleDatabase(workspace.connection, workspace._lock))
    for group in groups:
        for member in group["members"]:
            key = member["document_id"]
            begin, end = member["begin_bates"], member["end_bates"]
            label = begin if begin == end else f"{begin}–{end}"
            if labels.get(key, label) != label or repo.document_status(matter, key) != "complete":
                labels.pop(key, None)
                continue
            labels[key] = label
            parents[key] = group["parent"]
    return parents, gaps


def live_fields(workspace, matter, store, names, allowed):
    fields, parents, gaps = {}, {}, []
    if not names.intersection({"role", "collection", "bates"}):
        return fields, parents, gaps
    with workspace._lock:
        records = workspace.source_organizations(matter)
        if allowed is not None:
            records = tuple(item for item in records if item.document_id in allowed)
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
    if "bates" in names:
        parents, gaps = _family_fields(workspace, matter, store, records, fields["bates"])
    return fields, parents, gaps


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
        attributes, parents, gaps = live_fields(workspace, scope[0], store, names, allowed)
        result = backend.page(
            store, query, scope=scope, allowed=allowed, page=page, page_size=page_size,
            expected_fingerprint=expected_fingerprint, case_sensitive=case_sensitive,
            attributes=attributes, verify_original=lambda key: verify_original(store, locations, key),
            authorize=authorize, connection=connection, lock=lock, ephemeral=ephemeral, window=window,
        )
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
