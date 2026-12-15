"""Synthetic regressions for MatterSearch single-pass extraction, inverted literal index, and incremental updates."""
from __future__ import annotations

from contextlib import closing
import io

from case_intelligence.matter_search import MatterSearchService, SearchBudget
from case_intelligence.matter_search_query import (
    extract_canonical_amounts,
    extract_canonical_anchors,
    extract_canonical_dates,
    extract_canonical_ids,
    extract_canonical_times,
)
from case_intelligence.pilot_uploads import PilotStore
from tests.test_review_tools import CleanScanner


def test_single_pass_anchor_extraction_matches_individual_extractors():
    samples = [
        "Plain prose without any digits or symbols at all.",
        "Wire $185,000.00 on 2035-03-14 at 03:12 PM ref ACCT-9042 and B-7741.",
        "Timestamp 2035-03-14T16:48:00Z USD 0.50 and 1,234.5 on 14 Mar 2035 and 04/05/2035.",
        "Zero edge cases: $0.00, 0,000.50, 0000.50, 1250.00, badge X99999 at 12:00 AM.",
    ]
    for sample in samples:
        expected = (
            extract_canonical_amounts(sample),
            extract_canonical_ids(sample),
            extract_canonical_dates(sample),
            extract_canonical_times(sample),
        )
        assert extract_canonical_anchors(sample) == expected


def test_incremental_append_and_remove_match_fresh_full_rebuild(tmp_path):
    with closing(PilotStore(tmp_path / "matter", malware_scanner=CleanScanner())) as store:
        doc1, _ = store.store_stream(
            "memo_a.txt",
            "text/plain",
            io.BytesIO(b"Harborline Advisory transferred $185,000.00 on 2035-03-14 ref ACCT-9042."),
        )
        doc2, _ = store.store_stream(
            "memo_b.txt",
            "text/plain",
            io.BytesIO(b"Northwind Logistics confirmed witness Jordan Ellis at Dock 5."),
        )

        incremental = MatterSearchService()
        res_initial = incremental.search("m1", store, "Harborline ACCT-9042", budget=SearchBudget())
        assert res_initial.outcome == "leads_found"
        assert res_initial.leads[0].document_id == doc1.document_id

        # Incremental append path: add a 3rd document while previous index is idle.
        doc3, _ = store.store_stream(
            "memo_c.txt",
            "text/plain",
            io.BytesIO(b"Badge B-8821 verified Jordan Ellis entered Vault 4 on 2035-04-02 for $25,000.00."),
        )
        inc_after_add = incremental.search("m1", store, "Jordan Ellis B-8821 $25,000.00", budget=SearchBudget())
        fresh_after_add = MatterSearchService().search("m1", store, "Jordan Ellis B-8821 $25,000.00", budget=SearchBudget())

        assert [(l.document_id, l.score, l.matched_signals) for l in inc_after_add.leads] == [
            (l.document_id, l.score, l.matched_signals) for l in fresh_after_add.leads
        ]
        assert inc_after_add.coverage.searched_source_count == 3
        assert inc_after_add.leads[0].document_id == doc3.document_id

        # Active reader snapshot isolation: acquire index before mutating, ensure append does NOT mutate it.
        active_idx = incremental._get_index("m1", store)
        try:
            passages_before = len(active_idx.passages)
            store.store_stream(
                "memo_d.txt",
                "text/plain",
                io.BytesIO(b"Supplemental notice REF-55110 for Vault 4."),
            )
            res_concurrent = incremental.search("m1", store, "REF-55110", budget=SearchBudget())
            assert res_concurrent.outcome == "leads_found"
            assert len(active_idx.passages) == passages_before
        finally:
            active_idx.release()

        # Removal path: delete doc2 and confirm incremental service matches fresh rebuild.
        store.remove(doc2.document_id)
        inc_after_del = incremental.search("m1", store, "Northwind Logistics Dock 5", budget=SearchBudget())
        fresh_after_del = MatterSearchService().search("m1", store, "Northwind Logistics Dock 5", budget=SearchBudget())
        assert inc_after_del.outcome == fresh_after_del.outcome == "no_hits_in_searched_material"
        assert inc_after_del.coverage.searched_source_count == fresh_after_del.coverage.searched_source_count == 3


def test_inplace_units_file_update_invalidates_incremental_chunk_cache(tmp_path):
    import json
    import os

    with closing(PilotStore(tmp_path / "matter", malware_scanner=CleanScanner())) as store:
        doc1, _ = store.store_stream(
            "transcript_a.txt",
            "text/plain",
            io.BytesIO(b"Harborline original marker ALPHA-901."),
        )
        store.store_stream(
            "memo_b.txt",
            "text/plain",
            io.BytesIO(b"Unrelated witness note at Pier 3."),
        )
        assert doc1.units_file

        explicit_svc = MatterSearchService()
        default_svc = MatterSearchService()
        assert explicit_svc.search("m1", store, "ALPHA-901", fingerprint="v1").outcome == "leads_found"
        assert default_svc.search("m1", store, "ALPHA-901").outcome == "leads_found"

        # Mutate the derived units JSON in place while keeping doc.version_id and doc.units_file identical.
        units_path = store.derived / doc1.units_file
        payload = json.loads(units_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict) and payload.get("units")
        payload["units"][0]["text"] = "Harborline revised marker BETA-9022."
        units_path.write_text(json.dumps(payload), encoding="utf-8")
        st = units_path.stat()
        os.utime(units_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        # Both an explicit fingerprint bump and default fingerprint must re-index doc1.
        for svc, fp in ((explicit_svc, "v2"), (default_svc, "")):
            hit = svc.search("m1", store, "BETA-9022", fingerprint=fp)
            stale = svc.search("m1", store, "ALPHA-901", fingerprint=fp)
            assert hit.outcome == "leads_found"
            assert hit.leads[0].document_id == doc1.document_id
            assert stale.outcome == "no_hits_in_searched_material"

        # Direct build_matter_search_index(..., reuse_chunks=...) also compares _doc_signature(store, doc).
        from case_intelligence.matter_search import build_matter_search_index

        base_idx = build_matter_search_index("m1", store, fingerprint="direct-v1")
        try:
            rebuilt_idx = build_matter_search_index(
                "m1", store, fingerprint="direct-v2", reuse_chunks=base_idx._doc_chunks
            )
            try:
                assert rebuilt_idx.searched_source_count == base_idx.searched_source_count == 2
                assert len(rebuilt_idx.passages) == len(base_idx.passages)
            finally:
                rebuilt_idx.close()
        finally:
            base_idx.close()


