"""Active-owner handoff. Re-admit originals and regenerate local references on a new matter.

Closure consent, preservation delivery and purge authority remain separate. Never
execute software, SQL, jobs, identity or access configuration from a package.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from hashlib import file_digest
from dataclasses import replace
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory, TemporaryFile
from typing import BinaryIO
import uuid
import zipfile

from . import matter_archive as archive
from .managed_storage import archive_stage_reservation
from .matter_archive_projection import reference
from .matter_archive_schema import ACTOR_COLUMNS, coverage_manifest, exported_columns
from .matter_archive_verifier import _jsonl, _preflight_zip, verify_matter_archive
from .matter_authority import authorize_matter, matter_unit_of_work
from .upload_contracts import CHUNK_BYTES, UploadProblem, is_media_type
from .pilot_uploads import PilotStore
from .portable_matter import MAX_PACKAGE_BYTES, open_matter_into, package_size, seal_matter_into, snapshot_size
from .portable_proof import MANIFEST_MEMBER, merkle_evidence, verify_disclosure
from .source_roles import SOURCE_ROLE_LABELS, SourceRoleService
from .store.matters import INCOMPLETE_PORTABLE_IMPORT
from .store_records import WorkspaceProblem

_SCHEMA = "exculpata-active-handoff-v1"
_SOURCES_MEMBER = Path("sources").with_suffix(".jsonl").name
_SNAPSHOT = Path("snapshot").with_suffix(".zip")


class _ReservedStream:
    """Keep the export disk reservation held until the sealed stream is closed."""

    def __init__(self, stream, reservation: ExitStack):
        self._stream = stream
        self._reservation = reservation

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._stream.seek(offset, whence)

    def tell(self) -> int:
        return self._stream.tell()

    def seekable(self) -> bool:
        return self._stream.seekable()

    @property
    def closed(self) -> bool:
        return self._stream.closed

    def close(self) -> None:
        try:
            self._stream.close()
        finally:
            self._reservation.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _principal(ws, actor_id):
    try:
        actor = ws.get_principal(actor_id)
    except KeyError:
        raise PermissionError("Account unavailable.") from None
    if not actor.active or not ws.principal_enabled(
        actor.provider, actor.provider_subject
    ):
        raise PermissionError("Account unavailable.")


def require_handoff_owner(ws, matter_id, actor_id):
    _principal(ws, actor_id)
    try:
        matter = ws.get_matter_by_id(matter_id, actor_id)
        member = ws.membership(matter_id, actor_id)
    except KeyError:
        raise PermissionError("Active owner access required.") from None
    if matter.owner_id != actor_id or member.role != "owner":
        raise PermissionError("Active owner access required.")
    return matter


def _audit(ws, matter_id, actor_id, action, outcome):
    ws.append_audit_event(
        actor_principal_id=actor_id,
        matter_id=matter_id,
        request_id=uuid.uuid4().hex,
        session_id=None,
        action=action,
        outcome=outcome,
        object_type="matter",
        object_id=matter_id,
    )


def _records(sources, snapshot):
    return sorted(
        [
            dict(kind="private", id="preserved-content", sha256=snapshot),
            *(
                dict(
                    kind="original",
                    id=s["document_id"],
                    sha256=s["digest"],
                    version=s["version_id"],
                    path="originals/" + s["document_id"],
                    media_type=s["media_type"],
                )
                for s in sources
            ),
        ],
        key=lambda row: row["id"],
    )


def _verify(path, limit):
    if path.stat().st_size > limit:
        raise ValueError("Portable snapshot exceeds the destination budget.")
    # The preservation reader can decode compressed ZIPs. Handoffs only
    # contain stored members. Reject other encodings before any member read.
    _preflight_zip(path)
    with zipfile.ZipFile(path) as bundle:
        if any(
            entry.compress_type != zipfile.ZIP_STORED
            or entry.compress_size != entry.file_size
            or entry.orig_filename != entry.filename
            for entry in bundle.infolist()
        ):
            raise ValueError("Unexpected package encoding.")
    manifest = verify_matter_archive(path, maximum_bytes=limit)
    if (
        manifest.get("purpose") != _SCHEMA
        or manifest["coverage"] != coverage_manifest()
        or manifest["source_coverage"] != archive.source_coverage_manifest()
        or manifest["payload_coverage"] != archive.payload_coverage_manifest()
        or not re.fullmatch(r"ci-matter-[0-9a-f]{32}", manifest["matter_id"])
        or manifest["table_rows"]["workbench_matter"] != 1
    ):
        raise ValueError("Unsupported portable snapshot schema.")
    with zipfile.ZipFile(path) as bundle:
        sources = list(_jsonl(bundle, _SOURCES_MEMBER))
        proof = manifest["proof"]
        if proof["records"] != _records(sources, manifest["snapshot_digest"]) or not verify_disclosure(
            proof, bundle, expected_root=proof["root_sha256"]
        ):
            raise ValueError("Portable evidence commitment failed.")
        for source in sources:
            name = source["display_name"]
            relative, filename, _, _ = PilotStore.validate_relative_upload_path(
                source["relative_path"] or name
            )
            if (
                name not in (filename, relative)
                or relative != (source["relative_path"] or name)
                or type(source["size"]) is not int
                or source["size"] <= 0
            ):
                raise ValueError("Invalid portable source occurrence.")
        for table in manifest["table_rows"]:
            fields = set(exported_columns(table))
            attribution = fields & ACTOR_COLUMNS
            for row in _jsonl(bundle, f"records/{table}.jsonl"):
                if (
                    not isinstance(row, dict)
                    or set(row) != fields
                    or row.get("matter_id", manifest["matter_id"])
                    != manifest["matter_id"]
                    or any(row[k] not in (None, "") and not re.fullmatch(
                        r"actor-[0-9a-f]{24}", row[k]
                    ) for k in attribution)
                ):
                    raise ValueError("Unexpected record identity or columns.")
    return manifest, sources


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


@contextmanager
def _verified_snapshot(path, limit, expected=None):
    """Pin the exact private file across structural inspection and content use."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        start = os.fstat(fd)
        if not stat.S_ISREG(start.st_mode) or start.st_nlink != 1 or not 0 < start.st_size <= limit:
            raise ValueError("Invalid staged snapshot.")
        digest = file_digest(source, "sha256").hexdigest()
        if expected is not None and (digest != expected["sha256"] or start.st_size != expected["bytes"]):
            raise ValueError("Authenticated snapshot changed on disk.")
        manifest, sources = _verify(path, limit)
        if (_identity(start) != _identity(os.fstat(fd)) or
                _identity(start) != _identity(path.stat(follow_symlinks=False))):
            raise OSError("Snapshot changed during verification.")
        # This generated name is private to the operation. No later lookup
        # can redirect admission or sealing to a different archive.
        path.unlink()
        if os.fstat(fd).st_nlink:
            raise OSError("Snapshot links changed during verification.")
        source.seek(0)
        yield source, manifest, sources, digest, start.st_size


def _reserve(bench, amount):
    return archive_stage_reservation(
        uuid.uuid4().hex, amount, lock=bench._storage_reservation_lock,
        reservations=bench._preservation_reservations, ensure_capacity=bench.storage.ensure_capacity,
        pending=bench.workspace.pending_upload_bytes, reserved=bench._playback_reserved_bytes)


def export_matter(bench, matter_id: str, actor_id: str, passphrase: str, streaming=False) -> bytes | BinaryIO:
    """Capture projected content under the source guard, without initiating an exit."""
    ws = bench.workspace
    matter = require_handoff_owner(ws, matter_id, actor_id)
    store = bench.source_store(matter)
    limit = min(MAX_PACKAGE_BYTES, bench.storage_policy.matter_quota_bytes)
    with archive._temporary(bench, matter_id) as root:
        path = root / _SNAPSHOT
        with store.mutation_guard():
            require_handoff_owner(ws, matter_id, actor_id)
            if sum(d.size for d in store.documents.values()) > limit:
                raise ValueError("Originals exceed the portable snapshot budget.")
            entries, counts, snapshot = archive._build(
                bench, matter, store, root, archive_path=path
            )
            with zipfile.ZipFile(path, "a", compression=zipfile.ZIP_STORED) as bundle:
                proof = merkle_evidence(
                    _records(_jsonl(bundle, _SOURCES_MEMBER), snapshot)
                )
                manifest = dict(
                    format=archive.FORMAT,
                    purpose=_SCHEMA,
                    matter_id=matter_id,
                    snapshot_digest=snapshot,
                    entries=entries,
                    table_rows=counts,
                    coverage=coverage_manifest(),
                    source_coverage=archive.source_coverage_manifest(),
                    payload_coverage=archive.payload_coverage_manifest(),
                    proof=proof,
                )
                encoded = archive._json(manifest)
                if len(encoded) > archive.MAX_MANIFEST_BYTES:
                    raise ValueError(
                        "Portable snapshot metadata exceeds the manifest budget."
                    )
                archive._budget(bench, root).check(len(encoded))
                bundle.writestr(MANIFEST_MEMBER, encoded)
        os.chmod(path, 0o600)
        sealed = TemporaryFile(dir=root)
        reservation = ExitStack()
        try:
            with _verified_snapshot(path, limit) as (source, _, _, digest, size):
                total = package_size(size)
                reservation.enter_context(_reserve(bench, total))
                receipt = seal_matter_into(source, passphrase, sealed)
                if receipt["bytes"] != size or receipt["sha256"] != digest or sealed.tell() != total:
                    raise OSError("Snapshot changed during encryption.")
            sealed.seek(0)
            shutil.rmtree(root)
            with ws._lock:
                require_handoff_owner(ws, matter_id, actor_id)
                _audit(ws, matter_id, actor_id, "matter.portable_export", "success")
            # Small Python callers can still consume a byte string. HTTP always streams
            # while holding the disk reservation until the response closes.
            if streaming or total > 1024**2:
                return _ReservedStream(sealed, reservation.pop_all())
            with _ReservedStream(sealed, reservation.pop_all()) as handle:
                return handle.read(total)
        except BaseException:
            sealed.close()
            reservation.close()
            raise


def _rows(bundle, table):
    return _jsonl(bundle, f"records/workbench_{table}.jsonl")


def _group(bundle, table, column):
    grouped = defaultdict(list)
    for row in _rows(bundle, table):
        grouped[row[column]].append(row)
    return grouped


def _collections(ws, bundle, sources):
    """Keep the intake order from the producing workspace, never its capabilities."""
    known = {row["document_id"] for row in sources}
    collections = {}
    for row in _rows(bundle, "source_collection"):
        old = row["collection_id"]
        stamp = row["created_at"]
        when = datetime.fromisoformat(stamp)
        if old in collections or not old or ws._timestamp(when) != stamp:
            raise ValueError("Ambiguous original collection or intake date.")
        name = ws._safe_text(row["name"], label="Collection name", maximum=160)
        collections[old] = (stamp, name, [])
    seen = set()
    for row in _rows(bundle, "source_organization"):
        old, group = row["document_id"], row["collection_id"]
        if old in seen or old not in known or (group and group not in collections):
            raise ValueError("Ambiguous original collection membership.")
        seen.add(old)
        if group:
            collections[group][2].append(old)
    ordered = defaultdict(list)
    for old in sorted(collections):
        stamp, name, members = collections[old]
        ordered[stamp].append((name, members))
    return ordered


def _register_collections(ws, key, actor, groups, reissued):
    scope = authorize_matter(ws, key, actor)
    expected = {}
    for stamp, batches in sorted(groups.items()):
        # Preserve the dossier's exact (time, ID) ordering, including ties
        # and their ambiguity warnings. When intake times coincide, pair
        # the sorted fresh IDs with the original collections in ID order.
        tied = len(batches) > 1
        fresh = []
        for name, _ in batches:
            title = "Pending import " + uuid.uuid4().hex if tied else name
            with matter_unit_of_work(scope, ws, key, actor):
                require_handoff_owner(ws, key, actor)
                collection = ws._create_source_collection_locked(key, title, "migrated", actor, stamp)
                fresh.append(collection.collection_id)
        for group, (name, members) in zip(sorted(fresh), batches, strict=True):
            if tied:
                ws.rename_source_collection(key, group, name, actor)
            if members:
                links = [
                    (reissued[k].document_id, reissued[k].relative_path)
                    for k in members
                ]
                ws.register_source_organizations(key, group, links, actor)
                expected.update((doc_id, group) for doc_id, _ in links)
    actual = {o.document_id: o.collection_id for o in ws.source_organizations(key)}
    if any(actual.get(k) != group for k, group in expected.items()):
        raise ValueError("Original collection assignment changed during import.")


def _readmit(store, stream, row):
    """Use intake occurrence IDs so two deliveries may use the exact same path."""
    path, name, _, _ = PilotStore.validate_relative_upload_path(
        row["relative_path"] or row["display_name"]
    )
    item_id = "upload-item-" + uuid.uuid4().hex
    offset = 0
    try:
        while chunk := stream.read(CHUNK_BYTES):
            offset = store.append_resumable_chunk(
                item_id, offset=offset, expected_size=row["size"], chunk=chunk
            )
        document = store.finalize_resumable_upload(
            item_id,
            display_name=name,
            relative_path=path,
            content_type=row["media_type"],
            expected_size=row["size"],
        )
    finally:
        store.discard_resumable_upload(item_id)
    if document.digest != row["digest"] or document.size != row["size"]:
        raise ValueError("Original changed on admission.")
    store.source_path(document.document_id, verify_digest=True)
    if not is_media_type(document.media_type):
        try:
            store.process(document.document_id)
        except UploadProblem:
            if document.state != "failed":
                raise
    return document


def _admit(bench, matter, actor_id, bundle, sources, groups):
    key, ws = matter.matter_id, bench.workspace
    store = bench.source_store(matter)
    roles = SourceRoleService(ws)
    reissued = {}
    with store.mutation_guard():
        for row in sources:
            require_handoff_owner(ws, key, actor_id)
            old = row["document_id"]
            with bundle.open(f"originals/{old}") as stream:
                reissued[old] = _readmit(store, stream, row)
        if len(store.documents) != len(sources):
            raise ValueError("Original occurrence count changed on admission.")
        _register_collections(ws, key, actor_id, groups, reissued)
        bench._ensure_source_organizations(matter, store)
        for row in _rows(bundle, "source_organization"):
            document = reissued.get(row["document_id"])
            if document and row["source_role"] != "unclassified":
                roles.update(
                    key,
                    actor_id,
                    store.action_token(document),
                    expected_revision=0,
                    source_role=row["source_role"],
                    request_id=uuid.uuid4().hex,
                )
    for document in reissued.values():
        require_handoff_owner(ws, key, actor_id)
        bench.index_document(matter, document.document_id)
    return reissued


def _matches(bench, matter, sources, reissued, bundle):
    # Old support tokens are deliberately non-capabilities. Rebind only the
    # exact same unit and digest of an independently readmitted original.
    tables = (
        "entity_mention",
        "assertion_account",
        "notebook_reference",
        "report_citation",
    )
    needed = {r["document_id"] for t in tables for r in _rows(bundle, t)}
    (old_matter,) = _rows(bundle, "matter")
    old_id = old_matter["matter_id"]
    index = {}
    tokens = {}
    for row in sources:
        old = row["document_id"]
        doc = reissued[old]
        if old not in needed or doc.state != "ready":
            continue
        for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
            ref = bench._discovery_reference(matter, doc, unit, ordinal)
            candidate = bench._candidate(matter, doc, unit, ordinal)
            if candidate.evidence_kind == "document":
                old_source = replace(
                    candidate,
                    matter_id=old_id,
                    document_id=old,
                    source_version_id=row["version_id"],
                )
                token = reference(old_id, bench._legacy_support_token(old_source))
                tokens[old, row["version_id"], token, ref["location"]] = ref
            index[
                old,
                row["version_id"],
                ref["chunk_id"],
                ref["excerpt_digest"],
                ref["location"],
            ] = ref

    def resolve(row):
        if "kind" in row:
            if row["kind"] != "source":
                return None
            token = (
                row["document_id"],
                row["source_version_id"],
                row["support_token"],
                row["location"],
            )
            return tokens.get(token)
        key = tuple(
            row[k]
            for k in (
                "document_id",
                "source_version_id",
                "chunk_id",
                "excerpt_digest",
                "location",
            )
        )
        return index.get(key)

    return resolve


def _entities(bench, matter, actor, bundle, resolve, gaps):
    service = bench.entity_service(matter)
    mentions = _group(bundle, "entity_mention", "entity_id")
    entities = {}
    for entry in _rows(bundle, "entity"):
        original = entry["entity_id"]
        if entry["status"] in ("dismissed", "suggested"):
            gaps["Historical dismissed and suggested entities"] += 1
            continue
        entity = service.create(
            matter.matter_id,
            actor,
            display_name=entry["display_name"],
            entity_type=entry["entity_type"],
            aliases="\n".join(entry["aliases_json"]),
            status="needs_review",
        )
        for link in mentions[original]:
            ref = resolve(link)
            if not ref or link["review_status"] == "dismissed":
                gaps["Historical entity mentions"] += 1
                continue
            entity = service.attach(
                matter.matter_id,
                actor,
                entity["entity_id"],
                expected_revision=entity["revision"],
                support=ref["support_token"],
            )
        entities[original] = entity
    return entities


def _assertions(bench, matter, actor, bundle, resolve, entities, gaps):
    service = bench.assertion_service(matter)
    roles = _group(bundle, "assertion_role", "assertion_id")
    accounts = _group(bundle, "assertion_account", "assertion_id")
    for entry in _rows(bundle, "assertion"):
        key = entry["assertion_id"]
        linked = [(resolve(row), row) for row in accounts[key]]
        linked.sort(key=lambda pair: pair[1]["stance"] != "supporting")
        if (
            entry["status"] == "dismissed"
            or not roles[key]
            or not linked
            or any(row["entity_id"] not in entities for row in roles[key])
            or any(not ref for ref, _ in linked)
            or linked[0][1]["stance"] != "supporting"
        ):
            gaps["Historical assertions without complete current support"] += 1
            continue
        bindings = [
            dict(
                entity_id=entities[row["entity_id"]]["entity_id"],
                role=row["role"],
                expected_revision=entities[row["entity_id"]]["revision"],
            )
            for row in roles[key]
        ]
        first, link = linked[0]
        fields = {
            k: entry[k]
            for k in (
                "title",
                "statement",
                "record_type",
                "raw_date",
                "date_uncertainty",
                "sort_date",
            )
        }
        record = service.create(
            matter.matter_id,
            actor,
            support=first["support_token"],
            roles=bindings,
            attributed_to=link["attributed_to"],
            status="needs_review",
            **fields,
        )
        for ref, row in linked[1:]:
            record = service.attach(
                matter.matter_id,
                actor,
                record["assertion_id"],
                expected_revision=record["revision"],
                support=ref["support_token"],
                stance=row["stance"],
                attributed_to=row["attributed_to"],
            )


def _notes(bench, matter, actor, bundle, resolve, gaps):
    ws, key = bench.workspace, matter.matter_id
    references = _group(bundle, "notebook_reference", "item_id")
    for entry in _rows(bundle, "notebook_item"):
        links = [resolve(row) for row in references[entry["item_id"]]]
        if entry["status"] == "dismissed" or not all(links):
            gaps["Historical notes with dismissed or unavailable support"] += 1
            continue
        ws.create_notebook_item(
            key,
            actor,
            item_type=entry["item_type"],
            title=entry["title"],
            body=entry["body"],
            date_label=entry["date_label"],
            status="needs_review",
            references=links,
        )
    sections = _group(bundle, "report_section", "report_id")
    citations = _group(bundle, "report_citation", "section_id")
    for entry in _rows(bundle, "report"):
        parts = sorted(sections[entry["report_id"]], key=lambda s: s["ordinal"])
        linked = {
            s["section_id"]: [
                resolve(c)
                for c in sorted(citations[s["section_id"]], key=lambda c: c["ordinal"])
            ]
            for s in parts
        }
        if any(not all(refs) for refs in linked.values()):
            gaps["Historical reports without complete current support"] += 1
            continue
        draft = ws.create_report(
            key,
            actor,
            entry["title"],
            "Imported working draft. Check text and citations before use.",
        )
        for section in parts:
            ws.add_report_section(
                key,
                draft.report_id,
                actor,
                expected_status="draft",
                heading=section["heading"],
                body=section["body"],
                citations=linked[section["section_id"]],
            )
        gaps["Draft reports requiring citation review"] += 1


def _drafts(bench, matter, actor, bundle, reissued, gaps):
    from .trial_theory import import_trial_drafts
    from .workbench_assistant import WorkbenchToolBackend

    for row in _rows(bundle, "matter_purpose"):
        bench.workspace.update_matter_purpose(
            matter.matter_id,
            actor,
            expected_revision=0,
            objective=row["objective"],
            background=row["background"],
            request_id=uuid.uuid4().hex,
        )
    rows = list(_rows(bundle, "trial_review"))
    if rows:
        backend = WorkbenchToolBackend(bench, actor)
        count = import_trial_drafts(
            backend,
            matter.matter_id,
            rows,
            {old: doc.document_id for old, doc in reissued.items()},
        )
        gaps["Question wordings recovered as private drafts"] = count
        gaps["Historical trial edits in original package"] = len(rows)


def _restore(bench, actor, name, manifest, sources, bundle, check_session):
    ws = bench.workspace
    _principal(ws, actor)
    if sum(row["size"] for row in sources) > bench.storage_policy.upload_session_bytes:
        raise ValueError("Originals exceed the destination upload collection limit.")
    title = ws._safe_text(name, label="Matter name", maximum=140)
    if title.casefold() == INCOMPLETE_PORTABLE_IMPORT.casefold():
        raise ValueError("Choose a name distinct from the incomplete import label.")
    if any(
        row["source_role"] not in SOURCE_ROLE_LABELS
        for row in _rows(bundle, "source_organization")
    ):
        raise ValueError("Unsupported source designation.")
    groups = _collections(ws, bundle, sources)
    # A scanner failure, interruption or disk failure must leave an identified
    # incomplete copy. Never delete a case or grant exit consent as rollback.
    check_session()
    matter = bench.create_matter(
        INCOMPLETE_PORTABLE_IMPORT,
        "Imported working copy. Review its handoff record.",
        actor,
    )
    key = matter.matter_id
    lease = bench.begin_matter_response(matter)
    try:
        reissued = _admit(bench, matter, actor, bundle, sources, groups)
        check_session()
        resolve = _matches(bench, matter, sources, reissued, bundle)
        gaps = defaultdict(int)
        entities = _entities(bench, matter, actor, bundle, resolve, gaps)
        _assertions(bench, matter, actor, bundle, resolve, entities, gaps)
        _notes(bench, matter, actor, bundle, resolve, gaps)
        _drafts(bench, matter, actor, bundle, reissued, gaps)
        require_handoff_owner(ws, key, actor)
        if not bench.matter_storage_projection(matter)["ready"]:
            raise ValueError("Readmission exceeded the matter storage budget.")
        for doc in reissued.values():
            bench.source_store(matter).source_path(doc.document_id, verify_digest=True)
            if doc.state != "ready":
                gaps["Sources pending processing or manual review"] += 1
        text = [
            "Portable working copy. Imported items need independent review.",
            f"Originals verified and readmitted: {len(sources)}",
            f"Merkle root of encrypted snapshot contents: {manifest['proof']['root_sha256']}",
            f"Preservation content digest: {manifest['snapshot_digest']}",
            "Keep the package. It retains historical revisions, decisions, transcripts, "
            "prior answers and citations. They do not establish current approval or membership.",
            *(f"{label}: {count}" for label, count in sorted(gaps.items())),
        ]
        ws.create_notebook_item(
            key,
            actor,
            item_type="note",
            title="Portable handoff record",
            body="\n".join(text),
            status="needs_review",
            pinned=True,
        )
        check_session()
        return ws.rename_matter(
            matter.slug,
            actor,
            title,
            expected_name=matter.display_name,
            request_id=uuid.uuid4().hex,
            complete_portable_import=True,
        )
    except (
        KeyError,
        ValueError,
        RuntimeError,
        OSError,
        PermissionError,
        TypeError,
    ) as exc:
        _audit(ws, key, actor, "matter.portable_restore", "failure")
        raise WorkspaceProblem(
            "Import interrupted. Inspect the separate incomplete copy before retrying."
        ) from exc
    finally:
        bench.finish_matter_response(key, lease)


def restore_matter(
    bench, actor_id: str, package: bytes | BinaryIO, passphrase: str, *,
    name="Restored matter", check_session=lambda: None
):
    """Authenticate the complete snapshot before creating a new owner-only matter."""
    _principal(bench.workspace, actor_id)
    stream = io.BytesIO(package) if isinstance(package, bytes) else package
    encrypted_size = stream.seek(0, os.SEEK_END)
    size = snapshot_size(stream)
    limit = min(MAX_PACKAGE_BYTES, bench.storage_policy.matter_quota_bytes)
    if size > limit:
        raise ValueError("Snapshot exceeds the destination quota.")
    with (
        _reserve(bench, size + encrypted_size),
        TemporaryDirectory(dir=bench.storage.root) as root,
    ):
        path = Path(root) / _SNAPSHOT
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            receipt = open_matter_into(stream, passphrase, output, directory=root, maximum_bytes=encrypted_size,
                                       expected_bytes=size)
        try:
            with (_verified_snapshot(path, limit, receipt) as (source, manifest, sources, _, _),
                  zipfile.ZipFile(source) as bundle):
                return _restore(bench, actor_id, name, manifest, sources, bundle, check_session)
        except (
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            NotImplementedError,
            json.JSONDecodeError,
            RecursionError,
            zipfile.BadZipFile,
        ) as exc:
            raise ValueError("Invalid portable snapshot.") from exc
