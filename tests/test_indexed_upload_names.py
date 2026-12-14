"""Occurrence identity remains independent of equal bytes or path spellings."""
from contextlib import closing
from io import BytesIO

import pytest

from case_intelligence.pilot_uploads import PilotStore, UploadProblem


class KeyLookups(dict):
    def values(self):
        raise AssertionError("single-file admission scanned every source")

    def items(self):
        raise AssertionError("single-file admission scanned every source")

    def __iter__(self):
        raise AssertionError("single-file admission scanned every source")


def _admit(store, number, name="Memo.txt"):
    data = b"Synthetic occurrence"
    if not number:
        return store.store_stream(name, "text/plain", BytesIO(data))[0]
    item = f"upload-item-{number:032x}"
    if not store.resumable_size(item, expected_size=len(data)):
        store.append_resumable_chunk(item, offset=0, expected_size=len(data), chunk=data)
    return store.finalize_resumable_upload(item, display_name=name, relative_path=name,
                                           content_type="text/plain", expected_size=len(data))


@pytest.mark.parametrize("resumable", [False, True])
@pytest.mark.parametrize("reopen", [False, True])
def test_no_full_inventory_read_for_admission_or_retry(tmp_path, resumable, reopen):
    with closing(PilotStore(tmp_path)) as first:
        initial = _admit(first, int(resumable))
        if reopen:
            first.close()
        store = PilotStore(tmp_path) if reopen else first
        with closing(store):
            store.documents = KeyLookups(store.documents)
            assert _admit(store, int(resumable)).document_id == initial.document_id
            other = _admit(store, 2 if resumable else 0, "Other.txt")
            assert other.document_id != initial.document_id


def test_two_occurrences_same_path_remove_one_and_reconcile(tmp_path):
    with closing(PilotStore(tmp_path)) as store:
        first = _admit(store, 1)
        second = _admit(store, 2)
        assert first.document_id != second.document_id
        assert _admit(store, 0, "memo.txt") is first
        store.remove(first.document_id)
        assert _admit(store, 0, "MEMO.TXT") is second
    with closing(PilotStore(tmp_path)) as store:
        assert _admit(store, 0).document_id == second.document_id
        with pytest.raises(UploadProblem, match="different file"):
            store.store_stream("Memo.txt", "text/plain", BytesIO(b"different"))
        store.remove(second.document_id)
        assert _admit(store, 0).document_id not in {first.document_id, second.document_id}


def test_source_record_storage_stays_bounded_per_row():
    from case_intelligence.pilot_records import PilotDocument

    record = PilotDocument("id", "a", "a", "text/plain", 1, "ready", "", [])
    assert not hasattr(record, "__dict__")


def test_committed_reader_checks_digest_without_waiting_on_an_unrelated_upload(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    with closing(PilotStore(tmp_path)) as store:
        first = _admit(store, 0)
        def load():
            with store.source_changes.committed_reader() as read:
                return read(first.document_id)
        with ThreadPoolExecutor(1) as pool:
            with store.mutation_guard():
                match = pool.submit(load).result(timeout=3)
        assert match is not first and match.parsed_units() == first.parsed_units()
        assert match.digest == first.digest
        path = store.source_path(first.document_id)
        path.write_bytes(b"x" * first.size)
        with pytest.raises(UploadProblem):
            load()


def test_retired_source_reader_rejects_stale_handle(tmp_path):
    with closing(PilotStore(tmp_path)) as store:
        first = _admit(store, 0)
        with store.source_changes.committed_reader() as read:
            store.close()
            with pytest.raises((RuntimeError, UploadProblem)):
                read(first.document_id)
