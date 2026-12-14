"""Join explicit DAT families to verified originals in one supplied source scope."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
import unicodedata

from .source_load_files import production_families, unverified_family_rows

_INDEX_SUFFIXES = frozenset({".lfp", ".opt", ".dii"})


def _path(value):
    return PurePosixPath(unicodedata.normalize("NFC", value.replace("\\", "/")).casefold())


def _original(store, doc):
    current = store.get(doc.document_id)
    if (current.state != "ready" or current.origin != "upload" or not doc.digest
            or (current.version_id, current.digest) != (doc.version_id, doc.digest)):
        raise ValueError("Production member changed")
    return store.source_path(doc.document_id, verify_digest=True)


def _bind(member, directory, paths):
    value = member.get("native_path") or member.get("text_path")
    image_only = not value
    if image_only and len(member["image_paths"]) == 1:
        value = member["image_paths"][0]
    if not value:
        return None
    candidate = _path(value)
    allowed = {directory / candidate}
    if directory.parts:
        root = PurePosixPath(directory.parts[0])
        allowed.add(root / candidate)
        if candidate.is_relative_to(root):
            allowed.add(candidate)
    targets = [doc for path in allowed for doc in paths.get(path, ())]
    if len(targets) != 1:
        return None
    doc, = targets
    if image_only and not doc.media_type.startswith("image/"):
        return None
    if _path(doc.display_name).suffix in _INDEX_SUFFIXES | {".dat"}:
        return None
    return doc


def family_links(store, documents, *, collections=None, selected_dat=None, field_map=None):
    """Never follow metadata paths or reach outside the caller's authorized population."""
    paths, sets = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
    families, gaps = [], []
    remaining = 64 * 1024**2
    for doc in documents:
        if getattr(doc, "origin", "upload") != "upload":
            continue
        path = _path(doc.relative_path or doc.display_name)
        collection = collections.get(getattr(doc, "document_id", None)) if collections is not None else None
        paths[collection][path].append(doc)
        if path.suffix == ".dat" or path.suffix in _INDEX_SUFFIXES:
            sets[collection, path.parent][path.suffix].append(doc)

    def missing(load, reason, row=1):
        gaps.append(dict(document_id=load.document_id, source_version_id=load.version_id,
                         sha256=load.digest, row=row, reason=reason))

    for (collection, directory), files in sets.items():
        indexes = [item for suffix, items in files.items() if suffix in _INDEX_SUFFIXES for item in items]
        manifests = files[".dat"]
        if not manifests:
            continue
        by_name = defaultdict(list)
        for item in indexes:
            by_name[_path(item.display_name).stem].append(item)
        for load in manifests:
            if selected_dat and load.document_id != selected_dat:
                continue
            choices = indexes if len(manifests) == len(indexes) == 1 else by_name[_path(load.display_name).stem]
            if len(choices) != 1:
                remaining -= load.size
                if remaining < 0:
                    missing(load, "family_review_budget_exceeded")
                    continue
                try:
                    with store.mutation_guard():
                        path = _original(store, load)
                        rows = unverified_family_rows(path, field_map=field_map)
                        _original(store, load)
                    for row in rows:
                        missing(load, "image_index_missing_or_ambiguous", row)
                except (ValueError, KeyError, OSError, RuntimeError):
                    missing(load, "family_original_unverified")
                continue
            index, = choices
            remaining -= load.size + index.size
            if remaining < 0:
                missing(load, "family_review_budget_exceeded")
                continue
            try:
                with store.mutation_guard():
                    primary, auxiliary = _original(store, load), _original(store, index)
                report = production_families(primary, auxiliary, index_format=_path(index.display_name).suffix,
                                             field_map=field_map)
                if report["dat_sha256"] != load.digest or report["index_sha256"] != index.digest:
                    raise ValueError("Unverified load file")
                for gap in report["gaps"]:
                    missing(load if gap["format"] == "dat" else index, gap["reason"], gap["row"])
                resolved = []
                for family in report["families"]:
                    targets = [_bind(member, directory, paths[collection]) for member in family["members"]]
                    if any(doc is None for doc in targets):
                        missing(load, "unresolved_family_member", family["rows"][0])
                        continue
                    if len({doc.document_id for doc in targets}) != len(targets):
                        missing(load, "duplicate_family_member", family["rows"][0])
                        continue
                    for member, doc in zip(family["members"], targets, strict=True):
                        member.update(document_id=doc.document_id, source_version_id=doc.version_id, sha256=doc.digest)
                    family.update(dat_document_id=load.document_id, dat_source_version_id=load.version_id,
                                  index_document_id=index.document_id, index_source_version_id=index.version_id)
                    resolved.append((family, targets))
                with store.mutation_guard():
                    _original(store, load)
                    _original(store, index)
                    for family, targets in resolved:
                        for doc in targets:
                            _original(store, doc)
                families.extend(group for group, _ in resolved)
            except (ValueError, KeyError, OSError, RuntimeError):
                missing(load, "family_original_unverified")
    owners = defaultdict(set)
    for i, group in enumerate(families):
        for member in group["members"]:
            owners[member["document_id"]].add(i)
    conflicts = {i for occurrences in owners.values() if len(occurrences) > 1 for i in occurrences}
    for i in sorted(conflicts):
        group = families[i]
        gaps.append(dict(document_id=group["dat_document_id"], source_version_id=group["dat_source_version_id"],
                         sha256=group["dat_sha256"], row=group["rows"][0], reason="conflicting_family_membership"))
    return [group for i, group in enumerate(families) if i not in conflicts], gaps
