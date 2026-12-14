"""Exact match sets, UTF-8 spans, stale projections, paging and live scope."""
from __future__ import annotations

from contextlib import closing

import pytest

from case_intelligence.exact_search import QuerySyntaxError
from tests.omega_crucible_case import population, source


def _open(tmp_path):
    from case_intelligence.exact_index import ExactIndex

    return ExactIndex(tmp_path / "projection.sqlite")


def _seed(index):
    rows = population()
    for row in rows.values():
        index.put("juniper", row)
    index.put("outside", source("a", "Red confidential marker"))
    return rows


def _page(index, rows, query, **kwargs):
    return index.search("juniper", query, resolve=rows.get, authorize=lambda: True, **kwargs)


def _ids(page):
    return "".join(hit["document_id"] for hit in page["hits"])


@pytest.mark.parametrize("query,expected", [
    ("red", "abd"), ("cart", "abcd"), ("iron AND red", "ab"),
    ("red AND cart", "abd"), ('"red cart"', ""), ('"red iron cart"', "a"),
    ('"cart iron"', "b"), ("red OR cart AND NOT red", "abcd"),
    ("(red OR gate) AND NOT blue", "acd"), ("NOT (cart OR invoice)", "e"),
    ("NOT NOT gate", "c"), ("NOT absent", "abcde"),
    ("red NEAR/0 iron", "ab"), ("red ONEAR/0 iron", "a"), ("iron ONEAR/0 red", "b"),
    ("cart ONEAR/2 red", "b"), ("red NEAR/1 cart", "ab"), ("red ONEAR/1 cart", "a"),
    ('"red iron" NEAR/0 cart', "a"), ("red ONEAR/5 red", "b"),
    ("r*d", "abd"), ("*art", "abcd"), ("ir*", "ab"), ("c?rt", "abcd"),
    ("r?d AND NOT i*on", "d"), ("*u?bec", "a"), ("*fé", "ab"),
    ("x", "c"), ("7", "e"), ("42", "e"), ("by", "c"), ("X-RAY", "e"),
    ("STRASSE", "a"), ("Reed's", "b"), ("β猫", "e"), ("가", "e"),
    ("cafe\u0301", "ab"), ("cafe", ""), ("i\u0307", "e"), ("हिंदी", "e"),
    ("role:defense_background", "c"), ("kind:pdf AND red", "d"),
    ("bates:JG0010", "b"), ("bates:JG0009..JG0011", "abc"),
    ("bates:JG0009..JG0010 AND NOT blue", "a"),
    ("collection:second", "ce"), ("date:2031-04-01", "a"),
    ("from:finch@example.test", "a"), ("to:reed@example.test", "a"),
    ("speaker:elm", "b"), ("speaker:Elm OR kind:text", "be"),
    ("NOT role:discovery_production", "ce"), ("confidential", ""),
])
def test_authorized_document_set_and_full_coverage(tmp_path, query, expected):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        page = _page(index, rows, query)
        assert _ids(page) == expected
        assert page["total"] == len(expected) and page["next"] is None
        assert {r["document_id"]: r["reason"] for r in page["gaps"]} == {
            "f": "pending", "g": "unextracted", "h": "unsearchable", "i": "excluded",
        }
        for hit in page["hits"]:
            row = rows[hit["document_id"]]
            assert hit["original_sha256"] == row["original_sha256"]
            assert hit["source_version_id"] == row["source_version_id"]


@pytest.mark.parametrize("query,exact,expected", [
    ("red", True, "bd"), ("Red", True, "a"), ("RED", False, "abd"),
    ("café", True, "a"), ("CAFÉ", True, "b"), ("STRASSE", True, ""),
])
def test_case_preserving_index_never_assumes_a_fold_is_exact(tmp_path, query, exact, expected):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        assert _ids(_page(index, rows, query, case_sensitive=exact)) == expected


@pytest.mark.parametrize("term,key,expected", [
    ("strasse", "a", ["Straße"]), ("café", "b", ["CAFE\u0301"]),
    ("가", "e", ["가"]), ("red", "b", ["red", "red"]), ("reed's", "b", ["Reed’s"]),
    ('"iron cart"', "a", ["iron cart"]), ("β?", "e", ["β猫"]),
])
def test_returned_spans_slice_actual_utf8_not_normalized_text(tmp_path, term, key, expected):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        hit, = [r for r in _page(index, rows, term)["hits"] if r["document_id"] == key]
        assert [rows[key]["units"][s["unit"] - 1].encode()[s["start"]:s["end"]].decode()
                for s in hit["spans"]] == expected


@pytest.mark.parametrize("query", [
    "bates:JG0010..XX0011", "bates:JG0011..JG0010", "kind:", "unknown:gate",
    "date:2031-02-30", "cart ONEAR/-1 gate", "red NEAR/101 blue", 'speaker:"unterminated',
])
def test_malformed_predicates_fail_before_resolving_evidence(tmp_path, query):
    with closing(_open(tmp_path)) as index:
        _seed(index)
        with pytest.raises(QuerySyntaxError):
            index.search("juniper", query, resolve=lambda key: pytest.fail("read on invalid query"),
                         authorize=lambda: True)


def test_keyset_pages_are_complete_and_cursor_is_query_bound(tmp_path):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        first = _page(index, rows, "cart", limit=2)
        assert _ids(first) == "ab" and first["total"] == 4
        second = _page(index, rows, "cart", limit=2, after=first["next"])
        assert _ids(second) == "cd" and second["next"] is None
        assert second["gaps"] == first["gaps"]
        with pytest.raises(ValueError):
            _page(index, rows, "red", limit=2, after=first["next"])


@pytest.mark.parametrize("change", ["version", "digest", "text", "removed"])
def test_resolution_against_changed_original_or_units_withholds_hit(tmp_path, change):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        if change == "removed":
            rows.pop("a")
        elif change == "text":
            rows["a"]["units"] = ("edited",)
        elif change == "digest":
            rows["a"]["original_sha256"] = "0" * 64
        else:
            rows["a"]["source_version_id"] = "v2"
        result = _page(index, rows, "invoice")
        assert not result["hits"] and any(gap["document_id"] == "a" for gap in result["gaps"])


def test_revocation_between_candidate_and_emission_aborts_whole_page(tmp_path):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        seen = []

        def resolve(key):
            seen.append(key)
            return rows[key]

        with pytest.raises(PermissionError):
            index.search("juniper", "cart", resolve=resolve, authorize=lambda: not seen)
        assert seen


def test_incremental_replacement_deletion_and_reopen_invalidate_prior_cursor(tmp_path):
    with closing(_open(tmp_path)) as index:
        rows = _seed(index)
        page = _page(index, rows, "cart", limit=1)
        rows["a"] = source("a", "Later tricycle", version="v2")
        index.put("juniper", rows["a"])
        index.remove("juniper", "b")
        index.remove("juniper", "b")
    with closing(_open(tmp_path)) as index:
        assert _ids(_page(index, rows, "cart")) == "cd"
        assert _ids(_page(index, rows, "tricycle")) == "a"
        assert not _page(index, rows, "invoice")["hits"]
        with pytest.raises(ValueError):
            _page(index, rows, "cart", limit=1, after=page["next"])
        assert index.audit("juniper")["orphans"] == 0
