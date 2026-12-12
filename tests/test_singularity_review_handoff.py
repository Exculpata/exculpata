"""Synthetic interrupted sweeps, competing handoffs and untrusted package regressions."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import sqlite3
import tempfile
from threading import Event
from uuid import uuid4
import zipfile

from fastapi.testclient import TestClient
import pytest

from case_intelligence import dossier_routes, portable_restore, review_sweep
from case_intelligence.identity import SESSION_COOKIE
from case_intelligence.matter_archive_verifier import snapshot_from_entries
from case_intelligence.portable_matter import open_matter, seal_matter
from case_intelligence.portable_proof import merkle_evidence
from case_intelligence.portable_restore import export_matter, restore_matter
from case_intelligence.store_records import WorkspaceProblem
from tests.test_matter_management import ADMIN, OTHER, OWNER, _app, _create_matter, _csrf, _headers
from tests.test_portable_restore import packet as packet
from tests.test_trial_review import linked as linked


def test_sweep_before_authorization_stays_resumable(linked, monkeypatch):
    _, backend, matter, _ = linked
    sweep = backend.bench.review_sweep
    queued = []
    monkeypatch.setattr(sweep.pool, "submit", lambda worker, run: queued.append(run))
    sweep.submit(matter.matter_id, backend.actor_id, "start", 0, 1)
    run, = queued

    def locked(*args):
        raise sqlite3.OperationalError("Synthetic busy workspace")

    monkeypatch.setattr(review_sweep, "authorize_matter", locked)
    sweep._run(run)
    assert sweep.status(run.mid, backend.actor_id, run.basis)["state"] == "interrupted"
    assert not sweep.running
    assert backend.bench._active_matter_response_count(run.mid) == 0
    assert all(sweep.slots.acquire(blocking=False) for _ in range(4))
    for _ in range(4):
        sweep.slots.release()


def test_failed_executor_admission_does_not_leave_phantom_worker(linked, monkeypatch):
    _, backend, matter, _ = linked
    sweep = backend.bench.review_sweep

    def stopped(*args):
        raise RuntimeError("Synthetic executor shutdown")

    monkeypatch.setattr(sweep.pool, "submit", stopped)
    with pytest.raises(RuntimeError, match="shutdown"):
        sweep.submit(matter.matter_id, backend.actor_id, "start", 0, 1)
    assert not sweep.running


def _sign_in(client, user):
    headers = _headers(user)
    assert client.get("/auth/login", headers=headers, follow_redirects=False).status_code == 303
    csrf = _csrf(client.get("/matters/new", headers=headers).text)
    slug = _create_matter(client, principal=user, csrf_token=csrf, name="Synthetic handoff")
    return slug, headers, {"csrf_token": csrf, "passphrase": uuid4().hex}


def test_slow_restore_allows_another_owner_but_limits_total_and_same_actor(tmp_path, monkeypatch):
    app = _app(tmp_path)
    url = "https://synthetic.example.test"
    with TestClient(app, base_url=url) as first, ThreadPoolExecutor(max_workers=2) as pool:
        second = TestClient(app, base_url=url)
        third = TestClient(app, base_url=url)
        users = [_sign_in(client, user) for client, user in ((first, OWNER), (second, OTHER), (third, ADMIN))]
        started, exporting, release = Event(), Event(), Event()

        def pause_restore(*args, **kwargs):
            started.set()
            assert release.wait(15)
            raise ValueError("Synthetic interrupted upload")

        def pause_export(*args, **kwargs):
            exporting.set()
            assert release.wait(15)
            return b"synthetic"

        def export(client, index):
            slug, headers, fields = users[index]
            return client.post(f"/matters/{slug}/portable", headers=headers, data=fields).status_code

        monkeypatch.setattr(dossier_routes, "restore_matter", pause_restore)
        monkeypatch.setattr(dossier_routes, "export_matter", pause_export)
        _, headers, fields = users[0]
        upload = pool.submit(first.post, "/matters/restore-package", headers=headers,
                             data=dict(fields, name="Synthetic"), files={"package": ("copy", b"x")})
        try:
            assert started.wait(10)
            assert export(first, 0) == 429
            download = pool.submit(export, second, 1)
            assert exporting.wait(5), "One actor blocked another owner's export"
            assert export(third, 2) == 429
        finally:
            release.set()
        assert upload.result().status_code == 400
        assert download.result() == 200
        assert export(first, 0) == export(third, 2) == 200


def test_restore_uses_bounded_reads_and_authenticates_before_parse(linked, monkeypatch):
    client, backend, _, _ = linked
    before = backend.bench.workspace.list_matters(backend.actor_id)
    secret = uuid4().hex
    encrypted = seal_matter(b"s" * (3 * 1024**2), secret)
    reads = []
    read = tempfile.SpooledTemporaryFile.read

    def observed(file, size=-1):
        reads.append(size)
        return read(file, size)

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "read", observed)
    monkeypatch.setattr(portable_restore, "_verify", lambda *_: pytest.fail("Unauthenticated archive read"))
    response = client.post("/matters/restore-package", data={"name": "Synthetic", "passphrase": secret},
                           files={"package": ("copy", encrypted[:-1] + bytes([encrypted[-1] ^ 1]))})
    assert response.status_code == 400
    assert reads and all(0 < size <= 1024**2 for size in reads)
    assert backend.bench.workspace.list_matters(backend.actor_id) == before
    assert not backend.bench._preservation_reservations


def test_portable_export_lease_lasts_through_outer_send(linked, monkeypatch):
    client, backend, matter, _ = linked
    monkeypatch.setattr(dossier_routes, "export_matter", lambda *args: b"synthetic")
    bench = backend.bench
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"passphrase=synthetic", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body":
            await asyncio.sleep(.02)
            sent.append((message.get("body"), bench._active_matter_response_count(matter.matter_id)))

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "method": "POST", "path": f"/matters/{matter.slug}/portable",
             "client": ("127.0.0.1", 41000), "query_string": b"", "scheme": "http",
             "headers": [(b"content-type", b"application/x-www-form-urlencoded")]}
    asyncio.run(client.app(scope, receive, send))
    assert sent[0][0] == b"synthetic" and all(count == 1 for _, count in sent)
    assert bench._active_matter_response_count(matter.matter_id) == 0


def test_revoked_session_cannot_create_copy_after_verification(tmp_path, monkeypatch):
    app = _app(tmp_path)
    bench = app.state.workbench
    with TestClient(app, base_url="https://synthetic.example.test") as client:
        _, headers, fields = _sign_in(client, OWNER)
        context = app.state.identity.resolve(client.cookies[SESSION_COOKIE])
        actor = context.principal_id
        before = bench.workspace.list_matters(actor)
        payload = export_matter(bench, before[0].matter_id, actor, fields["passphrase"])
        verify = portable_restore._verify

        def revoke(*args):
            result = verify(*args)
            app.state.identity.logout(context)
            return result

        monkeypatch.setattr(portable_restore, "_verify", revoke)
        response = client.post("/matters/restore-package", headers=headers, data=dict(fields, name="Synthetic"),
                               files={"package": ("copy", payload)}, follow_redirects=False)
        assert response.status_code in (401, 403, 404)
        assert bench.workspace.list_matters(actor) == before


def test_compressed_package_refused_without_decoding(tmp_path, monkeypatch):
    path = tmp_path / "compressed.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", b" " * 1024**2)
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *args, **kwargs: pytest.fail("Untrusted decompression"))
    with pytest.raises(ValueError):
        portable_restore._verify(path, 2 * 1024**2)


def test_failed_final_rename_records_only_failure_and_isolates_copy(packet, monkeypatch):
    bench, source, owner, peer, secret, _ = packet
    payload = export_matter(bench, source.matter_id, owner, secret)
    ws = bench.workspace
    before = ws.list_matters(peer)

    def conflict(*args, **kwargs):
        raise WorkspaceProblem("Synthetic final rename conflict")

    monkeypatch.setattr(ws, "rename_matter", conflict)
    with pytest.raises(WorkspaceProblem, match="interrupted"):
        restore_matter(bench, owner, payload, secret)
    copies = [m for m in ws.list_matters(owner) if m.matter_id != source.matter_id]
    assert len(copies) == 1 and copies[0].display_name == "Incomplete portable import"
    assert ws.list_matters(peer) == before
    events = ws.audit_events(copies[0].matter_id)
    assert [e.outcome for e in events if e.action == "matter.portable_restore"] == ["failure"]


def _rewrite_records(payload, secret, table, alter):
    """Reseal a consistent synthetic graph, independently of the record identity checks."""
    with zipfile.ZipFile(io.BytesIO(open_matter(payload, secret))) as old:
        files = {name: old.read(name) for name in old.namelist()}
    name = f"records/workbench_{table}.jsonl"
    rows = alter([json.loads(line) for line in files[name].splitlines()])
    files[name] = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
    manifest = json.loads(files["manifest.json"])
    manifest["table_rows"]["workbench_" + table] = len(rows)
    manifest["entries"][name] = dict(bytes=len(files[name]), sha256=hashlib.sha256(files[name]).hexdigest())
    digest = manifest["snapshot_digest"] = snapshot_from_entries(manifest["entries"])
    records = manifest["proof"]["records"]
    for row in records:
        if row["kind"] == "private":
            row["sha256"] = digest
    manifest["proof"] = merkle_evidence(records)
    files["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as current:
        for name, data in files.items():
            current.writestr(name, data)
    return seal_matter(out.getvalue(), secret)


@pytest.mark.parametrize("table,alter", [
    ("matter", lambda rows: rows * 2),
    ("notebook_item", lambda rows: [dict(rows[0], created_by="foreign-principal")]),
    ("notebook_item", lambda rows: [dict(rows[0], matter_id="ci-matter-" + "a" * 32)]),
], ids=["duplicate-matter", "foreign-actor", "foreign-matter"])
def test_inconsistent_record_identities_refused_before_creation(packet, table, alter):
    bench, matter, owner, _, secret, _ = packet
    payload = export_matter(bench, matter.matter_id, owner, secret)
    before = bench.workspace.list_matters(owner)
    bad = _rewrite_records(payload, secret, table, alter)
    with pytest.raises(ValueError):
        restore_matter(bench, owner, bad, secret)
    assert bench.workspace.list_matters(owner) == before


def test_handoff_streams_bounded_chunks_to_multipart_instead_of_retaining_request():
    from case_intelligence.pilot_uploads import RawUploadLimitMiddleware

    sequence = []
    chunks = iter([b"a", b"b"])

    async def receive():
        chunk = next(chunks)
        sequence.append(("received", chunk))
        return {"type": "http.request", "body": chunk, "more_body": chunk == b"a"}

    async def multipart(scope, receive, send):
        while True:
            event = await receive()
            sequence.append(("parsed", event["body"]))
            if not event["more_body"]:
                break

    scope = {"type": "http", "method": "POST", "path": "/matters/restore-package", "headers": []}
    asyncio.run(RawUploadLimitMiddleware(multipart)(scope, receive, None))
    assert sequence == [(phase, chunk) for chunk in (b"a", b"b") for phase in ("received", "parsed")]


def test_handoff_lying_length_still_hits_raw_upload_limit(linked, monkeypatch):
    from case_intelligence import portable_matter

    client, _, _, _ = linked
    monkeypatch.setattr(portable_matter, "MAX_PACKAGE_BYTES", 64)
    response = client.post("/matters/restore-package", headers={"Content-Length": "1"},
                           data={"name": "Synthetic", "passphrase": uuid4().hex},
                           files={"package": ("copy", b"x" * (1024**2 + 128))})
    assert response.status_code == 413


def test_incomplete_copy_cannot_be_purged_mid_admission(packet, monkeypatch):
    bench, matter, owner, _, secret, _ = packet
    payload = export_matter(bench, matter.matter_id, owner, secret)
    observed = []

    def interrupted(bench, copy, *args):
        observed.append(copy.matter_id)
        assert bench._active_matter_response_count(copy.matter_id) == 1
        raise OSError("Synthetic admission failure")

    monkeypatch.setattr(portable_restore, "_admit", interrupted)
    with pytest.raises(WorkspaceProblem, match="interrupted"):
        restore_matter(bench, owner, payload, secret)
    assert len(observed) == 1 and bench._active_matter_response_count(observed[0]) == 0


def test_restore_refuses_reserved_incomplete_name_before_creation(packet):
    bench, source, owner, _, secret, _ = packet
    payload = export_matter(bench, source.matter_id, owner, secret)
    before = bench.workspace.list_matters(owner)
    with pytest.raises(ValueError):
        restore_matter(bench, owner, payload, secret, name=" Incomplete portable import ")
    assert bench.workspace.list_matters(owner) == before


def test_success_audit_and_rename_share_one_transaction(packet, monkeypatch):
    bench, source, owner, _, secret, _ = packet
    payload = export_matter(bench, source.matter_id, owner, secret)
    ws = bench.workspace
    audit = ws._append_audit_event_locked

    def observe(**kwargs):
        if kwargs["action"] == "matter.portable_restore" and kwargs["outcome"] == "success":
            copy = ws.get_matter_by_id(kwargs["matter_id"], owner)
            assert copy.display_name == "Restored matter" and ws.connection.in_transaction
            raise WorkspaceProblem("Synthetic unavailable audit")
        return audit(**kwargs)

    monkeypatch.setattr(ws, "_append_audit_event_locked", observe)
    with pytest.raises(WorkspaceProblem, match="interrupted"):
        restore_matter(bench, owner, payload, secret)
    copy, = [m for m in ws.list_matters(owner) if m.matter_id != source.matter_id]
    assert copy.display_name == "Incomplete portable import"
    assert all(e.action != "matter.rename" for e in ws.audit_events(copy.matter_id))
