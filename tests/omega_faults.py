"""Private fault points used only in a new synthetic disposable process."""
from __future__ import annotations

from contextlib import closing, contextmanager
import errno
from functools import partial
import json
import os
from pathlib import Path
import resource
from shutil import copyfileobj
import signal
import sqlite3
from unittest.mock import patch
import zipfile

from case_intelligence import portable_restore, review_sweep, workbench_lifecycle
from case_intelligence.exact_index import ExactIndex, INDEX_FILENAME
from case_intelligence.exact_storage import ProjectionDB
from case_intelligence.pilot_uploads import UploadProblem
from case_intelligence.review_sweep import ReviewSweep
from case_intelligence.sqlite_store import read_rows
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.trial_dossier import agenda_for
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.fixture_write import fail_fast_on_contention, fixture_write
from tests.omega_live import PHRASE

SEAMS = ("admission", "index", "sweep", "restore", "binder", "purge")
FAULTS = ("SIGKILL", "ENOSPC", "SQLITE_BUSY", "truncated")


def emit(kind, **values):
    print(json.dumps(dict(event=kind, **values), sort_keys=True), flush=True)


@contextmanager
def _short_wal(path: Path):
    """Force a real partial first WAL frame via the child process's file limit."""
    wal = Path(str(path) + "-wal")
    with closing(sqlite3.connect(path, timeout=0)) as monitor:
        mode, = read_rows(monitor, "PRAGMA journal_mode")
        assert mode == ("wal",)
        # No transaction is active here. Clear prior frames using SQLite's own checkpoint.
        checkpoint, = read_rows(monitor, "PRAGMA wal_checkpoint(TRUNCATE)")
        assert checkpoint == (0, 0, 0) and wal.stat().st_size == 0
        page, = read_rows(monitor, "PRAGMA page_size")
        ceiling = 32 + 24 + page[0] // 2
        original = resource.getrlimit(resource.RLIMIT_FSIZE)
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (ceiling, original[1]))
            yield
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, original)
        assert wal.stat().st_size == ceiling


class Injection:
    def __init__(self, case, seam, fault):
        assert seam in SEAMS and fault in FAULTS
        self.case, self.seam, self.fault = case, seam, fault
        self.point = None
        fail_fast_on_contention(case.ws)
        if fault == "truncated":
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)

    def mark(self, point, **values):
        assert self.point is None
        assert not self.case.attempts
        self.point = point
        emit("injected", seam=self.seam, fault=self.fault, point=point, **values)

    def interrupt(self, point):
        self.mark(point)
        if self.fault == "SIGKILL":
            os.kill(os.getpid(), signal.SIGKILL)
            raise AssertionError("Unreachable kill point")
        assert self.fault == "ENOSPC"
        raise OSError(errno.ENOSPC, "No available space in synthetic storage")

    @contextmanager
    def database(self, point, *, index=None):
        """Hold another writer or interrupt the actual commit to the disposable WAL."""
        if self.fault == "SQLITE_BUSY":
            with self.writer(index):
                try:
                    yield
                except sqlite3.Error as exc:
                    assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
                    self.mark(point, code=exc.sqlite_errorcode)
                    raise
                raise AssertionError("The competing SQLite writer did not block the commit")
        assert self.fault == "truncated"
        path = self.case.ws.path if index is None else index
        with _short_wal(path):
            try:
                yield
            except sqlite3.Error as exc:
                assert exc.sqlite_errorcode in {sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR_WRITE}
                failure = exc
            else:
                raise AssertionError("Expected a physical short write in the WAL")
        self.mark(point, code=failure.sqlite_errorcode, partial_bytes=Path(str(path) + "-wal").stat().st_size)
        raise failure

    @contextmanager
    def writer(self, index):
        if index is not None:
            with closing(ExactIndex(index)) as rival, rival._write(self.case.key):
                yield
        else:
            with fixture_write(self.case.peer) as writer:
                writer.execute("BEGIN IMMEDIATE")
                yield

    def scoped(self, point, operation, *args, **kwargs):
        with self.database(point):
            return operation(*args, **kwargs)

    def admission(self):
        case = self.case
        upsert = case.ws.upsert_source_catalog
        replace = os.replace

        def publish(mid, rows):
            assert mid == case.key and len(case.store.source_changes.seek()) == 2
            if self.fault in {"SIGKILL", "ENOSPC"}:
                self.interrupt("registry_committed")
            return self.scoped("catalog_writer", upsert, mid, rows)

        def truncate(stage, destination):
            if Path(stage).parent == case.store.staging and Path(destination).parent == case.store.files:
                size = stage.stat().st_size
                os.truncate(stage, size // 2)
                assert 0 < stage.stat().st_size < size
                self.mark("staged_original", partial_bytes=stage.stat().st_size)
            return replace(stage, destination)

        hook = (patch.object(os, "replace", truncate) if self.fault == "truncated" else
                patch.object(case.ws, "upsert_source_catalog", publish))
        with hook:
            case.upload(2, 29)

    def index(self):
        case = self.case
        path = case.store.root / INDEX_FILENAME
        commit = ExactIndex.put_many

        def update(index, *args, **kwargs):
            assert len(case.store.source_changes.seek()) == 2
            with self.database("posting_transaction", index=path):
                return commit(index, *args, **kwargs)

        def before_advance(projection, *args):
            assert projection.db.in_transaction
            self.interrupt("postings_before_generation")

        hook = (patch.object(ProjectionDB, "_advance", before_advance)
                if self.fault in {"ENOSPC", "SIGKILL"} else patch.object(ExactIndex, "put_many", update))
        with hook:
            # A missed rebuildable projection does not invalidate the committed source.
            doc = case.upload(2, 29)
            assert case.store.source_changes.failed_revision == case.store.revision
            assert case.store.source_path(doc.document_id, verify_digest=True).is_file()
        with closing(ExactIndex(path)) as index:
            assert len(index.bindings(case.key)) == 1
        return "pending"

    def sweep(self):
        case = self.case
        sweep = case.bench.review_sweep = ReviewSweep(case.bench)
        key, owner = case.key, case.owner
        basis, _, jobs = agenda_for(WorkbenchToolBackend(case.bench, owner), key)
        assert jobs[1][0] == "compare_productions"
        run = review_sweep.run_agenda
        atomic = review_sweep.matter_unit_of_work

        @contextmanager
        def interrupted(*args, **kwargs):
            with atomic(*args, **kwargs) as db:
                yield db
                assert db.in_transaction
                self.interrupt("delta_checkpoint_before_commit")

        def plan(agenda, saved, visit, checkpoint, **kwargs):
            def persist(data):
                if len(data["proposals"]) == 2:
                    earlier = sweep.status(key, owner, basis)
                    assert earlier["state"] == "running" and len(earlier["proposals"]) == 1
                    if self.fault in {"SIGKILL", "ENOSPC"}:
                        with patch.object(review_sweep, "matter_unit_of_work", interrupted):
                            return checkpoint(data)
                    return self.scoped("delta_checkpoint_writer", checkpoint, data)
                return checkpoint(data)
            return run(agenda, saved, visit, persist, **kwargs)

        with patch.object(review_sweep, "run_agenda", plan):
            sweep.submit(key, owner, "start", 0, 10)
            sweep.pool.submit(bool).result(timeout=30)
        status = sweep.status(key, owner, basis)
        assert status["state"] == "failed" and len(status["proposals"]) == 1
        assert not sweep.running
        return "interrupted"

    def restore(self):
        case = self.case
        readmit = portable_restore._readmit
        open_into = portable_restore.open_matter_into

        def after_first(store, stream, row):
            doc = readmit(store, stream, row)
            if self.fault in {"SIGKILL", "ENOSPC"}:
                assert len(store.source_changes.seek()) == 1
                self.interrupt("first_readmitted")
            return doc

        def short_snapshot(package, phrase, output, **options):
            receipt = open_into(package, phrase, output, **options)
            size = receipt["bytes"]
            output.flush()
            output.truncate(size - 9)
            assert os.fstat(output.fileno()).st_size == size - 9
            self.mark("staged_snapshot", partial_bytes=size - 9)
            return receipt

        with closing(portable_restore.export_matter(case.bench, case.key, case.owner, PHRASE, streaming=True)) as stream:
            with (case.bench.runtime_dir.parent / "handoff").open("xb") as sealed:
                copyfileobj(stream, sealed)
            stream.seek(0)
            if self.fault == "truncated":
                hook = patch.object(portable_restore, "open_matter_into", short_snapshot)
            elif self.fault == "SQLITE_BUSY":
                hook = patch.object(case.ws, "rename_matter",
                                    partial(self.scoped, "restore_publication", case.ws.rename_matter))
            else:
                hook = patch.object(portable_restore, "_readmit", after_first)
            with hook:
                portable_restore.restore_matter(case.bench, case.owner, stream, PHRASE)

    def binder(self, client):
        from case_intelligence.identity import SESSION_COOKIE

        case = self.case
        write = zipfile.ZipFile.writestr
        audit = case.ws.append_audit_event

        def publish(**entry):
            if entry["action"] == "courtroom_binder_export":
                assert case.bench._active_matter_response_count(case.key) == 1
                return self.scoped("binder_release", audit, **entry)
            return audit(**entry)

        def member(archive, name, raw, *args, **kwargs):
            if isinstance(name, str) and name.startswith("originals/") and self.point is None:
                assert case.bench._active_matter_response_count(case.key) == 1
                if self.fault in {"SIGKILL", "ENOSPC"}:
                    self.interrupt("exhibit_write")
                assert self.fault == "truncated"
                shortened = raw[:len(raw) // 2]
                assert 0 < len(shortened) < len(raw)
                self.mark("short_exhibit", partial_bytes=len(shortened))
                raw = shortened
            return write(archive, name, raw, *args, **kwargs)

        hook = (patch.object(case.ws, "append_audit_event", publish) if self.fault == "SQLITE_BUSY" else
                patch.object(zipfile.ZipFile, "writestr", member))
        client.cookies.set(SESSION_COOKIE, case.cookie)
        with hook:
            response = client.get(f"/matters/{case.matter.slug}/courtroom-binder", follow_redirects=False)
        assert response.status_code in {409, 500, 503}, response.status_code
        assert not response.content.startswith(b"PK") and "X-Exculpata-Root-SHA256" not in response.headers
        return "withheld"

    def purge(self):
        case = self.case
        case.begin_exit()
        ticket = case.confirm_exit()
        emit("confirmed", purge=ticket.purge_id)

        def quarantine(path, *, allowed_parent):
            assert path == allowed_parent / ticket.purge_id and path.is_dir()
            assert not (case.bench.storage.matters / case.key / "sources").exists()
            self.interrupt("quarantined")

        hook = (patch.object(workbench_lifecycle, "securely_delete_owned_tree", quarantine)
                if self.fault in {"SIGKILL", "ENOSPC"} else
                patch.object(case.ws, "complete_matter_purge",
                             partial(self.scoped, "deletion_record", case.ws.complete_matter_purge)))
        with hook:
            case.bench.execute_matter_purge(case.matter, ticket)

    def run(self, client):
        try:
            outcome = self.binder(client) if self.seam == "binder" else getattr(self, self.seam)()
        except (OSError, sqlite3.Error, UploadProblem, ValueError, WorkspaceProblem) as exc:
            outcome = type(exc).__name__
        assert self.fault != "SIGKILL" and self.point and outcome
        assert not self.case.ws.connection.in_transaction and not self.case.peer.connection.in_transaction
        assert not self.case.bench._response_leases and not self.case.bench._preservation_reservations
        assert not self.case.attempts
        emit("returned", outcome=outcome, leases=0)
