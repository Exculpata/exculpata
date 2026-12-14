"""After a durable registry commit, a secondary projection may fail independently."""
from __future__ import annotations

from contextlib import closing
import errno
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

import pytest

from case_intelligence.pilot_uploads import PilotStore
from tests.omega_live import LiveMatter, open_bench, record_bytes

DATA = record_bytes(8, 40)
NAME = "register-8.txt"
ITEM = "upload-item-" + "8" * 32


def _admit(store, mode):
    if mode == "direct":
        return store.store_stream(NAME, "text/plain", BytesIO(DATA))[0]
    if mode == "linked":
        return store.register_linked_source(source_location_id="offline", relative_path=NAME,
                                            display_name=NAME, media_type="text/plain",
                                            byte_size=len(DATA), stable_device=9, stable_inode=3,
                                            stable_mtime_ns=1000)
    if not store.resumable_size(ITEM, expected_size=len(DATA)):
        store.append_resumable_chunk(ITEM, offset=0, expected_size=len(DATA), chunk=DATA)
    return store.finalize_resumable_upload(ITEM, display_name=NAME, relative_path=NAME,
                                           content_type="text/plain", expected_size=len(DATA))


def _full(*_args, **_kw):
    raise OSError(errno.ENOSPC, "Synthetic catalog volume full")


@pytest.mark.parametrize("mode", ["direct", "resumable", "linked"])
def test_committed_bytes_and_version_survive_catalog_write_failure(tmp_path, mode):
    delivered = []
    with closing(PilotStore(tmp_path, on_change=delivered.append)) as store:
        with patch.object(store, "_on_change", _full), pytest.raises(OSError) as error:
            _admit(store, mode)
        assert error.value.errno == errno.ENOSPC
        record, = store.source_changes.seek()
        if mode != "linked":
            saved, = store.files.iterdir()
            assert saved.read_bytes() == DATA and record.digest == sha256(DATA).hexdigest()
        committed, = store.documents.values()
        assert committed.document_id == record.document_id
        assert committed.version_id == record.version_id
        if mode == "linked":
            assert committed.origin == "registered"
            assert not list(store.files.iterdir())
            _admit(store, "resumable")
        else:
            assert store.source_path(committed.document_id, verify_digest=True).read_bytes() == DATA
            assert _admit(store, mode) == committed
        assert delivered[0].upserted == (committed,)
        assert store.revision == (2 if mode == "linked" else 1)
    with closing(PilotStore(tmp_path)) as recovered:
        saved = recovered.get(committed.document_id)
        assert saved.version_id == committed.version_id and saved.state == committed.state
        if mode != "linked":
            assert saved.digest == sha256(DATA).hexdigest() and len(recovered.documents) == 1
            assert recovered.source_path(saved.document_id, verify_digest=True).read_bytes() == DATA


@pytest.mark.parametrize("mode", ["direct", "resumable", "linked"])
def test_precommit_failure_never_registers_unowned_bytes(tmp_path, mode):
    delivered = []
    with closing(PilotStore(tmp_path, on_change=delivered.append)) as store:
        with patch.object(store, "_persist_registry_delta", _full), pytest.raises(OSError):
            _admit(store, mode)
        assert not delivered and not store.documents and not store.revision
        assert not store.source_changes.seek() and not list(store.files.iterdir())
        assert not list(store.staging.iterdir())
        doc = _admit(store, mode)
        assert delivered[0].upserted == (doc,)
    with closing(PilotStore(tmp_path)) as recovered:
        assert set(recovered.documents) == {doc.document_id}


def test_next_authorized_read_repairs_catalog_after_late_error(tmp_path):
    with closing(LiveMatter(tmp_path)) as case:
        store = case.store
        with patch.object(case.ws, "upsert_source_catalog", _full), pytest.raises(OSError):
            case.upload(8, 40)
        assert not case.ws.source_catalog_for_export(case.key, case.owner)
        assert case.bench.source_store(case.matter) is store
        row, = case.peer.source_catalog_for_export(case.key, case.owner)
        assert store.source_path(row.document_id, verify_digest=True).read_bytes() == DATA
        assert store.get(row.document_id).version_id == row.version_id
        assert case.upload(8, 40).document_id == row.document_id
        assert case.search().total == 1


def test_interrupted_reconciliation_cannot_leave_a_warm_partial_store(tmp_path):
    with closing(LiveMatter(tmp_path)) as case:
        doc = case.upload(8, 40)
        private = case.bench.runtime_dir
        case.bench._stores.pop(case.key).close()
        with patch.object(case.ws, "replace_source_catalog", _full), pytest.raises(OSError):
            case.bench.source_store(case.matter)
        assert case.key not in case.bench._stores
        assert case.bench.source_store(case.matter).get(doc.document_id).version_id == doc.version_id
        with closing(open_bench(private)) as reopened:
            row, = reopened.workspace.source_catalog_for_export(case.key, case.owner)
            assert row.document_id == doc.document_id and row.version_id == doc.version_id

def test_legacy_hard_link_rebinding_stays_committed_after_late_failure(tmp_path):
    delivered = []
    with closing(PilotStore(tmp_path, on_change=delivered.append)) as store:
        current = _admit(store, "resumable")
        current.name_key = store.validate_relative_upload_path(NAME)[3]
        store._save((current.document_id,))
        with patch.object(store, "_on_change", _full), pytest.raises(OSError):
            _admit(store, "resumable")
        assert current.name_key == f"resumable:{ITEM}"
        assert _admit(store, "resumable") == current
        assert len(delivered) == 3 and len(store.documents) == 1
    with closing(PilotStore(tmp_path)) as recovered:
        assert _admit(recovered, "resumable").version_id == current.version_id
        assert recovered.source_path(current.document_id, verify_digest=True).read_bytes() == DATA


def test_catalog_listener_can_read_during_retry_without_republishing(tmp_path):
    with closing(LiveMatter(tmp_path)) as case:
        store = case.store
        with patch.object(case.ws, "upsert_source_catalog", _full), pytest.raises(OSError):
            case.upload(8, 40)
        upsert = case.ws.upsert_source_catalog
        reads = []

        def observe(*args, **kwargs):
            reads.append(1)
            assert len(reads) == 1
            assert case.bench.source_store(case.matter) is store
            with pytest.raises(RuntimeError, match="publication"):
                case.upload(9, 41)
            return upsert(*args, **kwargs)

        with patch.object(case.ws, "upsert_source_catalog", observe):
            assert case.bench.source_store(case.matter) is store
            assert case.bench.source_store(case.matter) is store
        assert reads == [1]
        assert len(case.peer.source_catalog_for_export(case.key, case.owner)) == 1
