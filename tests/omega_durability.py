"""Runtime observations and recovery of one private synthetic workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

from fastapi.testclient import TestClient
import pytest

from case_intelligence.exact_index import ExactIndex, INDEX_FILENAME
from case_intelligence.exact_sources import read_source
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.identity import PREVIEW_IDENTITIES, SESSION_COOKIE
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.matter_authority import authorize_matter, require_scope
from case_intelligence.portable_proof import verify_zip
from case_intelligence.portable_restore import restore_matter
from case_intelligence.review_sweep import ReviewSweep
from case_intelligence.sqlite_store import read_rows
from case_intelligence.store.matters import INCOMPLETE_PORTABLE_IMPORT
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.trial_dossier import agenda_for
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.omega_faults import emit, FAULTS, Injection, SEAMS
from tests.omega_live import CleanScanner, LiveMatter, MARKER, PHRASE, isolated, login, open_bench, record_bytes


@contextmanager
def runtime(root, web):
    with isolated():
        if not web:
            with closing(open_bench(root)) as bench:
                yield bench, login(bench), None
            return
        app = create_workbench_app(
            root, generator=UnavailableGenerator(), learned_retrieval=False, auth_mode="preview",
            secure_cookie=False, storage_policy=StoragePolicy(reserve_bytes=0), malware_scanner=CleanScanner(),
        )
        with TestClient(app, raise_server_exceptions=False) as client:
            yield app.state.workbench, app.state.identity, client


def inject(directory, seam, fault):
    """Only called by the isolated worker. Existing directories cannot be targeted."""
    if not __debug__ or seam not in SEAMS or fault not in FAULTS:
        raise ValueError("A named boundary and fault are required")
    directory.mkdir(mode=0o700)
    root = directory / "runtime"
    with runtime(root, seam == "binder") as (bench, identity, client):
        with closing(LiveMatter(root, live=(bench, identity))) as case:
            first = case.upload(1, 18)
            case.ws.add_member(case.key, case.guest, case.owner)
            permit = authorize_matter(case.peer, case.key, case.guest)
            assert case.search(actor=case.guest).total == 1
            case.ws.revoke_member(case.key, case.guest, case.owner)
            with pytest.raises(PermissionError):
                require_scope(permit, case.peer, case.key, case.guest)
            if seam not in {"admission", "index"}:
                case.upload(2, 29)
                assert case.search().total == 2
            emit("prepared", key=case.key, slug=case.matter.slug, sibling=case.other.matter_id,
                 first=first.document_id, version=first.version_id, note=case.note.item_id,
                 committed=sorted((d.document_id, d.version_id, d.digest) for d in case.store.documents.values()))
            Injection(case, seam, fault).run(client)


def integrity(root):
    """Inspect every DB in this workspace, including isolated registry and FTS files."""
    found = []
    for path in sorted(root.rglob("*")):
        assert not path.is_symlink()
        if not path.is_file():
            continue
        with path.open("rb") as fp:
            if fp.read(16) != b"SQLite format 3\0":
                continue
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)) as connection:
            assert read_rows(connection, "PRAGMA integrity_check") == [("ok",)]
            assert not read_rows(connection, "PRAGMA foreign_key_check")
        found.append(str(path.relative_to(root)))
    assert "workbench.sqlite" in found
    return found


def _resume(bench, key, owner, first):
    sweep = bench.review_sweep = ReviewSweep(bench)
    basis, _, jobs = agenda_for(WorkbenchToolBackend(bench, owner), key)
    before = sweep.status(key, owner, basis)
    if first:
        assert before["generation"] == 1 and before["state"] in {"interrupted", "failed"}
        assert len(before["proposals"]) == 1
        sweep.submit(key, owner, "resume", 1, 10)
        sweep.pool.submit(bool).result(timeout=30)
    after = sweep.status(key, owner, basis)
    assert after["state"] == "complete" and after["generation"] == 2
    assert after["proposals"][:1] == before["proposals"][:1]
    assert len(set(item["step"] for item in after["proposals"])) == len(after["proposals"]) == len(jobs)
    assert after["proposals"][1]["proposal"]["tool"] == "compare_productions"
    assert not sweep.running
    return after


def _confirmed_purge(bench, identity, key, owner, slug, purge, first):
    ws = bench.workspace
    if first:
        failed = ws.matter_lifecycle(key)
        assert failed.state == "purge_failed" and failed.purge_id == purge
        current = ws.case_lifecycle.current_exit(key)
        assert current.state == "confirmed" and current.purge_id == purge
        with pytest.raises(PermissionError):
            authorize_matter(ws, key, owner)
        with pytest.raises(WorkspaceProblem):
            ws.case_lifecycle.validate_purge(key, purge)
        # Restart only makes the operation retryable. Require a fresh session and nonce.
        eligible = datetime.fromisoformat(current.eligible_after.replace("Z", "+00:00"))
        ws._clock = lambda: eligible
        signed, cookie = identity.login_preview(PREVIEW_IDENTITIES[0].subject)
        assert identity.resolve(cookie, read_only=True).principal_id == owner
        details = dict(session_id=signed.session.session_id, mode="delete_without_export")
        nonce = ws.case_lifecycle.issue_confirmation(slug, owner, **details)
        matter, ticket = bench.begin_matter_purge(slug, owner, "Creekstone review",
            token=nonce.token, no_backup_acknowledged=True, **details)
        assert ticket.purge_id == purge
        assert bench.execute_matter_purge(matter, ticket).state == "deleted"
    assert ws.matter_lifecycle(key).state == "deleted" and ws.case_lifecycle.current_exit(key) is None
    with ws._lock:
        history, = ws._rows("SELECT state,purge_id FROM workbench_case_exit WHERE matter_id=?", (key,))
        assert tuple(history) == ("deleted", purge)
    assert not (bench.storage.matters / key).exists() and not (bench.storage.purging / purge).exists()
    assert not ws.members(key) and not ws.recover_interrupted_matter_purges()
    with pytest.raises(PermissionError):
        authorize_matter(ws, key, owner)
    with pytest.raises(KeyError):
        ws.source_catalog_for_export(key, owner)
    return "deleted"


def _verify_index(bench, matter, actor, store):
    key = matter.matter_id
    ws = bench.workspace
    scope = authorize_matter(ws, key, actor)

    def current():
        return require_scope(scope, ws, key, actor).matter_id == key

    page = bench.exact_search(matter, MARKER, authorize=current)
    assert page.total == page.eligible == page.population == len(store.documents)
    assert not page.gaps and {item.document_id for item in page.items} == set(store.documents)
    with closing(ExactIndex(store.root / INDEX_FILENAME)) as index:
        bindings = index.bindings(key)
        assert set(bindings) == set(store.documents)
        for doc in store.documents.values():
            assert bindings[doc.document_id][:2] == (doc.version_id, doc.digest)
        metrics = index.audit(key, resolve=lambda k: read_source(store.get(k))[0])
        assert metrics == dict(documents=page.total, searchable=page.total, units=page.total, orphans=0, corrupt=0)
        return bindings


def _copies(directory, bench, owner, guest, key, fault, first):
    ws = bench.workspace
    before = [m for m in ws.list_matters(owner) if m.matter_id != key]
    incomplete = [m for m in before if m.display_name == INCOMPLETE_PORTABLE_IMPORT]
    assert len(incomplete) == int(fault != "truncated")
    assert len(before) == len(incomplete) + int(not first)
    expected = sorted(sha256(record_bytes(seq, value)).hexdigest() for seq, value in ((1, 18), (2, 29)))
    if first:
        with (directory / "handoff").open("rb") as stream:
            candidate = restore_matter(bench, owner, stream, PHRASE)
        assert candidate.matter_id not in {m.matter_id for m in before} | {key}
    copies = {}
    for matter in ws.list_matters(owner):
        if matter.matter_id == key:
            continue
        with pytest.raises(PermissionError):
            authorize_matter(ws, matter.matter_id, guest)
        assert not ws.model_grants(matter.matter_id)
        store = bench.source_store(matter)
        rows = sorted((doc.document_id, doc.version_id,
                       sha256(store.source_path(doc.document_id, verify_digest=True).read_bytes()).hexdigest())
                      for doc in store.documents.values())
        if matter.display_name == INCOMPLETE_PORTABLE_IMPORT:
            assert len(rows) == (2 if fault == "SQLITE_BUSY" else 1)
            assert all(row[-1] in expected for row in rows)
        else:
            assert matter.display_name == "Restored matter"
            assert sorted(row[-1] for row in rows) == expected
        copies[matter.matter_id] = [matter.display_name, rows]
    assert len(copies) == len(incomplete) + 1
    return copies


def _binder(client, slug, cookie, inventory):
    client.cookies.set(SESSION_COOKIE, cookie)
    response = client.get(f"/matters/{slug}/courtroom-binder")
    assert response.status_code == 200
    proof = verify_zip(response.content, expected_root=response.headers["X-Exculpata-Root-SHA256"])
    records = sorted((r["id"], r["sha256"]) for r in proof["records"] if r["kind"] == "original")
    assert records == sorted((k, digest) for k, _, digest in inventory)
    return records


def recover(directory, events, *, first):
    prepared, point = events["prepared"], events["injected"]
    key, seam, fault = prepared["key"], point["seam"], point["fault"]
    root = directory / "runtime"
    result = {}
    with runtime(root, seam == "binder") as (bench, identity, client):
        ws = bench.workspace
        owner_session, cookie = identity.login_preview(PREVIEW_IDENTITIES[0].subject)
        owner = owner_session.principal_id
        guest = identity.login_preview(PREVIEW_IDENTITIES[1].subject)[0].principal_id
        with pytest.raises(PermissionError):
            authorize_matter(ws, key, guest)
        sibling = prepared["sibling"]
        assert ws.get_matter_by_id(sibling, guest).matter_id == sibling
        with pytest.raises(PermissionError):
            authorize_matter(ws, sibling, owner)
        if seam == "purge":
            result["purge"] = _confirmed_purge(bench, identity, key, owner, prepared["slug"],
                                               events["confirmed"]["purge"], first)
        else:
            matter = ws.get_matter_by_id(key, owner)
            store = bench.source_store(matter)
            inventory = sorted((doc.document_id, doc.version_id,
                                sha256(store.source_path(doc.document_id, verify_digest=True).read_bytes()).hexdigest())
                               for doc in store.documents.values())
            assert all(tuple(row) in inventory for row in prepared["committed"])
            assert store.get(prepared["first"]).version_id == prepared["version"]
            expected = [sha256(record_bytes(1, 18)).hexdigest()]
            if (seam, fault) != ("admission", "truncated"):
                expected.append(sha256(record_bytes(2, 29)).hexdigest())
            assert sorted(row[-1] for row in inventory) == sorted(expected)
            assert not list(store.staging.iterdir()) and not list(store.incoming.iterdir())
            assert {p.name for p in store.files.iterdir()} == {d.stored_name for d in store.documents.values()}
            assert {(d.document_id, d.version_id) for d in ws.source_catalog_for_export(key, owner)} == {
                (k, v) for k, v, _ in inventory}
            note = ws.notebook_item(key, owner, prepared["note"])
            assert note.body == "Original human note" and note.status == "needs_review"
            result["originals"] = inventory
            result["note"] = [note.item_id, note.updated_at]
            result["bindings"] = _verify_index(bench, matter, owner, store)
            if seam == "sweep":
                result["sweep"] = _resume(bench, key, owner, first)
            elif seam == "binder":
                result["binder"] = _binder(client, matter.slug, cookie, inventory)
            elif seam == "restore":
                result["copies"] = _copies(directory, bench, owner, guest, key, fault, first)
        assert not ws.connection.in_transaction and not bench._response_leases
        assert not bench._preservation_reservations and not bench._active_matter_response_count(key)
        assert not bench._active_clip_export_count(key)
        def available(lock):
            if not lock.acquire(blocking=False):
                return False
            lock.release()
            return True

        with ThreadPoolExecutor(1) as competitor:
            for lock in [ws._lock, *bench._matter_source_locks.values()]:
                assert competitor.submit(available, lock).result(timeout=5)
    result["databases"] = integrity(root)
    return sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


if __name__ == "__main__":
    inject(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
