"""Replay a DAT receipt, including non-searchable image indexes, from authorized bytes."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from .production_links import family_links
from .production_summary import _resolve_dat_rows, parse_dat_load_file, verified_images
from .proof_extraction import _verified_copy
from .proof_serialization import canonical


def volume_keys(documents, collections, load):
    """Record only membership in the selected volume. Collection identity stays private."""
    return sorted(doc.document_id for doc in documents if doc.origin == "upload"
                  and collections.get(doc.document_id) == collections.get(load))


def required_originals(binding, inventory):
    scope = set(binding["volume"])
    required = {binding["document_id"]}
    for item in inventory:
        if item["document_id"] in scope and item["relative_path"].casefold().endswith((".opt", ".lfp", ".dii")):
            required.add(item["document_id"])
    required.update(m["document_id"] for group in binding["families"] for m in group["members"])
    if (not required <= scope or sorted(scope) != binding["volume"]
            or not scope <= {item["document_id"] for item in inventory}):
        raise ValueError("Invalid production scope.")
    return required


def check_active_volume(workspace, matter_id, store, inventory, binding):
    collections = {r.document_id: r.collection_id for r in workspace.source_organizations(matter_id)}
    items = [store.get(r["document_id"]) for r in inventory]
    if binding["volume"] != volume_keys(items, collections, binding["document_id"]):
        raise ValueError("The linked production changed.")


class _VerifiedFiles:
    """A read-only view of immutable copies. Never use a path named inside discovery."""
    def __init__(self, documents, paths):
        self.paths = paths
        self.get = documents.__getitem__

    @staticmethod
    def mutation_guard():
        return nullcontext()

    def source_path(self, key, *, verify_digest):
        if not verify_digest:
            raise ValueError("Digest verification required.")
        return self.paths[key]


def replay_production(binding, inventory, originals):
    """The caller has authenticated the volume and verified all original digests."""
    if set(binding) != {"document_id", "volume", "families", "gaps"}:
        raise ValueError("Unexpected production fields.")
    by_id = {r["document_id"]: r for r in inventory}
    key = binding["document_id"]
    if not by_id[key]["relative_path"].casefold().endswith(".dat"):
        raise ValueError("DAT original required.")
    required = required_originals(binding, inventory)
    if not required <= originals.keys():
        raise ValueError("Missing production original.")
    with ExitStack() as stack:
        documents, paths = {}, {}
        for item in binding["volume"]:
            row = by_id[item]
            name = row["relative_path"]
            size = 0
            if item in required:
                # Only metadata is parsed. Native files can exceed the table budget.
                original = originals[item]
                size = len(original) if isinstance(original, bytes) else original.stat().st_size
                suffix = PurePosixPath(name.replace("\\", "/")).suffix.casefold()
                if suffix in (".dat", ".opt", ".lfp", ".dii"):
                    paths[item] = stack.enter_context(_verified_copy(row, original))
                else:
                    paths[item] = original
            documents[item] = SimpleNamespace(document_id=item, state=row["status"], origin="upload", size=size,
                display_name=row["source_name"], version_id=row["source_version_id"], relative_path=name,
                media_type=row["media_type"], digest=row["original_sha256"])
        links, gaps = family_links(_VerifiedFiles(documents, paths), documents.values(), selected_dat=key)
        if canonical([links, gaps]) != canonical([binding["families"], binding["gaps"]]):
            raise ValueError("Family rows or gaps differ from the original.")
        images = verified_images(links, key)
        rows = parse_dat_load_file(Path(paths[key]), images=images)
        return _resolve_dat_rows(tuple(documents.values()), rows, documents[key])
